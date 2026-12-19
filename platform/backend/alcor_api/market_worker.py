"""Bounded collection over existing PG tasks; latest observations precede historical backfill."""

import json
from contextlib import asynccontextmanager, nullcontext
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4, uuid5
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .fx_provider_parser import unique
from .dividend_source_transport import ResponseFailure
from .fx_reference import external_delivery_blocked
from .market_authority import active_demands, query_from
from .market_contract import CURRENCIES, ZONES, digest, futu_rows, number, series_fingerprint, source_time
from .worker import finish, owned_row


class Bound:
    def __init__(self, conn, settings):
        self.conn, self.settings = conn, settings

    @asynccontextmanager
    async def connection(self):
        yield self.conn


async def schedule(authority, limit=100):
    db = authority.db
    scheduled = 0
    async with db.connection() as conn:
        candidates = await (
            await conn.execute(
                """SELECT s.owner_id,s.id,CASE WHEN s.query->>'kind'='latest' THEN 0 ELSE 1 END AS priority FROM market_streams s LEFT JOIN tasks t ON t.id=s.current_task_id
            WHERE EXISTS (SELECT 1 FROM market_demands d WHERE d.owner_id=s.owner_id AND d.stream_id=s.id
              AND d.revoked_at IS NULL AND (d.expires_at IS NULL OR d.expires_at>clock_timestamp()))
            AND (t.id IS NULL OR (t.status IN ('cancelled','failed') OR t.status='succeeded' AND s.query->>'kind'<>'latest') AND COALESCE((t.payload->>'demandGeneration')::bigint,0)<s.demand_generation)
            ORDER BY priority,s.owner_id,s.id LIMIT %s""",
                (limit,),
            )
        ).fetchall()
    for item in candidates:
        async with db.connection() as conn, conn.transaction():
            await conn.execute("SELECT id FROM users WHERE id=%s FOR SHARE", (item["owner_id"],))
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("market-owner:" + item["owner_id"],)
            )
            stream = await (
                await conn.execute(
                    "SELECT * FROM market_streams WHERE owner_id=%s AND id=%s FOR UPDATE",
                    (item["owner_id"], item["id"]),
                )
            ).fetchone()
            if not stream or not await active_demands(conn, stream, authority):
                continue
            try:
                _, policy = await authority.config(conn, stream["owner_id"], stream["source_revision"])
                query = query_from(stream["query"])
                authority.validate_query(policy, query)
            except HTTPException:
                continue
            previous = (
                await (
                    await conn.execute("SELECT * FROM tasks WHERE id=%s", (stream["current_task_id"],))
                ).fetchone()
                if stream["current_task_id"]
                else None
            )
            if (
                previous
                and previous["status"] not in {"cancelled", "failed"}
                and not (previous["status"] == "succeeded" and stream["query"]["kind"] != "latest")
            ):
                continue
            # Every restart needs a new explicit registration generation, including successful history refreshes.
            # Unknown original requests and ordinary reads never create a new generation.
            if previous and stream["demand_generation"] <= previous["payload"]["demandGeneration"]:
                continue
            generation = stream["generation"] + 1
            task_id = uuid4()
            request_id = uuid5(stream["id"], "collection-generation:" + str(generation))
            demands = await active_demands(conn, stream, authority)
            demand_revision = max(row["revision"] for row in demands)
            kind = "market.latest" if stream["query"]["kind"] == "latest" else "market.history"
            # Minute series keep their full canonical window as the series
            # identity. Once a checkpoint exists, a source that honours date
            # ranges fetches only the missing tail (plus one overlap day).
            # The narrow window is stored on the task so every page of that
            # task decodes against the same bound.
            fetch_start = None
            if (
                kind == "market.history"
                and previous
                and previous["status"] == "succeeded"
                and query.frame == "minute"
                and query.kind in ("bars", "price_series")
                and (policy.source in ("futu", "yahoo") or policy.fixture)
            ):
                checkpoint = await (
                    await conn.execute(
                        "SELECT max(source_time) AS at FROM market_facts WHERE owner_id=%s AND source_revision=%s AND series_fingerprint=%s",
                        (stream["owner_id"], stream["source_revision"], series_fingerprint(query)),
                    )
                ).fetchone()
                if checkpoint and checkpoint["at"] is not None:
                    local = checkpoint["at"].astimezone(ZoneInfo(ZONES[query.market])).date() - timedelta(days=1)
                    if query.start is not None and local.isoformat() > query.start:
                        fetch_start = local.isoformat()
            payload = {
                "streamId": str(stream["id"]),
                "generation": generation,
                "demandRevision": demand_revision,
                "demandGeneration": stream["demand_generation"],
                **({"fetchStart": fetch_start} if fetch_start else {}),
            }
            await conn.execute(
                "INSERT INTO tasks(id,owner_id,request_id,fingerprint,kind,status,payload) VALUES(%s,%s,%s,%s,%s,'queued',%s)",
                (task_id, stream["owner_id"], request_id, digest(payload), kind, Jsonb(payload)),
            )
            await conn.execute(
                "INSERT INTO market_data_jobs(task_id,owner_id,stream_id,generation) VALUES(%s,%s,%s,%s)",
                (task_id, stream["owner_id"], stream["id"], generation),
            )
            await conn.execute(
                "UPDATE market_streams SET generation=%s,current_task_id=%s,next_due=clock_timestamp() WHERE owner_id=%s AND id=%s",
                (generation, task_id, stream["owner_id"], stream["id"]),
            )
            await conn.execute("INSERT INTO task_events(task_id,phase) VALUES(%s,'queued')", (task_id,))
            scheduled += 1
    return scheduled


async def claim(db, worker, *, kind=None):
    tasks = await claim_batch(db, worker, kind=kind, maximum=1)
    return tasks[0] if tasks else None


def is_market_active(market, now):
    """Conservative exchange clock check with 5-minute open/close buffer.

    Returns False only when the exchange is definitively outside trading hours
    (overnight for Asian exchanges or weekends), so off-hours streams downshift
    to 60s instead of polling dead prices every 2-5 seconds.
    """
    code = (market or "").upper()
    if code not in ZONES:
        return True
    local = now.astimezone(ZoneInfo(ZONES[code]))
    weekday = local.weekday()  # 0=Mon .. 6=Sun
    minute = local.hour * 60 + local.minute
    if code == "US":
        if weekday == 5:
            return False
        if weekday == 6:
            return minute >= 1195  # Sun 19:55 NY (overnight opens 20:00)
        if weekday == 4:
            return minute <= 1205  # Fri 20:05 NY (after-hours ends 20:00)
        return True
    if weekday >= 5:
        return False
    windows = {
        "HK": (535, 975),   # 08:55 - 16:15 HKT
        "CN": (550, 910),   # 09:10 - 15:10 Shanghai
        "JP": (535, 935),   # 08:55 - 15:35 Tokyo
        "KR": (535, 935),   # 08:55 - 15:35 Seoul
        "SG": (535, 1030),  # 08:55 - 17:10 Singapore
    }
    bounds = windows.get(code)
    return True if bounds is None else bounds[0] <= minute <= bounds[1]


def latest_cadence_seconds(policy, query, *, hot=True, now=None):
    """Per-source latest-quote cadence bounded well below upstream limits.

    Returns (cadence_seconds, lead_seconds) for shared clock-boundary alignment.
    Futu OpenD allows 60 get_market_snapshot calls / 30s (up to 400 symbols/call).
    With up to 100 symbols coalesced per batch, 2s regular / 3s extended hot
    cadence stays well inside quota while keeping non-Futu sources at 5s to
    avoid Tencent CDN duplication and Yahoo/Eastmoney 429 throttling.
    Closed exchanges downshift to 60s automatically.
    """
    if query.kind != "latest":
        return 0, 0
    if now is not None and not is_market_active(query.market, now):
        return 60, 30
    if hot and policy.source == "futu":
        return (2, 1) if query.session == "REGULAR" else (3, 2)
    return 5, 3


async def claim_batch(db, worker, *, kind=None, maximum=20):
    """Commit one bounded lease set before any provider IO; retain each task's proof."""
    if type(maximum) is not int or not 1 <= maximum <= 100:
        raise ValueError('market_worker_batch_invalid')
    async with db.connection() as conn, conn.transaction():
        return await (
            await conn.execute(
                """WITH candidate AS (SELECT t.id FROM tasks t JOIN market_data_jobs j ON j.task_id=t.id
            JOIN market_streams s ON s.owner_id=j.owner_id AND s.id=j.stream_id WHERE t.kind IN ('market.latest','market.history')
            AND (%s::text IS NULL OR t.kind=%s) AND t.attempts<3 AND s.next_due<=clock_timestamp() AND (t.status='queued' OR t.status='running' AND t.lease_until<clock_timestamp())
            ORDER BY CASE WHEN t.kind='market.latest' THEN CASE WHEN EXISTS (
              SELECT 1 FROM market_demands d WHERE d.owner_id=s.owner_id AND d.stream_id=s.id
              AND d.revoked_at IS NULL AND (d.expires_at IS NULL OR d.expires_at>clock_timestamp())
              AND (d.origin='price.alert' OR d.hot_until>clock_timestamp())) THEN 0 ELSE 1 END ELSE 2 END,
              s.next_due,t.id FOR UPDATE OF t SKIP LOCKED LIMIT %s)
            UPDATE tasks t SET status='running',lease_owner=%s,lease_version=lease_version+1,
            lease_until=clock_timestamp()+make_interval(secs=>CASE WHEN t.kind='market.history' THEN 90 ELSE 30 END),attempts=attempts+1,
            started_at=COALESCE(started_at,clock_timestamp()) FROM candidate c WHERE t.id=c.id RETURNING t.*""",
                (kind, kind, maximum, worker),
            )
        ).fetchall()


async def renew_latest_leases(db, worker, tasks):
    """Extend only still-live claims from this batch, without waiting on a writer."""
    async with db.connection() as conn, conn.transaction():
        await conn.execute(
            """WITH live AS (
                SELECT t.id FROM unnest(%s::uuid[], %s::bigint[]) AS claim(id, version)
                JOIN tasks t ON t.id=claim.id AND t.lease_version=claim.version
                WHERE t.kind='market.latest' AND t.status='running'
                  AND t.lease_owner=%s AND t.lease_until>clock_timestamp()
                ORDER BY t.id FOR UPDATE OF t SKIP LOCKED
            ) UPDATE tasks t SET lease_until=clock_timestamp()+interval '30 seconds'
              FROM live WHERE live.id=t.id AND t.lease_until>clock_timestamp()""",
            ([task["id"] for task in tasks], [task["lease_version"] for task in tasks], worker),
        )


async def current(authority, conn, task):
    await conn.execute("SELECT id FROM users WHERE id=%s FOR SHARE", (task["owner_id"],))
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("market-owner:" + task["owner_id"],)
    )
    owned = await owned_row(conn, task)
    if not owned:
        return None, None, "lost", ()
    stream = await (
        await conn.execute(
            "SELECT s.* FROM market_streams s JOIN market_data_jobs j ON j.owner_id=s.owner_id AND j.stream_id=s.id WHERE j.task_id=%s FOR UPDATE OF s",
            (task["id"],),
        )
    ).fetchone()
    if (
        not stream
        or stream["current_task_id"] != task["id"]
        or stream["generation"] != task["payload"]["generation"]
        or owned["status"] == "cancel_requested"
    ):
        return stream, None, "cancelled", ()
    demands = await active_demands(conn, stream, authority)
    if not demands:
        return stream, None, "authorization_revoked", ()
    try:
        _, policy = await authority.config(conn, stream["owner_id"], stream["source_revision"])
        authority.validate_query(policy, query_from(stream["query"]))
    except HTTPException:
        return stream, None, "source_authorization_unavailable", ()
    if await external_delivery_blocked(conn):
        return stream, None, "restore_quarantined", ()
    return stream, policy, None, demands


def decode(policy, query, raw, *, cursor_in=None, observed_at=None):
    if policy.source=='tencent':
        from .market_tencent_minute import VERSION as MINUTE_VERSION,parse as minute_parse
        if policy.source_version==MINUTE_VERSION:
            if cursor_in is not None:raise ValueError('tencent_minute_cursor_invalid')
            facts,issues,cursor=minute_parse(raw,query)
            return [{**fact,'fixture':False}for fact in facts],issues,cursor
        from .market_tencent_latest import VERSION,parse
        if policy.source_version!=VERSION or cursor_in is not None:raise ValueError('tencent_protocol_not_installed')
        facts,issues,cursor=parse(raw,query,policy)
        return [{**fact,'fixture':False}for fact in facts],issues,cursor
    if policy.source=='coingecko':
        from .market_crypto_latest import VERSION,parse
        if policy.source_version!=VERSION or cursor_in is not None:
            raise ValueError('crypto_source_protocol_not_installed')
        facts,issues,cursor=parse(raw,query)
        return [{**fact,'fixture':policy.fixture} for fact in facts],issues,cursor
    if policy.source == 'yahoo':
        from .market_yahoo_history import VERSION, parse
        if policy.source_version != VERSION:
            raise ValueError('yahoo_history_version_not_installed')
        facts, issues, cursor = parse(raw, query, cursor_in=cursor_in, policy=policy)
        return [{**fact, 'fixture': policy.fixture} for fact in facts], issues, cursor
    if policy.source == 'hithink' and not policy.fixture:
        from .market_hithink import VERSION, parse
        if policy.source_version != VERSION:
            raise ValueError('hithink_version_not_installed')
        facts, issues, cursor = parse(raw, query, cursor_in=cursor_in)
        return [{**fact, 'fixture': False} for fact in facts], issues, cursor
    if policy.source == 'eastmoney' and not policy.fixture:
        from . import market_eastmoney_minute as minutes
        if policy.source_version == minutes.VERSION:
            if cursor_in is not None:
                raise ValueError('eastmoney_minute_cursor_invalid')
            facts,issues,cursor = minutes.parse(raw,query)
            return [{**fact,'fixture':False} for fact in facts],issues,cursor
        from .market_eastmoney_latest import VERSION, parse
        if policy.source_version != VERSION:
            raise ValueError('eastmoney_quote_version_not_installed')
        facts, issues, cursor = parse(raw, query)
        return [{**fact, 'fixture': False} for fact in facts], issues, cursor
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= (2 * 1024 * 1024 if query.kind == 'price_series' else 131072):
        raise ValueError("source_response_size_invalid")
    value = json.loads(
        raw,
        parse_float=__import__("decimal").Decimal,
        object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non_finite")),
    )
    if not isinstance(value, dict):
        raise TypeError("source_response_invalid")
    cursor = value.get("nextCursor")
    if cursor is not None and (not isinstance(cursor, str) or not 1 <= len(cursor) <= 87384):
        raise ValueError("source_cursor_invalid")
    if policy.source == "futu":
        facts, issues = futu_rows(value, query, observed_at=observed_at)
    elif policy.fixture:
        if (
            value.get("query") != asdict(query)
            or value.get("licenseRevision") != policy.license_revision
            or not isinstance(value.get("facts"), list)
            or len(value["facts"]) > 1000
        ):
            raise ValueError("controlled_source_scope_invalid")
        facts, issues = [], []
        for index, row in enumerate(value["facts"]):
            try:
                if not isinstance(row, dict) or row.get("currency") != CURRENCIES[query.market]:
                    raise ValueError("currency_unknown")
                at = source_time(row["at"], "UTC")
                if (
                    query.kind != "latest"
                    and not query.start
                    <= at.astimezone(ZoneInfo(ZONES[query.market])).date().isoformat()
                    <= query.through
                ):
                    raise ValueError("source_outside_requested_window")
                if query.kind == "latest":
                    number(row.get("price"), positive=True)
                elif query.kind == "bars":
                    numbers = {key: number(row.get(key), positive=True) for key in ("o", "h", "l", "c")}
                    if numbers["h"] < max(numbers.values()) or numbers["l"] > min(numbers.values()):
                        raise ValueError("invalid_ohlc")
                    if "v" in row:
                        number(row["v"])
                else:
                    number(row.get("price"), positive=True)
                facts.append(
                    {
                        **row,
                        "at": at.isoformat(),
                        "source": policy.source,
                        "sourceVersion": policy.source_version,
                        "fixture": True,
                    }
                )
            except (ValueError, TypeError, KeyError):
                issues.append({"position": index, "reason": "source_record_invalid_or_unknown"})
    else:
        raise ValueError("source_protocol_not_installed")
    return facts, issues, cursor


@asynccontextmanager
async def task_transaction(db, owner_gate):
    # Wait before borrowing a pool connection. Provider IO remains outside the
    # gate so the source adapter can still combine independent securities.
    gate=owner_gate if owner_gate is not None else nullcontext()
    async with gate,db.connection() as conn,conn.transaction():
        yield conn


async def execute(authority, task, transport, *, owner_gate=None):
    db = authority.db
    async with task_transaction(db,owner_gate) as conn:
        stream, policy, reason, demands = await current(authority, conn, task)
        if reason == "lost":
            return reason
        if reason:
            return await stop(conn, db, task, reason)
        # One round trip supplies both the stored cursor and the transaction clock.
        job = await (
            await conn.execute(
                "SELECT j.*, clock_timestamp() AS now FROM market_data_jobs j WHERE j.task_id=%s",
                (task["id"],),
            )
        ).fetchone()
        query = query_from(stream["query"])
        fetch_start = task["payload"].get("fetchStart")
        fetch_query = replace(query, start=fetch_start) if fetch_start else query
        if query.kind=='latest':
            now=job['now']
            # A seven-day registration is retention, not permission to poll an
            # invisible client continuously. Alert subscriptions remain active.
            if demands and not any(d['origin']=='price.alert' or d['hot_until']>now for d in demands):
                due=min((d['expires_at'] for d in demands if d['expires_at']),default=now+timedelta(minutes=5))
                await conn.execute('UPDATE market_streams SET next_due=%s WHERE owner_id=%s AND id=%s',(due,task['owner_id'],stream['id']))
                await conn.execute("UPDATE market_data_jobs SET state='sleeping' WHERE task_id=%s",(task['id'],))
                await conn.execute("UPDATE tasks SET status='queued',attempts=0,lease_until=NULL,result=%s WHERE id=%s",(Jsonb({'streamId':str(stream['id']),'state':'sleeping','page':job['page_count']}),task['id']))
                return 'sleeping'
        if getattr(transport, "fixture", False) and db.settings.environment != "test":
            raise ValueError("fixture_transport_outside_test")
    # An archived page beyond the published checkpoint is an uncertain prior
    # attempt. Never reissue its provider call after a crash or permission race.
    async with task_transaction(db,owner_gate) as conn:
        prior=await(await conn.execute('SELECT 1 FROM market_source_pages WHERE task_id=%s AND page_number>%s',(task['id'],job['page_count']))).fetchone()
        if prior:
            _,_,reason,_=await current(authority,conn,task)
            if reason=='lost':return reason
            return await stop(conn,db,task,reason or 'source_outcome_unknown')
    source_revision=stream['source_revision']
    origin_instance=str(db.settings.instance_id)
    reply_failure=None
    try:
        try:
            raw, representation = await transport.read(policy, fetch_query, job["cursor"])
        except ResponseFailure as observed:
            # fetch_page already bounds this body. An HTTP rejection or retained
            # prefix is evidence only, never valid source facts.
            if type(observed.status) is not int or not 100<=observed.status<=599 or type(observed.complete) is not bool:
                raise ValueError('source_reply_metadata_invalid') from None
            raw,representation=observed.raw,'http_response_body'
            reply_failure={'reason':'source_http_or_size_error','httpStatus':observed.status,'complete':observed.complete}
        if not isinstance(raw,bytes) or len(raw)>2*1024*1024 or not isinstance(representation,str):
            raise ValueError('source_raw_budget_invalid')
    except Exception:  # noqa: BLE001 - no usable complete body or typed bounded prefix was returned
        async with task_transaction(db,owner_gate) as conn:
            _,_,reason,_=await current(authority,conn,task)
            if reason=='lost':return reason
            return await stop(conn,db,task,reason or 'source_outcome_unknown')
    observed_at=authority.clock() if authority.clock else datetime.now(UTC)
    decode_failed=reply_failure is not None
    if reply_failure:
        facts,issues,cursor=[],[reply_failure],None
    else:
        try:
            facts, issues, cursor = decode(policy, fetch_query, raw, cursor_in=job['cursor'],observed_at=observed_at)
            cutoff = observed_at + timedelta(seconds=5)
            accepted=[]
            for fact in facts:
                if source_time(fact['at'],'UTC')>cutoff:
                    issues.append({'reason':'source_future_observation','at':fact['at']})
                else:accepted.append(fact)
            facts=accepted
        except Exception:  # noqa: BLE001 - preserve malformed original, no guessed facts
            facts,issues,cursor=[],[{'reason':'source_decode_failed'}],None
            decode_failed=True
    page_id=uuid4()
    async with task_transaction(db,owner_gate) as conn:
        # Saving an already received body is independent of current collection
        # permission. Immutable provenance always retains its original license.
        binding=await(await conn.execute('''SELECT t.id FROM tasks t JOIN market_data_jobs j ON j.task_id=t.id AND j.owner_id=t.owner_id JOIN market_streams s ON s.owner_id=j.owner_id AND s.id=j.stream_id JOIN market_source_configs c ON c.owner_id=s.owner_id AND c.revision=s.source_revision WHERE t.id=%s AND t.owner_id=%s AND j.stream_id=%s AND j.generation=%s AND s.source_revision=%s AND c.origin_instance=%s FOR UPDATE OF t''',(task['id'],task['owner_id'],stream['id'],job['generation'],source_revision,origin_instance))).fetchone()
        if not binding or str(db.settings.instance_id)!=origin_instance:return 'source_archive_binding_unavailable'
        previous=await(await conn.execute('SELECT COALESCE(max(page_number),0) AS n FROM market_source_pages WHERE task_id=%s',(task['id'],))).fetchone()
        page=previous['n']+1
        unclosed=(cursor is not None and (query.kind=='latest' or cursor==job['cursor']) or query.kind!='latest' and page>100)
        if unclosed:issues.append({'reason':'source_pagination_unclosed'})
        await conn.execute(
            """INSERT INTO market_source_pages(owner_id,id,task_id,source_revision,page_number,cursor_in,cursor_out,representation,raw_bytes,raw_sha256,issues,observed_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,COALESCE(%s,clock_timestamp()))""",
            (
                task["owner_id"],
                page_id,
                task["id"],
                source_revision,
                page,
                job["cursor"],
                cursor,
                representation,
                raw,
                digest(raw),
                Jsonb(issues),
                observed_at,
            ),
        )
    async with task_transaction(db,owner_gate) as conn:
        stream,policy,reason,demands=await current(authority,conn,task)
        if reason=='lost':return reason
        if reason:return await stop(conn,db,task,reason)
        finalized = []
        if query.kind == "latest" and query.market == "US" and policy.source == "futu":
            from .portfolio_latest import FINAL_PRINCIPAL, FINAL_SETTLE_DELAY, final_window

            final_demands = [row for row in demands if row["origin"] == "portfolio.latest"
                             and row["principal"].startswith(FINAL_PRINCIPAL)]
            if final_demands:
                eligible = []
                for demand in final_demands:
                    window = await final_window(conn, stream["query"], demand, observed_at)
                    matching = [fact for fact in facts if window is not None
                                and window.contains(source_time(fact["at"], "UTC"))
                                and (query.session == "REGULAR"
                                     or fact.get("sourceTimestampAuthority") == "provider_individual_trade_clock")]
                    if matching:
                        eligible.extend(matching)
                        # Retain the initial mark immediately. Keep checking
                        # through the provider's short closing settlement window.
                        if observed_at >= window.end + FINAL_SETTLE_DELAY:
                            finalized.append(demand["principal"])
                # A closed-window worker cannot use a minute proxy or a fact
                # from another day to settle a session. Other grants keep their
                # original live read semantics.
                hot_live = any(
                    demand not in final_demands
                    and (demand["origin"] == "price.alert" or demand["hot_until"] > job["now"])
                    for demand in demands
                )
                if not hot_live:
                    facts = eligible[:1]
        if decode_failed or query.kind=='latest' and not facts:return await stop(conn,db,task,'source_outcome_unknown')
        changed = False
        if facts:
            # One page remains one permission-checked transaction. Psycopg's
            # bounded pipeline removes one network wait per fact without
            # changing deduplication, immutable source pages or commit durability.
            async with conn.cursor() as writer:
                await writer.executemany(
                    """INSERT INTO market_facts(owner_id,source_revision,series_fingerprint,stream_id,page_id,id,source_time,contents,fingerprint)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(owner_id,source_revision,series_fingerprint,fingerprint) DO NOTHING""",
                    [(
                        task["owner_id"],
                        stream["source_revision"],
                        series_fingerprint(query),
                        stream["id"],
                        page_id,
                        uuid4(),
                        source_time(fact["at"], "UTC"),
                        Jsonb(fact),
                        digest(fact),
                    ) for fact in facts],
                )
                changed = writer.rowcount > 0
        if finalized:
            # Retire the exact closed session in the very transaction that
            # inserts (or verifies the idempotent presence of) its quote.
            await conn.execute("""
                UPDATE market_demands SET revoked_at=clock_timestamp()
                WHERE owner_id=%s AND stream_id=%s AND origin='portfolio.latest'
                  AND principal=ANY(%s) AND revoked_at IS NULL
            """, (task["owner_id"], stream["id"], finalized))
        if changed:
            await conn.execute(
                "INSERT INTO market_cache_generations(owner_id) VALUES(%s) ON CONFLICT(owner_id) DO UPDATE SET generation=market_cache_generations.generation+1",
                (task["owner_id"],),
            )
        await conn.execute(
            "UPDATE market_data_jobs SET cursor=%s,page_count=%s,state=%s WHERE task_id=%s",
            (cursor, page, "partial" if cursor else "observed", task["id"]),
        )
        if unclosed:
            return await stop(conn, db, task, "source_pagination_unclosed")
        if query.kind != "latest" and cursor is None:
            rows = await (
                await conn.execute(
                    "SELECT id,issues,raw_bytes,cursor_in,observed_at FROM market_source_pages WHERE task_id=%s ORDER BY page_number",
                    (task["id"],),
                )
            ).fetchall()
            observed_times = set()
            for page_row in rows:
                page_facts, _, _ = decode(policy, fetch_query, bytes(page_row["raw_bytes"]), cursor_in=page_row['cursor_in'],observed_at=page_row['observed_at'])
                rejected_times = {
                    issue["at"]
                    for issue in page_row["issues"]
                    if issue.get("reason") == "source_future_observation" and "at" in issue
                }
                observed_times.update(fact["at"] for fact in page_facts if fact["at"] not in rejected_times)
            assurance = ("controlled_rt_observed_snapshot" if policy.fixture else "source_rt_observed_snapshot") if query.kind=='price_series' else "controlled_terminal_pages" if policy.fixture else "source_terminal_pages"
            if not observed_times:
                assurance += "_empty"
            if any(row["issues"] for row in rows):
                assurance += "_partial_records"
            await conn.execute(
                """INSERT INTO market_coverage_receipts(owner_id,stream_id,task_id,page_ids,terminal_page,window_from,window_through,assurance,point_count,incremental)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    task["owner_id"],
                    stream["id"],
                    task["id"],
                    [row["id"] for row in rows],
                    page_id,
                    fetch_query.start,
                    query.through,
                    assurance,
                    len(observed_times),
                    bool(fetch_start),
                ),
            )
            # The verified history just reached a terminal page. Publish the
            # ready minute-chart payload now so reads do not replay originals.
            try:
                if query.frame == "minute" and query.kind in ("bars", "price_series"):
                    from .market_chart_projection import rebuild as rebuild_chart

                    clock = getattr(authority, "clock", None)
                    await rebuild_chart(conn, stream, policy, query, clock() if clock else None)
            except Exception:  # noqa: BLE001 -- the API keeps its verified read fallback
                import logging

                logging.getLogger("alcor.worker").warning("chart_projection_unavailable")
            await finish(
                Bound(conn, db.settings),
                task,
                result={
                    "streamId": str(stream["id"]),
                    "coverage": assurance,
                    "fullBusinessHistoryVerified": False,
                },
            )
            return "complete"
        if query.kind == "latest":
            # Align latest cadence to shared clock boundaries so claim_batch +
            # LatestBatch coalesce symbols into one provider RPC instead of
            # staggering them into OpenD rate limits.
            hot = any(d.get("hot_until") is not None and d["hot_until"] > job["now"] for d in demands)
            cadence, lead = latest_cadence_seconds(policy, query, hot=hot, now=job["now"])
            await conn.execute(
                "UPDATE market_streams SET next_due=to_timestamp(ceil(extract(epoch from clock_timestamp()+make_interval(secs=>%s))/%s::double precision)*%s::double precision) WHERE owner_id=%s AND id=%s",
                (lead, cadence, cadence, task["owner_id"], stream["id"]),
            )
        else:
            await conn.execute(
                "UPDATE market_streams SET next_due=clock_timestamp() WHERE owner_id=%s AND id=%s",
                (task["owner_id"], stream["id"]),
            )
        await conn.execute(
            "UPDATE tasks SET status='queued',attempts=0,lease_until=NULL,result=%s WHERE id=%s",
            (
                Jsonb(
                    {"streamId": str(stream["id"]), "state": "observed" if facts else "unknown", "page": page}
                ),
                task["id"],
            ),
        )
        return "observed" if query.kind == "latest" else "more"


async def stop(conn, db, task, reason):
    if reason in {
        "cancelled",
        "authorization_revoked",
        "source_authorization_unavailable",
        "restore_quarantined",
    }:
        await conn.execute("UPDATE tasks SET status='cancel_requested' WHERE id=%s", (task["id"],))
        await finish(
            Bound(conn, db.settings), task, result={"reason": reason, "providerCallsReplayed": False}
        )
    else:
        await finish(
            Bound(conn, db.settings),
            task,
            result={"reason": reason, "providerCallsReplayed": False},
            error_code=reason,
        )
    await conn.execute(
        "UPDATE market_data_jobs SET state=%s,last_source_error=%s WHERE task_id=%s",
        (reason, reason, task["id"]),
    )
    return reason
