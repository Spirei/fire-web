"""Read-only projection of the one configured archive. Never delegate a login or an account."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from .kline_archive import clock, daily, sources
from .legacy_history_bars import bar_rows
from .market_contract import ZONES, series_fingerprint
from .market_history_evidence import bounded_history_read, load_history_evidence, verify_history_evidence
from .security import lock_read_identity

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
SYMBOL_NAME = "coalesce(CASE WHEN upper(btrim(i.name))<>i.code THEN nullif(btrim(i.name), '') END, material.name, '')"
FIELDS = f"i.market,i.code,{SYMBOL_NAME} AS name,i.listing_day,i.first_day,i.last_day,i.day_count,i.gaps"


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
            f"""SELECT {FIELDS} FROM kline_items i {MATERIAL_NAME_JOIN}
      WHERE owner_id=%s AND source_revision=%s AND market=ANY(%s) AND day_count>0
      AND NOT identity_conflict AND (%s='' OR position(%s in upper(code||' '||{SYMBOL_NAME}))>0)
      ORDER BY market,code LIMIT 40""",
            (plan["owner_id"], choice[0], list(choice[1].markets), term, term),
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
                f"""SELECT {FIELDS} FROM kline_items i {MATERIAL_NAME_JOIN} WHERE owner_id=%s
          AND source_revision=%s AND market=%s AND code=%s AND day_count>0 AND NOT identity_conflict""",
                key,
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
