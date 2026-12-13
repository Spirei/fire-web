"""Owner-only unadjusted daily archive planning. The existing market worker owns all bar IO."""

import json
from dataclasses import asdict
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from .kline_directory import normalize
from .market_contract import ZONES, Query, digest, series_fingerprint
from .portfolio_daily import CAPTURE_DELAY, REGULAR_CLOSE
from .portfolio_daily_history import HELD_SECURITIES

BEIJING = ZoneInfo("Asia/Shanghai")
DAY = timedelta(days=1)
MARKETS = ("US", "HK", "CN")


def daily_budget(plan, added):
    """Spread spare symbols over a rolling week. Never count a used slot twice."""
    left = plan["quota_left"]
    if left is None or plan["quota_at"] is None:
        return None
    spare = max(0, left - plan["reserve"])
    target = (spare + added + 6) // 7
    if plan["daily_limit"] is not None:
        target = min(target, plan["daily_limit"])
    return max(added, min(target, added + spare))


def clock(authority):
    return authority.clock() if authority.clock else datetime.now(UTC)


def in_slot(plan, now):
    local = now.astimezone(BEIJING)
    return (local.hour * 60 + local.minute - plan["start_minute"]) % 1440 < plan["duration"]


def daily(market, symbol, first, last):
    return Query(
        "bars", market, symbol, "day", "none", start=first.isoformat(), through=last.isoformat()
    ).validate()


def floor_day(today):
    try:
        return today.replace(year=today.year - 20)
    except ValueError:
        return today.replace(year=today.year - 20, day=28)


async def sources(authority, conn, owner):
    return [
        (revision, policy)
        for revision, policy in await authority.approved_sources(conn, owner)
        if policy.source == "futu"
        and policy.source_version == "futu-sdk-records-v1"
        and "bars.day" in policy.purposes
        and "futu.quota" in policy.purposes
        and set(MARKETS).intersection(policy.markets)
    ]


async def sessions(conn, market, now, owner=None, rev=None):
    zone = ZoneInfo(ZONES[market])
    today = now.astimezone(zone).date()
    rows = await (
        await conn.execute(
            """
        SELECT day,status,coalesce(auction_latest,continuous_close) AS end_time
        FROM market_calendar_days d JOIN market_calendar_active a ON a.revision=d.revision
        WHERE market=%s AND day BETWEEN %s AND %s ORDER BY day DESC
    """,
            (market, floor_day(today), today),
        )
    ).fetchall()
    if owner and rev:
        fallback = await (
            await conn.execute(
                """SELECT since_day,through_day,trading_days FROM kline_calendars
          WHERE owner_id=%s AND source_revision=%s AND market=%s AND through_day IS NOT NULL""",
                (owner, rev, market),
            )
        ).fetchone()
        if fallback:
            # Prefer the published local session, including early closes and exceptional holidays.
            # Without a reliable early-close clock wait until regular close.
            known = {r["day"]: r for r in rows}
            open_days = set(fallback["trading_days"])
            cursor = min(fallback["through_day"], today)
            while cursor >= max(fallback["since_day"], floor_day(today)):
                if cursor not in known or known[cursor]["status"] == "unknown":
                    known[cursor] = {
                        "day": cursor,
                        "status": "trading" if cursor in open_days else "holiday",
                        "end_time": None,
                    }
                cursor -= DAY
            rows = [known[d] for d in sorted(known, reverse=True)]
    days = {}
    for offset, row in enumerate(rows):
        if not days and (row["day"] != today - offset * DAY or row["status"] == "unknown"):
            return {}
        if row["status"] not in ("trading", "half_day"):
            continue
        close = time.fromisoformat(row["end_time"]) if row["end_time"] else REGULAR_CLOSE[market]
        stamp = datetime.combine(row["day"], close, zone)
        if stamp + CAPTURE_DELAY <= now:
            days[row["day"]] = stamp
    return days


async def seed(conn, owner, revision, markets):
    # Only identities, never balances, order details, or accounts, enter the archive.
    raw = await (
        await conn.execute(
            f"""
        WITH held AS ({HELD_SECURITIES}), owner AS (SELECT %s::text AS uid)
        SELECT market,code,0 priority,NULL::text rid FROM held,owner WHERE owner_id=uid
        UNION ALL SELECT p.market,p.code,1,p.id FROM portfolio_records p,owner
        WHERE p.owner_id=uid AND p.deleted_at IS NULL AND (p.watch_group_id IS NOT NULL
            OR p.broker_account_id IS NULL AND p.history_state!='has_trades')
        UNION ALL SELECT p.market,p.code,2,NULL FROM portfolio_records p,owner
        WHERE p.owner_id=uid AND EXISTS (SELECT 1 FROM trade_ledger t WHERE t.owner_id=uid
            AND t.record_id=p.id AND t.account_kind='real' AND t.side IN ('buy','sell'))
        UNION ALL SELECT j->>'market',j->>'code',2,NULL FROM owner,native_ledger_heads h
          CROSS JOIN LATERAL jsonb_array_elements(h.snapshot->'orders') j
          WHERE h.owner_id=uid AND j->>'status'='filled' AND j->>'side' IN ('buy','sell')
        UNION ALL SELECT fill->>'market',fill->>'code',2,NULL FROM native_synced_fills f,owner
          WHERE owner_id=uid AND NOT EXISTS (SELECT 1 FROM native_ledger_heads WHERE owner_id=uid)
        UNION ALL SELECT item->>'market',item->>'code',2,NULL FROM native_synced_orders o,owner
          WHERE owner_id=uid AND o.status='filled' AND NOT EXISTS (SELECT 1 FROM native_ledger_heads WHERE owner_id=uid)
    """,
            (owner,),
        )
    ).fetchall()
    hidden = set()
    for row in await (
        await conn.execute(
            "SELECT field FROM watch_display_fields WHERE owner_id=%s AND value='true'::jsonb", (owner,)
        )
    ).fetchall():
        try:
            parts = json.loads(row["field"])
        except ValueError:
            continue
        if isinstance(parts, list) and len(parts) == 2 and parts[0] == "hidden" and isinstance(parts[1], str):
            hidden.add(parts[1])
    items = {}
    for row in raw:
        if row["market"] not in markets or row["rid"] in hidden:
            continue
        try:
            key = row["market"], normalize(row["market"], row["code"])
        except ValueError:
            continue
        items[key] = min(row["priority"], items.get(key, 4))
    # Keep history when a position is closed, but recalculate who gets priority.
    await conn.execute(
        """UPDATE kline_items SET priority=4 WHERE owner_id=%s AND source_revision=%s
                          AND priority<3""",
        (owner, revision),
    )
    if items:
        await conn.execute(
            """INSERT INTO kline_items(owner_id,source_revision,market,code,priority)
          SELECT %s,%s,market,code,priority FROM unnest(%s::text[],%s::text[],%s::smallint[]) v(market,code,priority)
          ON CONFLICT(owner_id,source_revision,market,code) DO UPDATE SET priority=excluded.priority""",
            (owner, revision, [k[0] for k in items], [k[1] for k in items], list(items.values())),
        )
    # Adopt historical data already collected by the legitimate, explicit App/Web history path.
    await conn.execute(
        """INSERT INTO kline_items(owner_id,source_revision,market,code,priority)
        SELECT DISTINCT owner_id,source_revision,query->>'market',query->>'code',3 FROM market_streams
        WHERE owner_id=%s AND source_revision=%s AND query->>'market'=ANY(%s) AND query->>'instrument'='equity'
          AND query->>'kind'='bars' AND query->>'frame'='day' AND query->>'adjust'='none'
        ON CONFLICT DO NOTHING""",
        (owner, revision, list(markets)),
    )


async def request_item(conn, owner, revision, market, symbol, now):
    await conn.execute(
        """INSERT INTO kline_items(owner_id,source_revision,market,code,priority,on_demand,requested_at,next_due)
        VALUES(%s,%s,%s,%s,3,true,%s,%s)
        ON CONFLICT(owner_id,source_revision,market,code) DO UPDATE SET
        priority=least(kline_items.priority,3),on_demand=true,requested_at=excluded.requested_at,
        next_due=CASE WHEN kline_items.failures=0 THEN least(kline_items.next_due,now()) ELSE kline_items.next_due END
        WHERE NOT kline_items.on_demand AND NOT kline_items.identity_conflict
          AND (kline_items.requested_at IS NULL OR kline_items.requested_at<excluded.requested_at-interval '10 minutes')""",
        (owner, revision, market, symbol, now, now),
    )


async def observe(conn, owner, items, now):
    # Called only inside already authenticated registration transactions. GET stays read-only.
    plan = await (
        await conn.execute(
            """SELECT source_revision FROM kline_plans
        WHERE owner_id=%s AND enabled""",
            (owner,),
        )
    ).fetchone()
    if plan:
        for item in items:
            if item.get("instrument", "equity") == "equity" and item["market"] in MARKETS:
                try:
                    symbol = normalize(item["market"], item["code"])
                except ValueError:
                    continue
                await request_item(conn, owner, plan["source_revision"], item["market"], symbol, now)
        return plan["source_revision"]
    return None


async def inspect_series(conn, item, days):
    owner, rev, market, symbol = key(item)
    target = next(iter(days))
    fingerprint = series_fingerprint(daily(market, symbol, target, target))
    raw = await (
        await conn.execute(
            """
        SELECT DISTINCT ON (1) (source_time AT TIME ZONE %s)::date AS day,p.observed_at AS observed,
        pg_column_size(f.contents) AS nbytes
        FROM market_facts f JOIN market_source_pages p ON p.owner_id=f.owner_id AND p.id=f.page_id
        WHERE f.owner_id=%s AND f.source_revision=%s AND series_fingerprint=%s AND source_time<%s
        ORDER BY 1,p.observed_at DESC,f.sequence DESC
    """,
            (
                ZONES[market],
                owner,
                rev,
                fingerprint,
                datetime.combine(target + DAY, time.min, ZoneInfo(ZONES[market])),
            ),
        )
    ).fetchall()
    seen = {r["day"] for r in raw}
    first, last = (min(seen), max(seen)) if seen else (None, None)
    confirmed = last if last and last in days and raw[-1]["observed"] >= days[last] else None
    gaps = [d for d in days if first and first < d < last and d not in seen]
    return (
        first,
        last,
        confirmed,
        len(seen),
        gaps,
        sum(r["nbytes"] for r in raw),
        max((r["observed"] for r in raw), default=None),
        (
            len({d - timedelta(days=d.weekday()) for d in seen}),
            len({(d.year, d.month) for d in seen}),
            len({d.year for d in seen}),
        ),
    )


def key(item):
    return item["owner_id"], item["source_revision"], item["market"], item["code"]


async def intervals(conn, item):
    return await (
        await conn.execute(
            """
        SELECT c.window_from AS lo,c.window_through AS hi,c.created_at,c.point_count
        FROM market_streams s JOIN market_coverage_receipts c ON c.owner_id=s.owner_id AND c.stream_id=s.id
        WHERE s.owner_id=%s AND s.source_revision=%s AND s.query->>'market'=%s AND s.query->>'code'=%s
          AND s.query->>'kind'='bars' AND s.query->>'frame'='day' AND s.query->>'adjust'='none'
          AND s.query->>'instrument'='equity' AND s.query->>'session'='REGULAR'
          AND c.assurance NOT LIKE '%%partial_records' ORDER BY lo
    """,
            key(item),
        )
    ).fetchall()


def choose_interval(days, summary, windows, now, *, deep, listing=None):
    """A completed page proves one attempted interval, not all expected trading dates."""
    first, last, confirmed, _, gaps = summary[:5]
    end = next(iter(days))
    lower = floor_day(end)
    # Near close a page can predate settlement, even when it contains today's date.
    # An unchanged close can deduplicate against a pre-close observation. A clean
    # one-day receipt with exactly one actual bar also settles that day's request.
    settled = last == end and any(
        w["hi"] == w["lo"] == end and w["point_count"] == 1 and w["created_at"] >= days[end] for w in windows
    )
    if confirmed != end and not settled:
        if any(
            w["hi"] >= end >= w["lo"]
            and w["created_at"] >= days[end]
            and (last != end or not w["point_count"])
            and w["created_at"] > now - timedelta(hours=6)
            for w in windows
        ):
            return None, "pending_close"
        return (
            max(
                lower,
                end - 89 * DAY,
                (last + DAY if last and last < end else end if last else end - 89 * DAY),
            ),
            end,
        ), "close"
    if not deep:
        return None, "current"
    # Batch adjacent missing trading days together. Skip a recent empty day
    # (e.g. suspension) and never fill weekends/holidays with invented prices.
    missing = set(gaps)
    hi = lo = None
    for day in days:
        if hi and (day not in missing or day < hi - 89 * DAY):
            break
        if day not in missing:
            continue
        if any(w["lo"] <= day <= w["hi"] and w["created_at"] > now - 7 * DAY for w in windows):
            if hi:
                break
            continue
        hi = hi or day
        lo = day
    if hi:
        return (lo, hi), "gap"
    # Start from the directory date if consistent with the observed series.
    # Probe before it once, then fall back to the source floor if contradicted.
    hint = listing if listing and lower < listing <= (first or end) else None
    cur = hint or lower
    for w in windows:
        if w["lo"] > cur:
            break
        cur = max(cur, w["hi"] + DAY)
    if cur < end:
        stop = min([end] + [w["lo"] for w in windows if w["lo"] > cur])
        return (cur, min(cur + 89 * DAY, stop - DAY)), "early"
    if hint and not any(w["lo"] < hint <= w["hi"] + DAY for w in windows):
        return (max(lower, hint - 90 * DAY), hint - DAY), "early"
    # Avoid rechecking the moving tail every day.
    if len(days) >= 5 and not any(
        w["hi"] - w["lo"] >= 4 * DAY and w["created_at"] > now - 7 * DAY and w["hi"] >= end - 8 * DAY
        for w in windows
    ):
        return (list(days)[4], end), "review"
    return None, "limited" if not gaps else "gap_wait"


async def enqueue(conn, item, query, now, reason):
    owner, rev, _market, _symbol = key(item)
    data = asdict(query)
    stream = await (
        await conn.execute(
            """
        INSERT INTO market_streams(owner_id,id,source_revision,query_fingerprint,query) VALUES(%s,%s,%s,%s,%s)
        ON CONFLICT(owner_id,source_revision,query_fingerprint) DO UPDATE SET query=excluded.query
        RETURNING id,generation,demand_generation,current_task_id""",
            (owner, uuid4(), rev, digest(data), Jsonb(data)),
        )
    ).fetchone()
    if stream["current_task_id"]:
        task = await (
            await conn.execute("SELECT status FROM tasks WHERE id=%s", (stream["current_task_id"],))
        ).fetchone()
        if task and task["status"] in ("queued", "running", "cancel_requested"):
            return False
    await conn.execute(
        """INSERT INTO market_demands(owner_id,stream_id,principal,session_version,expires_at,hot_until,origin)
        SELECT id,%s,'kline.archive',session_version,clock_timestamp()+interval '10 minutes',clock_timestamp(),'kline.archive'
        FROM users WHERE id=%s AND active AND role='admin'
        ON CONFLICT(owner_id,stream_id,principal) DO UPDATE SET revision=market_demands.revision+1,
        session_version=excluded.session_version,expires_at=excluded.expires_at,revoked_at=NULL""",
        (stream["id"], owner),
    )
    await conn.execute(
        "UPDATE market_streams SET demand_generation=demand_generation+1 WHERE owner_id=%s AND id=%s",
        (owner, stream["id"]),
    )
    await conn.execute(
        """UPDATE kline_items SET stream_id=%s,generation=%s,last_attempt=%s,state=%s,on_demand=false,
        last_issue=NULL WHERE owner_id=%s AND source_revision=%s AND market=%s AND code=%s""",
        (stream["id"], stream["generation"] + 1, now, reason, *key(item)),
    )
    return True


async def reusable_stream(conn, owner, revision, query, count, now):
    """Return a successful owner stream only if its series already spans the requested closed days."""
    if query.kind != "bars" or query.adjust != "none" or query.frame != "day" or query.instrument != "equity":
        return None
    days = await sessions(conn, query.market, now, owner, revision)
    target = next(iter(days), None)
    if not target:
        return None
    match = await (
        await conn.execute(
            """
        SELECT s.id FROM kline_items i
        JOIN market_streams s ON s.owner_id=i.owner_id AND s.source_revision=i.source_revision
            AND s.query->>'market'=i.market AND s.query->>'code'=i.code
        JOIN tasks t ON t.id=s.current_task_id AND t.owner_id=i.owner_id AND t.status='succeeded'
        JOIN market_coverage_receipts c ON c.owner_id=i.owner_id AND c.stream_id=s.id AND c.task_id=t.id
        WHERE i.owner_id=%s AND i.source_revision=%s AND i.market=%s AND i.code=%s
          AND NOT i.identity_conflict AND i.day_count>=%s AND i.last_day=%s
          AND NOT EXISTS (SELECT 1 FROM unnest(i.gaps) g WHERE g>=%s)
          AND s.query->>'kind'='bars' AND s.query->>'frame'='day' AND s.query->>'adjust'='none'
          AND s.query->>'instrument'='equity' AND s.query->>'session'='REGULAR'
          AND c.point_count>0 AND c.window_through>=%s AND c.created_at>=%s
          AND c.assurance NOT LIKE '%%partial_records'
        ORDER BY c.created_at DESC LIMIT 1""",
            (
                owner,
                revision,
                query.market,
                query.code,
                count,
                target,
                datetime.fromisoformat(query.start).date(),
                target,
                days[target],
            ),
        )
    ).fetchone()
    return match["id"] if match else None
