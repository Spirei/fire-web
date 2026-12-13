"""Read-only projection of the one configured archive. Never delegate a login or an account."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from psycopg.errors import QueryCanceled
from psycopg.types.json import Jsonb

from .asset_web_keys import RELATED_PRODUCTS
from .confirmed_stock_listings import CONFIRMED_LISTINGS
from .kline_archive import clock, daily, sources
from .legacy_history_bars import bar_rows
from .market_contract import ZONES, series_fingerprint
from .market_history_evidence import bounded_history_read, load_history_evidence, verify_history_evidence
from .security import lock_read_identity


def reference_stock_names():
    names = {}
    for (market, code), listing in CONFIRMED_LISTINGS.items():
        names.setdefault(market, {})[code] = listing["name"]
    us_names = names.setdefault("US", {})
    for products in RELATED_PRODUCTS.values():
        for product in products:
            us_names.setdefault(product["code"], product["name"])
    return Jsonb(names)


REFERENCE_STOCK_NAMES = reference_stock_names()
NAME_CTE = "WITH reference_stock_names AS (SELECT %s::jsonb AS names)"
MATERIAL_NAME_JOIN = """
LEFT JOIN LATERAL (
    SELECT btrim(e.name) AS name FROM asset_catalog_entries e
    WHERE e.type='stock' AND upper(e.market)=i.market
      AND upper(e.code) IN (i.code, CASE WHEN i.market='HK' THEN ltrim(i.code, '0') ELSE i.code END)
      AND NOT i.identity_conflict AND upper(btrim(i.name)) IN ('', i.code)
      AND btrim(e.name)<>'' AND upper(btrim(e.name)) NOT IN (upper(e.code), i.code)
      AND NOT EXISTS (
          SELECT 1 FROM asset_catalog_tombstones t WHERE t.asset_id=e.id AND t.restored_at IS NULL
      )
    ORDER BY (upper(e.code)=i.code) DESC, e.created_at, e.id LIMIT 1
) material ON true
"""
SYMBOL_NAME = """coalesce(
    CASE WHEN upper(btrim(i.name))<>i.code THEN nullif(btrim(i.name), '') END,
    material.name,
    CASE WHEN NOT i.identity_conflict THEN (SELECT names FROM reference_stock_names)->i.market->>i.code END,
    '')"""
FIELDS = f"i.market,i.code,{SYMBOL_NAME} AS name,i.listing_day,i.first_day,i.last_day,i.day_count,i.gaps"


async def catalogue_page(conn, owner, revision, markets, term, page, collector):
    size = 20
    where = "i.owner_id=%s AND i.source_revision=%s AND i.market=ANY(%s)"
    params = [owner, revision, markets]
    if not collector:
        where += " AND i.day_count>0 AND NOT i.identity_conflict"
    if term:
        where += f" AND position(%s in upper(i.code||' '||{SYMBOL_NAME}))>0"
        params.append(term)
    # The normal browsing path resolves names only for the selected page.
    names = MATERIAL_NAME_JOIN if term else ""
    order = "(i.code=%s) DESC, i.market,i.code" if term else "i.market,i.code"
    count_cte = NAME_CTE if term else ""
    count_params = [REFERENCE_STOCK_NAMES, *params] if term else params
    amount = await (
        await conn.execute(f"{count_cte} SELECT count(*) n FROM kline_items i {names} WHERE {where}", count_params)
    ).fetchone()
    pages = max(1, (amount["n"] + size - 1) // size)
    page = min(page, pages)
    rows = await (
        await conn.execute(
            f"""{NAME_CTE} SELECT i.market,i.code,{SYMBOL_NAME} AS name,i.day_count,i.last_day,
                i.identity_conflict FROM (
                SELECT i.* FROM kline_items i {names} WHERE {where}
                ORDER BY {order} LIMIT %s OFFSET %s
            ) i {MATERIAL_NAME_JOIN} ORDER BY {order}""",
            (REFERENCE_STOCK_NAMES, *params, *((term,) if term else ()), size, (page - 1) * size, *((term,) if term else ())),
        )
    ).fetchall()
    return {"items": rows, "total": amount["n"], "page": page, "pages": pages}


async def restore_period_counts(conn, owner, revision, rows):
    # Legacy rows describe the latest saved coverage. Only derive counts if
    # the daily dates in its recorded window still match that saved count.
    pending = []
    for row in rows:
        first, last = row.pop("first_day"), row.pop("last_day")
        if row["weeks"] is None and first and last:
            query = daily(row["market"], row["code"], first, last)
            zone = ZoneInfo(ZONES[row["market"]])
            start = datetime.combine(first, time.min, zone)
            end = datetime.combine(last + timedelta(days=1), time.min, zone)
            pending.append((row, series_fingerprint(query), zone.key, start, end))
    if not pending:
        return

    series = [entry[1] for entry in pending]
    zones = [entry[2] for entry in pending]
    starts = [entry[3] for entry in pending]
    ends = [entry[4] for entry in pending]
    # Bound optional statistics independently of the archive page. Roll back
    # this read-only savepoint to restore the original statement timeout.
    try:
        async with conn.transaction(force_rollback=True):
            await conn.execute("SET LOCAL statement_timeout = '1200ms'")
            observed = await (await conn.execute("""
                SELECT s.slot,counts.*
                FROM unnest(%s::text[],%s::text[],%s::timestamptz[],%s::timestamptz[])
                    WITH ORDINALITY AS s(fingerprint,zone,start_at,end_at,slot)
                CROSS JOIN LATERAL (
                    SELECT count(*) days,count(DISTINCT date_trunc('week',day::timestamp)) weeks,
                        count(DISTINCT date_trunc('month',day::timestamp)) months,
                        count(DISTINCT date_trunc('year',day::timestamp)) years
                    FROM (
                        SELECT DISTINCT (source_time AT TIME ZONE s.zone)::date AS day
                        FROM market_facts
                        WHERE owner_id=%s AND source_revision=%s AND series_fingerprint=s.fingerprint
                          AND source_time>=s.start_at AND source_time<s.end_at
                    ) dates
                ) counts
            """, (series, zones, starts, ends, owner, revision))).fetchall()
    except QueryCanceled:
        return
    for counts in observed:
        row = pending[counts["slot"] - 1][0]
        if row["days"] == counts["days"]:
            row.update({period: counts[period] for period in ("weeks", "months", "years")})


async def archived_page(conn, owner, revision, markets, day, page):
    size = 10
    active = """i.owner_id=%s AND i.source_revision=%s AND i.market=ANY(%s)
        AND i.day_count>0 AND NOT i.identity_conflict"""
    params = [owner, revision, markets]
    if day:
        join = """LEFT JOIN kline_archive_days d ON d.owner_id=i.owner_id AND
            d.source_revision=i.source_revision AND d.market=i.market AND d.code=i.code AND d.archive_day=%s"""
        active += """ AND (d.collected_at IS NOT NULL OR
            i.last_collected >= (%s::date::timestamp AT TIME ZONE 'Asia/Shanghai') AND
            i.last_collected < ((%s::date + 1)::timestamp AT TIME ZONE 'Asia/Shanghai'))"""
        params = [day, *params, day, day]
    else:
        join = """LEFT JOIN kline_archive_days d ON d.owner_id=i.owner_id AND
            d.source_revision=i.source_revision AND d.market=i.market AND d.code=i.code
            AND d.archive_day=(i.last_collected AT TIME ZONE 'Asia/Shanghai')::date"""
        active += " AND i.last_collected IS NOT NULL"
    amount = await (
        await conn.execute(f"SELECT count(*) n FROM kline_items i {join if day else ''} WHERE {active}", params)
    ).fetchone()
    pages = max(1, (amount["n"] + size - 1) // size)
    page = min(page, pages)
    rows = await (
        await conn.execute(
            f"""{NAME_CTE} SELECT i.market,i.code,{SYMBOL_NAME} AS name,i.collected_at,i.days,
                i.weeks,i.months,i.years,i.first_day,i.last_day FROM (
                SELECT i.*,coalesce(d.collected_at,i.last_collected) collected_at,
                  coalesce(d.day_count,i.day_count) days,d.week_count weeks,d.month_count months,d.year_count years
                FROM kline_items i {join} WHERE {active}
                ORDER BY collected_at DESC,i.market,i.code LIMIT %s OFFSET %s
            ) i {MATERIAL_NAME_JOIN} ORDER BY i.collected_at DESC,i.market,i.code""",
            (REFERENCE_STOCK_NAMES, *params, size, (page - 1) * size),
        )
    ).fetchall()
    await restore_period_counts(conn, owner, revision, rows)
    return {"items": rows, "total": amount["n"], "page": page, "pages": pages}


async def archive_calendar(conn, owner, revision, markets, start, end):
    """Read bounded month markers, without touching price facts."""
    return await (
        await conn.execute(
            """SELECT DISTINCT archive_day FROM (
                SELECT d.archive_day FROM kline_archive_days d JOIN kline_items i
                USING(owner_id,source_revision,market,code)
                WHERE d.owner_id=%s AND d.source_revision=%s AND d.market=ANY(%s)
                  AND d.archive_day>=%s AND d.archive_day<%s AND i.day_count>0 AND NOT i.identity_conflict
                UNION ALL
                SELECT (last_collected AT TIME ZONE 'Asia/Shanghai')::date FROM kline_items
                WHERE owner_id=%s AND source_revision=%s AND market=ANY(%s) AND day_count>0
                  AND NOT identity_conflict AND last_collected>=(%s::timestamp AT TIME ZONE 'Asia/Shanghai')
                  AND last_collected<(%s::timestamp AT TIME ZONE 'Asia/Shanghai')
            ) dates ORDER BY archive_day""",
            (owner, revision, markets, start, end, owner, revision, markets, start, end),
        )
    ).fetchall()


async def plan_for_site(conn):
    return await (await conn.execute("SELECT * FROM kline_plans")).fetchone()


async def shared_source(authority, conn, plan):
    if not plan:
        return None
    owner = plan["owner_id"]
    operator = await (
        await conn.execute("SELECT id FROM users WHERE id=%s AND active AND role='admin' FOR SHARE", (owner,))
    ).fetchone()
    if not operator:
        return None
    return next((p for p in await sources(authority, conn, owner) if p[0] == plan["source_revision"]), None)


async def totals(conn, owner, choice):
    if not choice:
        return []
    return await (
        await conn.execute(
            """SELECT market,count(*) stored, sum(day_count)::bigint bars,
            sum(data_bytes)::bigint bytes,max(last_collected) last_update
        FROM kline_items WHERE owner_id=%s AND source_revision=%s
        AND market=ANY(%s) AND day_count>0 AND NOT identity_conflict GROUP BY market ORDER BY market""",
            (owner, choice[0], list(choice[1].markets)),
        )
    ).fetchall()


async def symbols(conn, plan, choice, term):
    if not choice:
        return []
    # A reader sees only securities containing bars, never the operator's selection,
    # priority, pending codes, broker, job/queue timestamps or source diagnostics.
    return await (
        await conn.execute(
            f"""{NAME_CTE} SELECT {FIELDS} FROM kline_items i {MATERIAL_NAME_JOIN}
      WHERE owner_id=%s AND source_revision=%s AND market=ANY(%s) AND day_count>0
      AND NOT identity_conflict AND (%s='' OR position(%s in upper(code||' '||{SYMBOL_NAME}))>0)
      ORDER BY market,code LIMIT 40""",
            (REFERENCE_STOCK_NAMES, plan["owner_id"], choice[0], list(choice[1].markets), term, term),
        )
    ).fetchall()


@bounded_history_read
async def read_series(authority, viewer, market, symbol, source):
    """Same daily facts and original-page checks. Only allow the site plan's current series."""
    zone = ZoneInfo(ZONES[market])
    today = clock(authority).astimezone(zone).date()
    query = daily(market, symbol, today, today)
    fp = series_fingerprint(query)

    async def permitted(conn):
        await lock_read_identity(conn, viewer)
        plan = await plan_for_site(conn)
        choice = await shared_source(authority, conn, plan)
        if not choice or str(choice[0]) != source or market not in choice[1].markets:
            raise HTTPException(403, "行情来源已变化")
        authority.validate_query(choice[1], query)
        key = plan["owner_id"], choice[0], market, symbol
        item = await (
            await conn.execute(
                f"""{NAME_CTE} SELECT {FIELDS} FROM kline_items i {MATERIAL_NAME_JOIN} WHERE owner_id=%s
          AND source_revision=%s AND market=%s AND code=%s AND day_count>0 AND NOT identity_conflict""",
                (REFERENCE_STOCK_NAMES, *key),
            )
        ).fetchone()
        if not item:
            raise HTTPException(404, "暂无该证券的日线")
        return key, choice[1], item

    async with authority.db.connection() as conn, conn.transaction():
        key, policy, item = await permitted(conn)
    owner, rev = key[:2]
    cursor = datetime.combine(item["first_day"], time.min, zone)
    stop = datetime.combine(item["last_day"] + timedelta(days=1), time.min, zone)
    result = []
    while cursor < stop:
        # Each bounded chunk owns its own query snapshot and releases it before CPU work.
        end = min(stop, cursor + timedelta(days=180))
        async with authority.db.connection() as conn, conn.transaction():
            rows = await (
                await conn.execute(
                    """SELECT DISTINCT ON (source_time) * FROM market_facts
                WHERE owner_id=%s AND source_revision=%s AND series_fingerprint=%s
                AND source_time>=%s AND source_time<%s ORDER BY source_time,sequence DESC""",
                    (owner, rev, fp, cursor, end),
                )
            ).fetchall()
            if rows:
                evidence = await load_history_evidence(conn, owner, rev, rows)
        if rows:
            await verify_history_evidence(owner, rev, evidence, policy)
            result.extend(bar_rows(rows, policy, query, now=clock(authority)))
        cursor = end
    async with authority.db.connection() as conn, conn.transaction():
        current, live, latest = await permitted(conn)
        if current != key or live.fingerprint != policy.fingerprint or latest != item:
            raise HTTPException(409, "行情已变化，请刷新")
    return item, result
