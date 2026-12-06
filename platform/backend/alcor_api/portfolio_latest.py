"""Short, renewable Worker leases for real positions. No Web session or App token."""
import asyncio
import logging
from dataclasses import asdict
from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .fx_reference import external_delivery_blocked
from .market_contract import Query, ZONES, digest
from .portfolio_daily_history import HELD_SECURITIES


def session(market, now, day):
    if not day or not day["source_ids"] or day["status"] not in ("trading", "half_day"):
        return None
    clock = now.astimezone(ZoneInfo(ZONES[market])).strftime("%H:%M")
    close = day["continuous_close"] if day["status"] == "half_day" else ("15:00" if market == "CN" else "16:00")
    if not close:
        return None
    if market == "US":
        if clock >= "20:00" or clock < "04:00":
            return "OVERNIGHT"
        if clock < "09:30":
            return "PRE"
        return "REGULAR" if clock < close else "AFTER"
    lunch = "12:00" if market == "HK" else "11:30"
    if "09:30" <= clock < close and (clock < lunch or clock >= "13:00"):
        return "REGULAR"
    return None


async def current_session(conn, market, now):
    if market not in ("US", "HK", "CN"):
        return None
    local = now.astimezone(ZoneInfo(ZONES[market]))
    date = local.date() + timedelta(days=int(market == "US" and local.hour >= 20))
    day = await (await conn.execute("""
        SELECT status,continuous_close,source_ids FROM market_calendar_active a
        JOIN market_calendar_days d ON d.revision=a.revision WHERE a.singleton AND d.market=%s AND d.day=%s
    """, (market, date))).fetchone()
    return session(market, now, day)


async def demand_alive(conn, stream, authority):
    q = stream["query"]
    if not authority or q.get("kind") != "latest" or q.get("instrument") != "equity":
        return False
    now = authority.clock() if authority.clock else (await (await conn.execute("SELECT clock_timestamp() AS at")).fetchone())["at"]
    if await current_session(conn, q["market"], now) != q["session"]:
        return False
    return bool(await (await conn.execute(f"""
        WITH held AS ({HELD_SECURITIES})
        SELECT 1 FROM held WHERE owner_id=%s AND market=%s AND code=%s LIMIT 1
    """, (stream["owner_id"], q["market"], q["code"]))).fetchone())


async def project(authority):
    async with authority.db.connection() as conn:
        if await external_delivery_blocked(conn):
            return
        owners = await (await conn.execute(f"""
            WITH held AS ({HELD_SECURITIES})
            SELECT DISTINCT h.owner_id FROM held h JOIN users u ON u.id=h.owner_id
            WHERE u.active AND h.market IN ('US','HK','CN') ORDER BY h.owner_id
        """)).fetchall()
    for row in owners:
        try:
            async with authority.db.connection() as conn, conn.transaction():
                await renew(conn, authority, row["owner_id"])
        except Exception:  # One damaged account must not stop another owner's collection.
            logging.getLogger("alcor.worker").exception("portfolio_latest_renew_failed", exc_info=False)


async def renew(conn, authority, owner):
    lock = await (await conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) AS ok",
                                     ("market-owner:" + owner,))).fetchone()
    if not lock["ok"] or await external_delivery_blocked(conn):
        return
    now = authority.clock() if authority.clock else (await (await conn.execute("SELECT clock_timestamp() AS at")).fetchone())["at"]
    sessions = {m: await current_session(conn, m, now) for m in ("US", "HK", "CN")}
    if not any(sessions.values()):
        return
    sources = await (await conn.execute("""
        SELECT revision FROM market_source_configs WHERE owner_id=%s ORDER BY created_at DESC,revision
    """, (owner,))).fetchall()
    policies = []
    for source in sources:
        try:
            _, policy = await authority.config(conn, owner, source["revision"])
        except HTTPException:
            continue
        if policy.source == "futu":
            policies.append((source["revision"], policy))
    if not policies:
        return
    holdings = await (await conn.execute(f"""
        WITH held AS ({HELD_SECURITIES})
        SELECT DISTINCT market,code FROM held WHERE owner_id=%s ORDER BY market,code
    """, (owner,))).fetchall()
    for holding in holdings:
        market = holding["market"]
        if not sessions.get(market):
            continue
        try:
            query = Query("latest", market, holding["code"], session=sessions[market]).validate()
        except ValueError:
            continue
        for revision, policy in policies:
            try:
                authority.validate_query(policy, query)
            except HTTPException:
                continue
            await lease(conn, owner, revision, query)
            break


async def lease(conn, owner, revision, query):
    data = asdict(query)
    await conn.execute("""
        INSERT INTO market_streams(owner_id,id,source_revision,query_fingerprint,query)
        VALUES(%s,%s,%s,%s,%s) ON CONFLICT(owner_id,source_revision,query_fingerprint) DO NOTHING
    """, (owner, uuid4(), revision, digest(data), Jsonb(data)))
    stream = await (await conn.execute("""
        SELECT id FROM market_streams WHERE owner_id=%s AND source_revision=%s AND query_fingerprint=%s FOR UPDATE
    """, (owner, revision, digest(data)))).fetchone()
    changed = await (await conn.execute("""
        INSERT INTO market_demands(owner_id,stream_id,principal,session_version,expires_at,hot_until,origin)
        SELECT id,%s,'portfolio.latest',session_version,clock_timestamp()+interval '90 seconds',
            clock_timestamp()+interval '90 seconds','portfolio.latest' FROM users WHERE id=%s AND active
        ON CONFLICT(owner_id,stream_id,principal) DO UPDATE SET revision=market_demands.revision+1,
            session_version=excluded.session_version,expires_at=excluded.expires_at,hot_until=excluded.hot_until,
            revoked_at=NULL WHERE market_demands.expires_at<clock_timestamp()+interval '65 seconds'
            OR market_demands.session_version<>excluded.session_version OR market_demands.revoked_at IS NOT NULL
        RETURNING stream_id
    """, (stream["id"], owner))).fetchone()
    if changed:
        await conn.execute("""
            UPDATE market_streams SET demand_generation=demand_generation+1,
                next_due=least(next_due,clock_timestamp()) WHERE owner_id=%s AND id=%s
        """, (owner, stream["id"]))


async def loop(authority, stop, current):
    while not stop.is_set():
        try:
            if current():
                await project(authority)
        except Exception:
            logging.getLogger("alcor.worker").warning("portfolio_latest_unavailable")
        try:
            await asyncio.wait_for(stop.wait(), timeout=10)
        except TimeoutError:
            pass
