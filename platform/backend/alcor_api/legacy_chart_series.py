"""Actual licensed minute-bar closes; no price interpolation or calendar-day padding."""

import asyncio
import gzip
import json
import math
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from psycopg.errors import LockNotAvailable, QueryCanceled
from psycopg_pool import PoolTimeout, TooManyRequests

from .card_preferences import JS_WHITESPACE
from .legacy_history_bars import history_member, legacy_number
from .legacy_identity import assert_native_origin
from .legacy_quote_api import gzip_allowed
from .market_contract import CURRENCIES, ZONES, number
from .market_contract import code as security_code
from .market_history_reads import HistoryUnavailable, HistoryWindowEmpty, LicensedHistory
from .profile_http import bounded_body
from .request_timing import measure


def minute_points(rows, policy, query, days, now=None, *, session_day=False, trading_day=None):
    now = now or datetime.now(UTC)
    points, conflicts = {}, set()
    zone = ZoneInfo(ZONES[query.market])
    for row in rows:
        value = row["contents"]
        try:
            at = datetime.fromisoformat(value["at"])
            real_time = getattr(query, "kind", "bars") == "price_series"
            source_point = ((policy.source, policy.source_version) in (('tencent','tencent-minute-v1'),('eastmoney','eastmoney-us-minute-v1'))
                            and value.get('dataKind') == 'provider_observed_minute_price')
            if real_time and not source_point and (value.get("dataKind") != "provider_real_time_time_frame" or value.get("sourceBlank") is not False):
                continue
            price = float(number(value["price"] if real_time else value["c"], positive=True))
            if (
                at.tzinfo is None
                or at != row["source_time"]
                or at > now + timedelta(seconds=5)
                or at < now - timedelta(days=35)
                or not math.isfinite(price)
                or value.get("source") != policy.source
                or value.get("sourceVersion") != policy.source_version
                or value.get("currency") != CURRENCIES[query.market]
                or value.get("session") != query.session
            ):
                continue
            local = at.astimezone(zone)
            date, time = local.date().isoformat(), local.strftime("%H:%M")
            if session_day and query.market == "US" and not "04:00" <= time < "20:00":
                continue
            if days == 5 and query.market == "US" and not "09:30" <= time <= "16:00":
                continue
            key = date + " " + time
            point = {"date": date, "time": time, "price": price, "volume": None}
            volume_field = "volume" if real_time else "v"
            if value.get(volume_field) is not None:
                volume = float(number(value[volume_field]))
                if math.isfinite(volume):
                    point["volume"] = volume
            if key in points and points[key]["price"] != price:
                conflicts.add(key)
            points[key] = point
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    points = [point for key, point in sorted(points.items()) if key not in conflicts]

    def session_date(point):
        date = point["date"]
        if query.market == "US" and days == 1 and not session_day and point["time"] >= "20:00":
            return (datetime.fromisoformat(date) + timedelta(days=1)).date().isoformat()
        return date

    dates = [trading_day] if trading_day else list(dict.fromkeys(session_date(point) for point in points))[-days:]
    return [point for point in points if session_date(point) in dates]


def sample_points(points, target=60):
    if len(points) <= target:
        return points
    middle, buckets = len(points) - 2, max(1, math.floor((max(4, target) - 2) / 2))
    out = [points[0]]
    for bucket in range(buckets):
        start, end = 1 + bucket * middle // buckets, 1 + (bucket + 1) * middle // buckets
        low = high = start
        for index in range(start + 1, end):
            if points[index]["price"] < points[low]["price"]:
                low = index
            if points[index]["price"] > points[high]["price"]:
                high = index
        out.extend(points[index] for index in sorted({low, high}))
    return out + [points[-1]]


async def read_minute_rows(history, who, market, symbol, *, session, source_revision, trading_day=None, fact_window=None):
    """Read OHLC closes or independently licensed RT observations; never convert RT to bars."""
    options = {"fact_window": fact_window} if fact_window else {}
    if trading_day:
        close = datetime.fromisoformat(trading_day).replace(hour=20, tzinfo=ZoneInfo(ZONES["US"]))
        options["minute_window"] = (close - timedelta(days=1), close)
    return await history.read(
        who, market, symbol, frame="minute", adjust="none", session=session,
        source_revision=source_revision, limit=16001, minute_series_fallback=True, **options,
    )


def mount_legacy_chart_series(app, settings, authority):
    history = LicensedHistory(authority,automatic=True)

    async def observed(request, who, market, symbol, days, *, sessions=False, minimum_points=2, trading_day=None):
        session = "ALL" if market == "US" and (days == 1 or sessions) else "REGULAR"
        source_revision = request.headers.get("x-alcor-market-source")
        no_source = None
        if not trading_day:
            # Verify the recent originals first. Use the complete read below if the
            # window lacks requested days or intersects the first displayed day.
            now = authority.clock() if authority.clock else datetime.now(UTC)
            local = now.astimezone(ZoneInfo(ZONES[market]))
            start = local.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days + 1)
            try:
                rows, policy, query, revision = await read_minute_rows(
                    history, who, market, symbol, session=session, source_revision=source_revision,
                    fact_window=(start, now + timedelta(seconds=5, microseconds=1)),
                )
            except HistoryWindowEmpty:
                pass
            except HistoryUnavailable as error:
                # Stream selection is independent of the fact window.
                no_source = error
            else:
                with measure("history_assemble"):
                    points = minute_points(rows, policy, query, days, now, session_day=sessions)
                # One-day US series may include the previous evening. Requiring
                # all displayed dates to follow the boundary covers that case too.
                if (len(rows) <= 16000 and len(points) >= minimum_points
                        and len({p["date"] for p in points}) >= days
                        and points[0]["date"] > start.date().isoformat()):
                    return points, policy.source, revision
        try:
            if no_source is not None:
                raise no_source
            rows, policy, query, revision = await read_minute_rows(
                history, who, market, symbol, session=session, source_revision=source_revision, **({"trading_day": trading_day} if trading_day else {}),
            )
        except HistoryUnavailable:
            if market != "US" or days != 5:
                raise
            # US collection retains an ALL-session original. Project its
            # regular-session observations with the existing five-day filter.
            rows, policy, query, revision = await read_minute_rows(
                history, who, market, symbol, session="ALL", source_revision=source_revision,
            )
        if len(rows) > 16000:
            raise HTTPException(503, "分时原始记录超过读取预算")
        with measure("history_assemble"):
            points = minute_points(rows, policy, query, days, authority.clock() if authority.clock else None, session_day=sessions, trading_day=trading_day)
        if len(points) < minimum_points:
            raise HTTPException(503, "尚无足够的真实分时观察点")
        return points, policy.source, revision

    async def response(request, mode, version=None):
        headers = {
            "Cache-Control": "private, no-store",
            "Vary": "Authorization, Cookie, Accept-Encoding",
            "X-Alcor-History-Coverage": "unknown",
        }
        if version:
            headers["X-Alcor-API-Version"] = str(version)
        try:
            assert_native_origin(request, settings)
            who = (
                await history_member(request, authority.db, version)
                if "authorization" in request.headers
                else None
            )
            params = request.query_params
            market, symbol = params.get("market", "").upper(), params.get("code", "").upper()
            if mode in ("sessions", "five"):
                symbol = re.sub(r"\.(OQ|N|AM|PS|K)$", "", symbol)
                if market != "US":
                    raise HTTPException(
                        400, "扩展时段首版仅支持美股" if mode == "sessions" else "五日分钟行情首版仅支持美股"
                    )
                days = 1 if mode == "sessions" else 5
            else:
                days = legacy_number(params.get("days", ""))
                if (
                    market not in ("US", "HK", "CN", "JP", "KR")
                    or days not in (1, 5)
                    or not re.fullmatch(r"[A-Z0-9._-]{1,40}", symbol)
                ):
                    raise HTTPException(400, "分时参数无效")
                days = int(days)
            if not re.fullmatch(r"[A-Z0-9._-]{1,40}", symbol):
                raise HTTPException(400, "股票代码不合法")
            who = who or await history_member(request, authority.db, version)
            if not await app.state.read_rate_limits(
                authority.db,
                (("chart-series:" + who.id, 90), ("chart-series-global", 500)),
                window_seconds=60,
            ):
                raise HTTPException(429, "请求过于频繁，请稍后重试")
            trading_day = params.get("tradingDay")
            if trading_day is not None:
                if (mode != "series" or market != "US" or days != 1
                        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", trading_day)):
                    raise HTTPException(400, "交易日参数无效")
                try:
                    datetime.strptime(trading_day, "%Y-%m-%d")
                except ValueError:
                    raise HTTPException(400, "交易日参数无效")
            points, source, revision = await observed(
                request, who, market, symbol, days, sessions=mode == "sessions",
                minimum_points=2 if mode == "series" else 1, trading_day=trading_day,
            )
            if mode == "sessions":
                selected = []
                for point in points:
                    time = point["time"]
                    session = (
                        "PRE"
                        if "04:00" <= time < "09:30"
                        else "REGULAR"
                        if "09:30" <= time <= "16:00"
                        else "AFTER"
                        if "16:00" < time < "20:00"
                        else None
                    )
                    if session:
                        selected.append({**point, "session": session})
                if not selected:
                    raise HTTPException(503, "尚无该时段真实观察点")
                value = {
                    "market": market,
                    "code": symbol,
                    "points": selected,
                    "source": source,
                    "coverage": {"pre": "04:00-09:29", "regular": "09:30-16:00", "after": "16:01-19:59", "overnight": False},
                    "sessionClassificationAuthority": "legacy_clock_ranges_not_verified_trading_calendar",
                    "actualTradingSessionKnown": False,
                    "observedCoverage": {
                        "pre": any(p["session"] == "PRE" for p in selected),
                        "regular": any(p["session"] == "REGULAR" for p in selected),
                        "after": any(p["session"] == "AFTER" for p in selected),
                        "complete": None,
                    },
                }
            elif mode == "five":
                value = {"market": market, "code": symbol, "points": points, "source": source}
            else:
                value = {
                    "market": market,
                    "code": symbol,
                    "days": days,
                    "source": source,
                    "coverage": {
                        "overnight": market == "US"
                        and any(point["time"] < "04:00" or point["time"] >= "20:00" for point in points)
                    },
                    "points": [{key: point[key] for key in ("date", "time", "price")} for point in points],
                }
            value["observationCoverage"] = {"requestedDays": days,
                "observedLocalDates": sorted({point["date"] for point in points}),
                "assurance": "observed_points_only", "complete": None}
            headers["X-Alcor-Market-Source"] = revision
            return JSONResponse(
                {"code": 0, "message": "ok", "data": value} if version else value, headers=headers
            )
        except HTTPException as exc:
            headers.update(exc.headers or {})
            if exc.status_code in (401, 403):
                headers["X-Alcor-Retire-Context"] = "true"
            return JSONResponse(
                {
                    "code": 50002 if exc.status_code >= 500 else exc.status_code * 100 + 1,
                    "message": str(exc.detail),
                }
                if version
                else {"error": str(exc.detail)},
                status_code=exc.status_code,
                headers=headers,
            )

    @app.get("/api/v1/chart-series")
    async def series_v1(request: Request):
        return await response(request, "series", 1)

    @app.get("/api/v2/chart-series")
    async def series_v2(request: Request):
        return await response(request, "series", 2)

    @app.get("/api/kline/session-day")
    async def sessions_web(request: Request):
        return await response(request, "sessions")

    @app.get("/api/v1/kline-sessions")
    async def sessions_v1(request: Request):
        return await response(request, "sessions", 1)

    @app.get("/api/v2/kline-sessions")
    async def sessions_v2(request: Request):
        return await response(request, "sessions", 2)

    @app.get("/api/kline/five-day")
    async def five(request: Request):
        return await response(request, "five")

    async def charts(request, version=None):
        headers = {"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization, Accept-Encoding"}
        if version:
            headers["X-Alcor-API-Version"] = str(version)
        try:
            assert_native_origin(request, settings)
            # On the private Unix socket there is no client IP. Do not turn
            # the per-IP limit into a lower global limit or trust client headers.
            client = request.client.host if request.client else None
            checks = ([("charts-ip:" + client, 120)] if client else []) + [("charts-global", 600)]
            if not await app.state.read_rate_limits(authority.db, checks, window_seconds=60):
                raise HTTPException(429, "请求过于频繁，请稍后再试", headers={"Retry-After": "60"})
            who = (
                await history_member(request, authority.db, version)
                if "authorization" in request.headers
                else None
            )
            try:
                body = json.loads(
                    await bounded_body(request, 65536),
                    parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
                )
            except (ValueError, UnicodeError, RecursionError):
                body = None
            raw = body.get("items") if isinstance(body, dict) else None
            raw = raw if isinstance(raw, list) else []
            if len(raw) > 100:
                raise HTTPException(400, "单次最多获取 100 只走势")
            if not raw:
                data = {"charts": {}}
            else:
                items = []
                for item in raw:
                    if (
                        not isinstance(item, dict)
                        or not isinstance(item.get("id"), str)
                        or len(item["id"].encode("utf-16-le", "surrogatepass")) // 2 > 100
                        or not isinstance(item.get("code"), str)
                        or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", item["code"].strip(JS_WHITESPACE))
                    ):
                        continue
                    try:
                        item["id"].encode("utf-8")
                    except UnicodeError:
                        continue
                    market = item.get("market") if isinstance(item.get("market"), str) else "OTHER"
                    items.append(
                        {
                            "id": item["id"],
                            "market": market.strip(JS_WHITESPACE) or "OTHER",
                            "code": item["code"].strip(JS_WHITESPACE),
                        }
                    )
                if not items:
                    raise HTTPException(400, "没有有效的股票代码")
                identities = {}
                for item in items:
                    try:
                        identity = (item["market"], security_code(item["market"], item["code"]))
                    except ValueError:
                        identity = (item["market"], item["code"])
                    if item["id"] in identities and identities[item["id"]] != identity:
                        raise HTTPException(400, "重复走势编号对应不同证券")
                    identities[item["id"]] = identity
                who = who or await history_member(request, authority.db, version)
                if not await app.state.read_rate_limit(authority.db, "charts:" + who.id, 120, window_seconds=60):
                    raise HTTPException(429, "请求过于频繁，请稍后再试", headers={"Retry-After": "60"})
                # POST is explicit observation intent; the same scope checks as
                # quote registration apply, and collection stays in the Worker.
                from .market_history_demands import prepare
                from .market_subscription_writes import subscription_items
                from .legacy_identity import native_identity
                try:
                    writer=who
                    if getattr(who,'native_client',False):writer,_=await native_identity(request,authority.db,'portfolio.write')
                    normalized=subscription_items({'items':[{'market':i['market'],'code':i['code']} for i in items if i['market'] in ('US','HK','CN')]})
                    raw_identifier = request.headers.get('x-alcor-request-id')
                    generated = raw_identifier is None
                    if generated:
                        from .market_observation_receipts import generated_history_observation_id
                        # Repeated automatic chart refreshes within the bucket
                        # reuse the accepted receipt instead of walking every
                        # item through the registration loop again.
                        identifier = generated_history_observation_id(
                            writer, normalized, days=5, minute=True, adjust='none',
                            at=datetime.now(UTC),
                        )
                    else:
                        identifier = UUID(raw_identifier)
                    source_header = request.headers.get("x-alcor-market-source")
                    if source_header and generated:
                        from uuid import uuid5
                        identifier = uuid5(identifier, str(UUID(source_header)))
                    await prepare(
                        authority, writer, identifier, normalized, 5,
                        minute=True, observation=True, opportunistic=generated,
                        **({"source_revision": source_header} if source_header else {}),
                    )
                except (HTTPException, ValueError, LockNotAvailable, QueryCanceled, PoolTimeout, TooManyRequests):
                    # Read-only App grants may consume already observed facts.
                    # A failed registration never fabricates or replays a fact.
                    pass
                explicit_revision = request.headers.get("x-alcor-market-source")
                projected_by_identity = {}
                sample_flag = body.get("sample") is True
                usable_projections = (
                    authority.db.settings.environment != "test" and len(items) <= 100
                )
                if usable_projections:
                    try:
                        async with authority.db.connection() as conn:
                            groups = {"ALL": [], "REGULAR": []}
                            for item in items:
                                market, code = identities.get(
                                    item["id"], (item["market"], item["code"])
                                )
                                session = "ALL" if market == "US" else "REGULAR"
                                groups[session].append((market, code))
                            from .market_chart_projection import read as read_projection
                            from .market_chart_projection import read_current

                            if explicit_revision is not None:
                                await authority.config(conn, who.id, UUID(explicit_revision))
                                found_by_session = {}
                                for session, pairs in groups.items():
                                    if pairs:
                                        found_by_session[session] = await read_projection(
                                            conn, who.id, UUID(explicit_revision), pairs, session,
                                        )
                                current = {}
                                for found in found_by_session.values():
                                    current.update(found)
                            else:
                                current = {}
                                for session, pairs in groups.items():
                                    if pairs:
                                        current.update(
                                            await read_current(conn, who.id, pairs, session)
                                        )
                            licensed = {}
                            for identity, entry in current.items():
                                if explicit_revision is not None:
                                    payload = entry[0]
                                else:
                                    revision, payload, _generation = entry
                                    if revision not in licensed:
                                        try:
                                            await authority.config(conn, who.id, UUID(revision))
                                            licensed[revision] = True
                                        except HTTPException:
                                            licensed[revision] = False
                                    if not licensed[revision]:
                                        continue
                                projected_by_identity[identity] = {
                                    "date": payload["date"],
                                    "stale": payload.get("stale"),
                                    "sourceObservedAt": payload["sourceObservedAt"],
                                    "expectedSessionKnown": payload.get("expectedSessionKnown", False),
                                    "points": payload["sampled"] if sample_flag else payload["points"],
                                    "source": payload["source"],
                                }
                    except Exception:  # noqa: BLE001 -- projection is an optional fast path
                        projected_by_identity = {}
                values = {}
                fallback_used = 0
                for item in items:
                    try:
                        identity = identities.get(item["id"], (item["market"], item["code"]))
                        if identity in projected_by_identity:
                            values[item["id"]] = projected_by_identity[identity]
                            continue
                        # A request must not replay retained originals for an
                        # unbounded page: during a cold start that both holds
                        # the pool for many seconds and multiplies every retry.
                        # Serve what is ready; the Worker fills projections.
                        if fallback_used >= 10:
                            headers["Retry-After"] = "3"
                            continue
                        fallback_used += 1
                        rows, policy, query, _ = await read_minute_rows(
                            history, who, item["market"], item["code"],
                            session="ALL" if item["market"] == "US" else "REGULAR",
                            source_revision=explicit_revision,
                        )
                        if len(rows) > 16000:
                            raise HTTPException(503, "分时原始记录超过读取预算")
                        points = minute_points(
                            rows, policy, query, 1, authority.clock() if authority.clock else None,
                            session_day=item["market"] == "US",
                        )
                        if len(points) < 2:
                            continue
                        latest = max(point["date"] for point in points)
                        selected = [
                            {key: point[key] for key in ("time", "price", "volume")}
                            for point in points
                            if point["date"] == latest
                        ]
                        source_time = datetime.fromisoformat(latest + "T" + selected[-1]["time"]).replace(
                            tzinfo=ZoneInfo(ZONES[item["market"]])
                        )
                        values[item["id"]] = {
                            "date": latest,
                            "stale": None,
                            "sourceObservedAt": source_time.isoformat(),
                            "expectedSessionKnown": False,
                            "points": sample_points(selected) if body.get("sample") is True else selected,
                            "source": policy.source,
                        }
                    except HTTPException as exc:
                        if exc.status_code in (401, 403, 409):
                            raise
                        retry_after = (exc.headers or {}).get("Retry-After")
                        if exc.status_code == 503 and retry_after:
                            if not values:
                                raise
                            headers["Retry-After"] = retry_after
                            break
                    except (PoolTimeout, TooManyRequests, LockNotAvailable, QueryCanceled):
                        # The pool is saturated by other readers. Return the
                        # ready charts instead of failing the whole page after
                        # another checkout timeout.
                        headers["Retry-After"] = "3"
                        break
                data = {"charts": values}
                headers["X-Alcor-Chart-State"] = "observed" if len(values) == len(identities) else "partial"
            raw = json.dumps(
                {"code": 0, "message": "ok", "data": data} if version else data,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ).encode()
            if gzip_allowed(request.headers.get("accept-encoding", "")):
                packed = await asyncio.to_thread(gzip.compress, raw, mtime=0)
                if len(packed) < len(raw):
                    raw = packed
                    headers["Content-Encoding"] = "gzip"
            return Response(raw, media_type="application/json", headers=headers)
        except HTTPException as exc:
            headers.update(exc.headers or {})
            if exc.status_code in (401, 403):
                headers["X-Alcor-Retire-Context"] = "true"
            return JSONResponse(
                {
                    "code": 50002 if exc.status_code >= 500 else exc.status_code * 100 + 1,
                    "message": str(exc.detail),
                }
                if version
                else {"error": str(exc.detail)},
                status_code=exc.status_code,
                headers=headers,
            )

    @app.post("/api/charts")
    async def charts_web(request: Request):
        return await charts(request)

    @app.post("/api/v1/charts")
    async def charts_v1(request: Request):
        return await charts(request, 1)

    @app.post("/api/v2/charts")
    async def charts_v2(request: Request):
        return await charts(request, 2)
