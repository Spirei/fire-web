"""Select one current, approved source for a single live quote request."""

import asyncio
import re
from datetime import UTC, datetime
from uuid import UUID

import httpcore
from fastapi import HTTPException

from .confirmed_stock_listings import stock_display_name
from .db import locked_read_snapshot
from .market_contract import CURRENCIES, Query, code, number
from .market_quote_reads import project
from .market_sessions import us_trade_session
from .market_source_speed import MAX_QUOTE_AGE, PROVIDERS, read_samples, score
from .market_worker import decode
from .security import lock_read_identity


QUOTE_FIELDS = ("change", "changePct", "open", "high", "low", "prevClose", "turnover", "pe",
                "peTtm", "marketCap", "volume", "amount")
SESSION_FIELDS = ("changeBasis", "providerSessionChange", "providerSessionChangePct", "regularSession",
                  "regularSnapshotMetrics", "snapshotObservedAt")


def live_quote_code(market, raw):
    symbol = code(market, raw)
    allowed = {"US": r"(?=.*[A-Z])[A-Z0-9._-]{1,40}", "HK": r"[0-9]{5}", "CN": r"[0-9]{6}"}
    if not re.fullmatch(allowed[market], symbol):
        raise ValueError("live_quote_security_invalid")
    return symbol


async def approved_routes(authority, settings, who, query, selected):
    try:
        selected = UUID(selected) if selected is not None else None
    except ValueError:
        raise HTTPException(400, "行情来源版本无效") from None

    async with authority.db.connection() as conn, locked_read_snapshot(conn):
        await lock_read_identity(conn, who)
        if selected is None:
            approvals = await authority.approved_sources(conn, who.id)
        else:
            _, policy = await authority.config(conn, who.id, selected)
            approvals = [(selected, policy)]

        eligible = {}
        for revision, policy in approvals:
            if (policy.fixture or policy.source not in PROVIDERS or query.market not in policy.markets
                    or "latest" not in policy.purposes):
                continue
            try:
                authority.validate_query(policy, query)
            except (HTTPException, ValueError):
                continue
            eligible.setdefault(policy.source, {})[policy.fingerprint] = revision, policy

        futu = eligible.pop("futu", {})
        if len(futu) > 1:
            raise HTTPException(409, "存在多个富途行情来源，请指定已授权来源")
        primary = next(iter(futu.values()), None)
        if selected is not None and primary is None:
            raise HTTPException(403, "指定的来源未获准读取该市场的富途逐笔")
        name = await stock_display_name(conn, query.market, query.code)
        if selected is not None:
            return primary, [], name

        alternatives = [next(iter(variants.values())) for variants in eligible.values() if len(variants) == 1]
        if not primary and eligible and not alternatives:
            raise HTTPException(409, "存在多个同类行情来源，无法确定唯一的报价来源")
        order = getattr(settings, "_legacy_quote_order", None)
        if order:
            ranks = {source: index for index, source in enumerate(order)}
            alternatives.sort(key=lambda item: ranks.get(item[1].source, len(ranks)))
        elif len(alternatives) > 1:
            samples = await read_samples(conn, who.id)

            def rank(item):
                recent = score(samples, item[0], query.market, query.session)
                return recent is None, recent or (0, 0), PROVIDERS.index(item[1].source)

            alternatives.sort(key=rank)
        return primary, alternatives, name


async def live_trade(transport, query, route):
    if route is None:
        return None
    revision, policy = route
    started = datetime.now(UTC)
    try:
        async with asyncio.timeout(0.78):
            tick = await transport.web_live_trade(policy, query)
        delivery = tick.get("delivery")
        if delivery not in {"REALTIME", "LAST_TRADE", "LAST_SNAPSHOT"}:
            return None
        stamp = datetime.fromisoformat(tick["sourceTime"])
        price = number(tick["priceExact"], positive=True)
        if stamp.tzinfo is None or stamp > datetime.now(UTC):
            return None
        realtime = delivery == "REALTIME"
        if realtime and (stamp < started or type(tick.get("sequence")) is not int or tick["sequence"] < 0):
            return None
    except (TimeoutError, OSError, ValueError, TypeError, KeyError):
        return None
    session, authority = ("UNKNOWN", None)
    if query.market == "US" and delivery != "LAST_SNAPSHOT":
        session, authority = us_trade_session(stamp, tick.get("marketState") if realtime else None)
    quote = {
        "price": float(price), "priceExact": format(price, "f"), "source": "futu",
        "time": stamp.astimezone(UTC).isoformat(), "session": session, "displayStale": not realtime,
        "cached": False if realtime else None, "sessionWindowAuthority": authority,
        "sourceTimestampAuthority": "snapshot_update_time_not_individual_trade_time"
            if delivery == "LAST_SNAPSHOT" else "provider_clock_market_timezone",
        "delivery": "REALTIME" if realtime else "SNAPSHOT",
    }
    for field in QUOTE_FIELDS:
        quote[field] = tick.get(field)
    for field in SESSION_FIELDS:
        if field in tick:
            quote[field] = tick[field]
    if quote["volume"] is not None:
        quote["volumeUnit"] = "shares"
    attach_detail_metrics(quote, query.market, tick)
    if realtime:
        quote["sequence"] = str(tick["sequence"])
        return revision, policy, {"state": "observed", "quote": quote}
    reason = "market_closed" if tick.get("marketClosed") is True else "no_fresh_trade"
    return revision, policy, {"state": "fallback", "reason": reason, "freshness": "stale", "quote": quote}


def attach_detail_metrics(quote, market, fields):
    quote["detailMetrics"] = {
        "currency": CURRENCIES[market], "turnoverRate": quote.get("turnover"),
        "pe": fields.get("peRatio", quote.get("pe") if quote.get("peTtm") is None else None),
        "peTtm": quote.get("peTtm"), "marketCap": quote.get("marketCap"),
        "dividendYieldTtm": fields.get("dividendYieldTtm"),
        "time": fields.get("snapshotObservedAt") or quote["time"], "source": quote["source"],
    }


async def direct_snapshot(transport, query, routes, *, wait_for_primary):
    if wait_for_primary:
        # Allow the usual fast push to win without contacting a second provider.
        await asyncio.sleep(0.12)
    newest = None
    for revision, policy in routes:
        try:
            async with asyncio.timeout(0.20):
                raw, _ = await transport.read(policy, query, None)
            now = datetime.now(UTC)
            facts, _, cursor = decode(policy, query, raw, observed_at=now)
            if cursor or len(facts) != 1:
                continue
            fact, = facts
            at = datetime.fromisoformat(fact["at"])
            quote, freshness = project({"contents": fact, "source_time": at}, policy, query.market, now,
                                       include_market_cap=False)
            if quote is None:
                continue
        except (TimeoutError, OSError, ValueError, KeyError, TypeError,
                httpcore.NetworkError, httpcore.TimeoutException, httpcore.ProtocolError):
            continue
        fields = (*QUOTE_FIELDS, "price", "volumeUnit", "source", "time", "session", "displayStale",
                  "cached", "sourceTimestampAuthority")
        result = (revision, policy, {"state": "fallback", "freshness": freshness, "quote": {
            **{field: quote.get(field) for field in fields}, "priceExact": str(number(fact["price"], positive=True)),
            **{field: quote[field] for field in SESSION_FIELDS if field in quote},
            "delivery": "SNAPSHOT",
        }})
        attach_detail_metrics(result[2]["quote"], query.market, quote)
        if now - at <= MAX_QUOTE_AGE and quote["cached"] is not True:
            return result
        if newest is None or at > newest[0]:
            newest = at, result
    return newest[1] if newest else None


async def routed_live_quote(authority, settings, transport, who, market, symbol, selected):
    query = Query("latest", market, symbol)
    primary, routes, name = await approved_routes(authority, settings, who, query, selected)
    reason = "no_fresh_trade" if primary or routes else "source_not_approved"
    data = {"market": market, "name": name, "code": symbol, "currency": CURRENCIES[market]}
    alternative = asyncio.create_task(direct_snapshot(transport, query, routes, wait_for_primary=bool(primary))) if routes else None
    try:
        result = await live_trade(transport, query, primary)
        if result is None and alternative is not None:
            result = await alternative
    finally:
        if alternative is not None:
            alternative.cancel()
            await asyncio.gather(alternative, return_exceptions=True)
    if result is None:
        return {**data, "state": "unavailable", "reason": reason, "quote": None}
    revision, policy, observed = result
    async with authority.db.connection() as conn, locked_read_snapshot(conn):
        await lock_read_identity(conn, who)
        _, current = await authority.config(conn, who.id, revision)
        if current.fingerprint != policy.fingerprint:
            raise HTTPException(403, "行情来源许可已变化")
    if observed["state"] == "fallback":
        observed.setdefault("reason", reason)
    return {**data, **observed}
