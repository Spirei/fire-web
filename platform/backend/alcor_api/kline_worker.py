"""Low-priority admission for the existing, resumable market.history lane."""

import asyncio
import logging
from datetime import timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from . import kline_directory
from .fx_reference import external_delivery_blocked
from .kline_archive import (
    BEIJING,
    DAY,
    MARKETS,
    choose_interval,
    clock,
    daily,
    daily_budget,
    enqueue,
    in_slot,
    inspect_series,
    intervals,
    key,
    seed,
    sessions,
)
from .market_contract import ZONES
from .market_transport import Transport

LOG = logging.getLogger("alcor.kline")


async def status(conn, owner, now, state, delay):
    await conn.execute(
        """UPDATE kline_plans SET state=%s,last_run=%s,next_tick=%s WHERE owner_id=%s""",
        (state, now, now + timedelta(seconds=delay), owner),
    )
    return state


async def select_plan(authority, conn, now):
    plan = await (
        await conn.execute(
            """SELECT p.* FROM kline_plans p JOIN users u ON p.owner_id=u.id
        WHERE p.enabled AND p.next_tick<=%s AND u.active AND u.role='admin'
        ORDER BY p.next_tick LIMIT 1 FOR UPDATE OF p SKIP LOCKED""",
            (now,),
        )
    ).fetchone()
    if not plan or await external_delivery_blocked(conn):
        return None
    owner, rev = plan["owner_id"], plan["source_revision"]
    try:
        _, policy = await authority.config(conn, owner, rev)
        if policy.source != "futu" or not {"futu.quota", "bars.day"}.issubset(policy.purposes):
            raise HTTPException(403)
    except HTTPException:
        await status(conn, owner, now, "unauthorized", 300)
        return None
    # Lease across provider IO. A changed plan cannot accept the old result.
    await conn.execute(
        "UPDATE kline_plans SET next_tick=%s WHERE owner_id=%s", (now + timedelta(seconds=90), owner)
    )
    return plan, policy


async def reconcile(conn, item, now):
    work = await (
        await conn.execute(
            """SELECT s.generation,t.status,t.attempts,t.lease_until,
        j.last_source_error,c.assurance FROM market_streams s LEFT JOIN tasks t ON t.id=s.current_task_id
        LEFT JOIN market_data_jobs j ON j.task_id=t.id
        LEFT JOIN market_coverage_receipts c ON c.owner_id=s.owner_id AND c.task_id=t.id
        WHERE s.owner_id=%s AND s.id=%s""",
            (item["owner_id"], item["stream_id"]),
        )
    ).fetchone()
    if work["generation"] < item["generation"]:
        if item["last_attempt"] + timedelta(minutes=10) > now:
            return False
    elif work["status"] in ("queued", "running", "cancel_requested") and not (
        work["attempts"] >= 3 and work["lease_until"] and work["lease_until"] < now
    ):
        return False
    success = (
        work["generation"] == item["generation"]
        and work["status"] == "succeeded"
        and work["assurance"]
        and "partial_records" not in work["assurance"]
    )
    failures = 0 if success else min(item["failures"] + 1, 10)
    delay = 0 if success else min(86400, 300 * 2**failures)
    await conn.execute(
        """UPDATE market_demands SET revoked_at=now() WHERE owner_id=%s AND stream_id=%s
        AND origin='kline.archive' AND revoked_at IS NULL""",
        (item["owner_id"], item["stream_id"]),
    )
    await conn.execute(
        """UPDATE kline_items SET stream_id=NULL,generation=NULL,state=%s,last_issue=%s,
        failures=%s,next_due=%s WHERE owner_id=%s AND source_revision=%s AND market=%s AND code=%s""",
        (
            "received" if success else "retry",
            None if success else work["last_source_error"] or "unconfirmed",
            failures,
            now + timedelta(seconds=delay),
            *key(item),
        ),
    )
    return True


async def remember(conn, item, summary, now, state, delay):
    await conn.execute(
        """UPDATE kline_items SET first_day=%s,last_day=%s,
        day_count=%s,gaps=%s,data_bytes=%s,last_collected=%s,checked_at=%s,state=%s,next_due=%s,
        on_demand=CASE WHEN %s THEN false ELSE on_demand END
        WHERE owner_id=%s AND source_revision=%s AND market=%s AND code=%s""",
        (
            summary[0],
            summary[1],
            *summary[3:7],
            now,
            state,
            now + timedelta(seconds=delay),
            state in ("limited", "current", "gap_wait"),
            *key(item),
        ),
    )
    await record_archive_day(conn, item, summary)


async def record_archive_day(conn, item, summary):
    collected = summary[6]
    if not collected or not summary[3]:
        return
    # Existing metadata can populate its real last archive day on the next review.
    # Within a day, a retry or an older observation must not replace newer coverage.
    await conn.execute(
        """INSERT INTO kline_archive_days(owner_id,source_revision,market,code,archive_day,
        collected_at,day_count,week_count,month_count,year_count)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(owner_id,source_revision,archive_day,market,code) DO UPDATE SET
        collected_at=excluded.collected_at,day_count=excluded.day_count,week_count=excluded.week_count,
        month_count=excluded.month_count,year_count=excluded.year_count
        WHERE kline_archive_days.collected_at<excluded.collected_at""",
        (*key(item), collected.astimezone(BEIJING).date(), collected, summary[3], *summary[7]),
    )


async def plan_one(authority, conn, plan, policy, now):
    owner, rev = plan["owner_id"], plan["source_revision"]
    today = now.astimezone(BEIJING).date()
    slot = in_slot(plan, now)
    markets = [m for m in MARKETS if m in policy.markets]
    if plan["next_seed"] <= now:
        await seed(conn, owner, rev, markets)
        await conn.execute(
            "UPDATE kline_plans SET next_seed=%s WHERE owner_id=%s", (now + timedelta(minutes=30), owner)
        )
    active = await (
        await conn.execute(
            "SELECT * FROM kline_items WHERE owner_id=%s AND stream_id IS NOT NULL FOR UPDATE", (owner,)
        )
    ).fetchone()
    if active:
        if not await reconcile(conn, active, now):
            return await status(conn, owner, now, "running", 4)
        if active["source_revision"] == rev:
            days = await sessions(conn, active["market"], now, owner, rev)
            if days:
                summary = await inspect_series(conn, active, days)
                await conn.execute(
                    """UPDATE kline_items SET first_day=%s,last_day=%s,day_count=%s,gaps=%s,data_bytes=%s,last_collected=%s,
                    checked_at=%s WHERE owner_id=%s AND source_revision=%s AND market=%s AND code=%s""",
                    (summary[0], summary[1], *summary[3:7], now, *key(active)),
                )
                await record_archive_day(conn, active, summary)
    used = await (
        await conn.execute(
            """SELECT count(*) AS n FROM kline_items
        WHERE owner_id=%s AND source_revision=%s AND admitted_on=%s""",
            (owner, rev, today),
        )
    ).fetchone()
    calendar = {m: await sessions(conn, m, now, owner, rev) for m in markets}
    ends = {m: next(iter(days)).isoformat() for m, days in calendar.items() if days}
    for market in markets:
        if market not in ends:
            hold = await (
                await conn.execute(
                    """SELECT 1 FROM kline_calendars WHERE owner_id=%s AND
                source_revision=%s AND market=%s AND retry_at>%s""",
                    (owner, rev, market, now),
                )
            ).fetchone()
            if not hold:
                return await status(conn, owner, now, "calendar_" + market, 5)
    if not ends:
        return await status(conn, owner, now, "calendar", 300)
    added = used["n"]
    fresh = plan["quota_at"] is not None and now - plan["quota_at"] < timedelta(minutes=2)
    budget = daily_budget(plan, added) if fresh else None
    allow_new = (plan["daily_limit"] is None or added < plan["daily_limit"]) and (
        budget is None or added < budget or plan["quota_left"] <= plan["reserve"]
    )
    picks = await (
        await conn.execute(
            """
        SELECT * FROM kline_items WHERE owner_id=%s AND source_revision=%s AND NOT identity_conflict
          AND market=ANY(%s) AND stream_id IS NULL AND next_due<=%s
          AND (priority<3 OR (on_demand AND %s) OR (%s AND (priority=3 OR %s OR admitted_on IS NOT NULL)))
          AND (priority<3 OR admitted_on IS NOT NULL OR %s)
        ORDER BY CASE WHEN priority<3 AND last_day IS DISTINCT FROM (%s::jsonb->>market)::date THEN 0
                 WHEN on_demand THEN 1 ELSE 2 END,
          CASE WHEN last_day IS NULL THEN priority ELSE 4 END,
          last_attempt NULLS FIRST,checked_at NULLS FIRST,md5(code||market) LIMIT 12
        """,
            (
                owner,
                rev,
                list(ends),
                now,
                plan["opportunistic"],
                slot,
                plan["expand_catalog"],
                allow_new,
                Jsonb(ends),
            ),
        )
    ).fetchall()
    for item in picks:
        days = calendar[item["market"]]
        summary = await inspect_series(conn, item, days)
        seen = await intervals(conn, item)
        # Only paid, recent requests may opportunistically extend a cold symbol.
        recent = any(w["created_at"] > now - 6 * DAY and w["point_count"] > 0 for w in seen)
        auto = item["on_demand"] and plan["opportunistic"] and recent
        window, reason = choose_interval(
            days, summary, seen, now, deep=slot or auto, listing=item["listing_day"]
        )
        if not window or not (slot or auto or (item["priority"] < 3 and reason == "close")):
            delay = 1800 if reason in ("gap_wait", "limited", "pending_close") else 300
            if not slot:
                local = now.astimezone(BEIJING)
                mins = (plan["start_minute"] - local.hour * 60 - local.minute) % 1440
                delay = min(delay, max(10, mins * 60 - local.second))
            await remember(conn, item, summary, now, reason if not window else "waiting", delay)
            continue
        query = daily(item["market"], item["code"], *window)
        authority.validate_query(policy, query)
        existing = await (
            await conn.execute(
                """SELECT 1 FROM market_streams s LEFT JOIN tasks t ON t.id=s.current_task_id
            WHERE s.owner_id=%s AND s.source_revision=%s AND s.query->>'market'=%s AND s.query->>'code'=%s
              AND s.query->>'frame'='day' AND s.query->>'adjust'='none' AND s.query->>'instrument'='equity'
              AND s.query->>'start'<=%s AND s.query->>'through'>=%s
              AND (t.status IN ('queued','running','cancel_requested') OR
                   s.demand_generation>coalesce((t.payload->>'demandGeneration')::bigint,0)
                   AND EXISTS(SELECT 1 FROM market_demands d WHERE d.owner_id=s.owner_id AND d.stream_id=s.id
                     AND d.revoked_at IS NULL AND (d.expires_at IS NULL OR d.expires_at>now()))) LIMIT 1""",
                (*key(item), query.through, query.start),
            )
        ).fetchone()
        if existing:
            await remember(conn, item, summary, now, "coalesced", 30)
            continue
        if not fresh:
            return await status(conn, owner, now, "check_quota", 1)
        if plan["quota_left"] is None or plan["quota_left"] <= plan["reserve"]:
            return await status(conn, owner, now, "reserved", 125)
        await remember(conn, item, summary, now, reason, 0)
        if await enqueue(conn, item, query, now, reason):
            if item["priority"] >= 3 and item["admitted_on"] is None:
                await conn.execute(
                    """UPDATE kline_items SET admitted_on=%s WHERE owner_id=%s AND source_revision=%s
                    AND market=%s AND code=%s""",
                    (today, *key(item)),
                )
            # Conservatively debit a new symbol until OpenD refreshes the counters.
            if not recent:
                await conn.execute("UPDATE kline_plans SET quota_at=NULL WHERE owner_id=%s", (owner,))
            return await status(conn, owner, now, "running", 5)
    return await status(conn, owner, now, "waiting", 10 if picks else 60)


async def tick(authority, transport):
    now = clock(authority)
    async with authority.db.connection() as conn, conn.transaction():
        result = await select_plan(authority, conn, now)
    if not result:
        return "idle"
    plan, policy = result
    owner = plan["owner_id"]
    quota = None
    venue = None
    catalog = None
    calendar = plan["state"].removeprefix("calendar_") if plan["state"].startswith("calendar_") else None
    if calendar in MARKETS and calendar in policy.markets:
        today = now.astimezone(ZoneInfo(ZONES[calendar])).date()
        first, last = today - 350 * DAY, today + 7 * DAY
        try:
            trade_dates = await kline_directory.trading_days(transport, policy, calendar, first, last)
        except (TimeoutError, ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError):
            trade_dates = []
    elif plan["state"] == "check_quota":
        try:
            q = (await transport.diagnostic(policy, "futu.quota"))["historyKl"]
            if all(type(q.get(k)) is int and 0 <= q[k] < 2**31 for k in ("used_quota", "remain_quota")):
                quota = (q["used_quota"], q["remain_quota"])
        except (TimeoutError, ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError):
            pass
    elif plan["expand_catalog"] and in_slot(plan, now):
        venue = next(
            (
                v
                for v, m in kline_directory.VENUES.items()
                if m in policy.markets
                and plan["directory_checks"].get(v, {}).get("retry", 0) <= now.timestamp()
            ),
            None,
        )
        if venue:
            try:
                catalog = await kline_directory.fetch(transport, policy, venue)
            except (TimeoutError, ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError):
                pass
    async with authority.db.connection() as conn, conn.transaction():
        lock = await (
            await conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok", ("market-owner:" + owner,)
            )
        ).fetchone()
        if not lock["ok"]:
            return await status(conn, owner, now, "busy", 5)
        current = await (
            await conn.execute(
                """SELECT p.* FROM kline_plans p JOIN users u ON u.id=p.owner_id
              WHERE p.owner_id=%s AND p.enabled AND p.revision=%s AND u.active AND u.role='admin' FOR UPDATE OF p""",
                (owner, plan["revision"]),
            )
        ).fetchone()
        if not current or await external_delivery_blocked(conn):
            return "changed"
        _, live = await authority.config(conn, owner, plan["source_revision"])
        if live.fingerprint != policy.fingerprint:
            return "changed"
        if calendar in MARKETS and calendar in policy.markets:
            # Cache calendar hints only for this source. Never manufacture bars from the calendar.
            await conn.execute(
                """INSERT INTO kline_calendars(owner_id,source_revision,market,since_day,through_day,trading_days,retry_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(owner_id,source_revision,market) DO UPDATE SET
                retry_at=excluded.retry_at,since_day=coalesce(excluded.since_day,kline_calendars.since_day),
                through_day=coalesce(excluded.through_day,kline_calendars.through_day),
                trading_days=CASE WHEN excluded.through_day IS NULL THEN kline_calendars.trading_days ELSE excluded.trading_days END""",
                (
                    owner,
                    plan["source_revision"],
                    calendar,
                    first if trade_dates else None,
                    last if trade_dates else None,
                    trade_dates,
                    now + timedelta(hours=6),
                ),
            )
        if plan["state"] == "check_quota":
            if quota is None:
                await conn.execute(
                    "UPDATE kline_plans SET quota_at=NULL,quota_used=NULL,quota_left=NULL WHERE owner_id=%s",
                    (owner,),
                )
                return await status(conn, owner, now, "quota_unknown", 180)
            await conn.execute(
                "UPDATE kline_plans SET quota_at=%s,quota_used=%s,quota_left=%s WHERE owner_id=%s",
                (now, *quota, owner),
            )
            current.update(quota_at=now, quota_used=quota[0], quota_left=quota[1])
        if venue:
            checks = plan["directory_checks"]
            checks[venue] = {
                "at": now.isoformat(),
                "count": len(catalog) if catalog else None,
                "retry": now.timestamp() + (7 * 86400 if catalog else 86400),
            }
            await conn.execute(
                "UPDATE kline_plans SET directory_checks=%s WHERE owner_id=%s", (Jsonb(checks), owner)
            )
            if catalog:
                for start in range(0, len(catalog), 1000):
                    await conn.execute(
                        """INSERT INTO kline_items(owner_id,source_revision,market,code,name,provider_id,listing_day)
                        SELECT %s,%s,market,code,name,provider_id,listing_day FROM jsonb_to_recordset(%s)
                        AS r(market text,code text,name text,provider_id text,listing_day date)
                        ON CONFLICT(owner_id,source_revision,market,code) DO UPDATE SET
                          identity_conflict=kline_items.provider_id IS NOT NULL AND kline_items.provider_id<>excluded.provider_id,
                          listing_day=coalesce(excluded.listing_day,kline_items.listing_day),
                          provider_id=coalesce(kline_items.provider_id,excluded.provider_id),name=excluded.name""",
                        (owner, plan["source_revision"], Jsonb(catalog[start : start + 1000])),
                    )
        return await plan_one(authority, conn, current, policy, now)


async def loop(authority, stop, current):
    transport = Transport(authority.db, target_provider=lambda: targets(authority))
    try:
        while not stop.is_set():
            if current():
                try:
                    await tick(authority, transport)
                except Exception as exc:  # noqa: BLE001 - isolate this optional worker from the main market lane
                    LOG.warning("kline_archive_unavailable type=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=4)
            except TimeoutError:
                pass
    finally:
        await transport.close()


def targets(authority):
    from .dividend_sources import Target

    return tuple(Target(**t) for t in authority.db.settings.dividend_source_targets)
