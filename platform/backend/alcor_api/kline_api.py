"""Private history controls. The archive is metadata over existing licensed facts, never a second OHLC store."""

from datetime import date, datetime, time
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from . import kline_shared
from . import market_yahoo_history as yahoo
from .fx_reference import external_delivery_blocked
from .kline_archive import BEIJING, DAY, MARKETS, clock, daily, daily_budget, request_item, sessions, sources
from .kline_directory import normalize
from .legacy_history_bars import aggregate_observed_days, bar_rows
from .legacy_identity import assert_native_origin, body
from .market_contract import ZONES, series_fingerprint
from .market_history_reads import HistoryUnavailable, LicensedHistory
from .security import assert_expected_account, lock_read_identity

CONFIG = {"enabled", "opportunistic", "expandCatalog", "startMinute", "duration", "dailyLimit", "reserve"}
BASE = {"action", "revision", "requestId", "sourceRevision"}
ITEM = kline_shared.FIELDS + ",priority,state,last_attempt,identity_conflict,last_issue"
HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"}


def response(data):
    return JSONResponse(jsonable_encoder(data), headers=HEADERS)


def parse_symbol(market, raw):
    try:
        return normalize(market, raw)
    except (TypeError, ValueError):
        raise HTTPException(400, "请输入美股、港股或 A 股的有效代码") from None


def validate(data):
    try:
        rid = UUID(data["requestId"])
        source = UUID(data["sourceRevision"])
        if type(data["revision"]) is not int or data["revision"] < 0:
            raise ValueError()
        if data["action"] == "save" and set(data) == BASE | CONFIG:
            if any(type(data[k]) is not bool for k in ("enabled", "opportunistic", "expandCatalog")):
                raise ValueError()
            for k, low, high in (
                ("startMinute", 0, 1439),
                ("duration", 5, 180),
                ("dailyLimit", 0, 10000),
                ("reserve", 0, 10000),
            ):
                if k == "dailyLimit" and data[k] is None:
                    continue
                if type(data[k]) is not int or not low <= data[k] <= high:
                    raise ValueError()
        elif data["action"] == "request" and set(data) == BASE | {"market", "code"}:
            data["code"] = parse_symbol(data["market"], data["code"])
        elif data["action"] == "market" and set(data) == BASE | {"market"} and data["market"] in MARKETS:
            pass
        else:
            raise ValueError()
        return rid, source
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(400, "更新计划参数不正确") from None


def config(plan):
    if not plan:
        return {
            "enabled": False,
            "opportunistic": True,
            "expandCatalog": True,
            "startMinute": 510,
            "duration": 30,
            "dailyLimit": None,
            "reserve": 20,
        }
    return {
        "enabled": plan["enabled"],
        "opportunistic": plan["opportunistic"],
        "expandCatalog": plan["expand_catalog"],
        "startMinute": plan["start_minute"],
        "duration": plan["duration"],
        "dailyLimit": plan["daily_limit"],
        "reserve": plan["reserve"],
    }


async def overview(conn, owner, rev, policy, now, term):
    markets = []
    for market in MARKETS:
        if market not in policy.markets:
            continue
        days = await sessions(conn, market, now, owner, rev)
        end = next(iter(days), None)
        row = await (
            await conn.execute(
                """
          WITH selected AS (SELECT *, (priority<3 OR admitted_on=%s OR on_demand OR stream_id IS NOT NULL) AS batch
            FROM kline_items WHERE owner_id=%s AND source_revision=%s AND market=%s AND NOT identity_conflict)
          SELECT count(*) total,count(*) FILTER(WHERE day_count>0) stored,
            count(*) FILTER(WHERE batch) planned,count(*) FILTER(WHERE batch AND last_day=%s) updated,
            count(*) FILTER(WHERE last_issue IS NOT NULL) failures,
            count(*) FILTER(WHERE cardinality(gaps)>0) missing,coalesce(sum(day_count),0) bars,
            count(*) FILTER(WHERE admitted_on=%s) added FROM selected
        """,
                (now.astimezone(BEIJING).date(), owner, rev, market, end, now.astimezone(BEIJING).date()),
            )
        ).fetchone()
        markets.append({"market": market, **row, "end": end})
    items = await (
        await conn.execute(
            f"""{kline_shared.NAME_CTE} SELECT {ITEM} FROM kline_items i {kline_shared.MATERIAL_NAME_JOIN}
        WHERE owner_id=%s AND source_revision=%s AND market=ANY(%s) AND (%s='' OR position(%s in upper(code||' '||{kline_shared.SYMBOL_NAME}))>0)
        ORDER BY identity_conflict DESC,stream_id IS NOT NULL DESC,on_demand DESC,priority,
                 last_attempt DESC NULLS LAST,market,code LIMIT 40""",
            (kline_shared.REFERENCE_STOCK_NAMES, owner, rev, list(policy.markets), term, term),
        )
    ).fetchall()
    issues = await (
        await conn.execute(
            """SELECT market,code,identity_conflict FROM kline_items
        WHERE owner_id=%s AND source_revision=%s AND market=ANY(%s)
          AND (identity_conflict OR last_issue IS NOT NULL OR cardinality(gaps)>0)
        ORDER BY identity_conflict DESC, (last_issue IS NOT NULL) DESC,priority,market,code LIMIT 4""",
            (owner, rev, list(policy.markets)),
        )
    ).fetchall()
    return markets, items, issues


async def provider_roles(authority, conn, owner, selected):
    # Source permissions describe installed capabilities, never a live connectivity assertion.
    result = {name: [] for name in ("futu", "yahoo", "tencent", "eastmoney")}
    for revision, policy in await authority.approved_sources(conn, owner):
        if policy.source not in result or not set(policy.markets).intersection(MARKETS):
            continue
        modes = result[policy.source]
        if policy.source == "futu" and selected and revision == selected[0]:
            modes.append("日 K 入库")
        elif (
            policy.source == "yahoo"
            and policy.source_version == yahoo.VERSION
            and "bars.day" in policy.purposes
        ):
            modes.append("日期对照")
        elif policy.source in ("tencent", "eastmoney"):
            if "latest" in policy.purposes:
                modes.append("实时")
            if any(tag.startswith("price_series.minute") for tag in policy.purposes):
                modes.append("分时")
    return {name: " · ".join(dict.fromkeys(modes)) or "未接入" for name, modes in result.items()}


def mount(app, settings, authority, member, transport):
    history = LicensedHistory(authority)
    db = authority.db

    async def authenticated(request, write=False):
        assert_native_origin(request, settings)
        who = await member(request)
        assert_expected_account(request, who.id)
        if write and who.role != "admin":
            raise HTTPException(403, "仅管理员可管理采集")
        rate = app.state.rate_limit if write else app.state.read_rate_limit
        if not await rate(
            db, ("kline-edit:" if write else "kline-read:") + who.id, 24 if write else 100, window_seconds=60
        ):
            raise HTTPException(429, "请稍后再试", headers={"Retry-After": "60"})
        return who

    @app.get("/api/fire/kline-archive")
    async def read(
        request: Request, search: str = "", view: str = "", market: str = "",
        page: int = 1, day: str = "", month: str = "",
    ):
        who = await authenticated(request)
        if len(search) > 48 or market not in ("", *MARKETS) or not 1 <= page <= 10000:
            raise HTTPException(400, "证券列表条件无效")
        if view not in ("", "securities", "archived", "calendar"):
            raise HTTPException(400, "行情视图无效")
        try:
            archive_day = date.fromisoformat(day) if day else None
            first = date.fromisoformat(month + "-01") if view == "calendar" else None
            after = (first.replace(day=28) + 4 * DAY).replace(day=1) if first else None
        except (ValueError, OverflowError):
            raise HTTPException(400, "归档日期无效") from None
        async with db.connection() as conn, conn.transaction():
            await lock_read_identity(conn, who, require_admin=who.role == "admin")
            plan = await kline_shared.plan_for_site(conn)
            manager = who.role == "admin"
            if view:
                collector = manager and (not plan or plan["owner_id"] == who.id)
                if view != "securities" and not collector:
                    raise HTTPException(403, "仅采集管理员可查看归档记录")
                choice = await kline_shared.shared_source(authority, conn, plan)
                if not plan and collector:
                    installed = await sources(authority, conn, who.id)
                    choice = installed[0] if len(installed) == 1 else None
                result = {
                    "owner": who.id, "sourceRevision": choice[0] if choice else None,
                    "items": [], "total": 0, "page": 1, "pages": 1, "dates": [],
                    "source": choice[1].source if choice else None,
                }
                if choice and plan:
                    markets = [m for m in choice[1].markets if not market or m == market]
                    if view == "securities":
                        result.update(await kline_shared.catalogue_page(
                            conn, plan["owner_id"], choice[0], markets, search.strip().upper(), page, collector,
                        ))
                    elif view == "archived":
                        result.update(await kline_shared.archived_page(
                            conn, plan["owner_id"], choice[0], markets, archive_day, page,
                        ))
                    else:
                        assert first and after
                        days = await kline_shared.archive_calendar(
                            conn, plan["owner_id"], choice[0], markets, first, after,
                        )
                        result["dates"] = [row["archive_day"] for row in days]
                return response(result)
            if not manager or plan and plan["owner_id"] != who.id:
                choice = await kline_shared.shared_source(authority, conn, plan)
                result = {
                    "owner": who.id,
                    "canManage": manager,
                    "isCollector": False,
                    "sourceRevision": choice[0] if choice else None,
                    "totals": await kline_shared.totals(conn, plan["owner_id"] if plan else None, choice),
                    "items": await kline_shared.symbols(conn, plan, choice, search.strip().upper()),
                }
                if manager and plan:
                    result.update(
                        config=config(plan),
                        revision=plan["revision"],
                        state=plan["state"],
                        markets=[],
                        directory={},
                        lastRun=plan["last_run"],
                        quota=None,
                    )
                return response(result)
            available = await sources(authority, conn, who.id)
            selected = next((pair for pair in available if plan and pair[0] == plan["source_revision"]), None)
            if selected is None and len(available) == 1:
                selected = available[0]
            active = bool(selected and plan and plan["source_revision"] == selected[0])
            meta = {
                "owner": who.id,
                "canManage": True,
                "isCollector": True,
                "providers": await provider_roles(authority, conn, who.id, selected),
                "sourceRevision": selected[0] if selected else None,
                "revision": plan["revision"] if plan else 0,
                "config": config(plan if active else None),
                "state": plan["state"]
                if active
                else "changed"
                if plan
                else "ready"
                if selected
                else "unconfigured",
                "markets": [],
                "items": [],
                "totals": await kline_shared.totals(conn, who.id, selected),
                "directory": {},
                "lastRun": None,
                "quota": None,
            }
            if selected:
                meta["markets"], meta["items"], meta["issues"] = await overview(
                    conn, who.id, selected[0], selected[1], clock(authority), search.strip().upper()
                )
            if active:
                meta.update(directory=plan["directory_checks"], lastRun=plan["last_run"])
                if plan["quota_at"]:
                    meta["quota"] = {
                        "at": plan["quota_at"],
                        "budget": daily_budget(plan, sum(m["added"] for m in meta["markets"])),
                        "used": plan["quota_used"],
                        "left": plan["quota_left"],
                    }
            return response(meta)

    @app.post("/api/fire/kline-archive")
    async def write(request: Request):
        who = await authenticated(request, True)
        data = await body(request, tuple(BASE | CONFIG | {"market", "code"}))
        rid, rev = validate(data)
        op = {"action": "archive." + data["action"], "input": data}
        now = clock(authority)
        async with db.connection() as conn, conn.transaction():
            actor = await authority.owner_lock(conn, who)
            if actor["role"] != "admin":
                raise HTTPException(403, "权限已变化")
            previous = await authority.receipt(conn, who.id, rid, op)
            if previous:
                return response(previous)
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('kline.site.plan',0))")
            plan = await (await conn.execute("SELECT * FROM kline_plans FOR UPDATE")).fetchone()
            owner = plan["owner_id"] if plan else who.id
            if owner != who.id and not await kline_shared.shared_source(authority, conn, plan):
                raise HTTPException(409, "当前采集来源不可用")
            version = plan["revision"] if plan else 0
            if version != data["revision"]:
                raise HTTPException(409, "计划已变化，请刷新后再操作")
            available = dict(await sources(authority, conn, owner))
            if rev not in available or (owner != who.id and rev != plan["source_revision"]):
                raise HTTPException(409, "富途日线和额度权限不可用，请检查行情源")
            if data["action"] == "save":
                if plan and plan["source_revision"] != rev:
                    await conn.execute(
                        "UPDATE kline_items SET stream_id=NULL,generation=NULL,state='waiting' WHERE owner_id=%s AND stream_id IS NOT NULL",
                        (owner,),
                    )
                    await conn.execute("DELETE FROM kline_plans WHERE owner_id=%s", (owner,))
                await conn.execute(
                    """INSERT INTO kline_plans(owner_id,source_revision,revision,enabled,opportunistic,
                    expand_catalog,start_minute,duration,daily_limit,reserve,next_tick,next_seed)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(owner_id) DO UPDATE SET revision=excluded.revision,enabled=excluded.enabled,
                    opportunistic=excluded.opportunistic,expand_catalog=excluded.expand_catalog,start_minute=excluded.start_minute,
                    duration=excluded.duration,daily_limit=excluded.daily_limit,reserve=excluded.reserve,
                    next_tick=excluded.next_tick,next_seed=excluded.next_seed,state='waiting',quota_at=NULL""",
                    (
                        owner,
                        rev,
                        version + 1,
                        data["enabled"],
                        data["opportunistic"],
                        data["expandCatalog"],
                        data["startMinute"],
                        data["duration"],
                        data["dailyLimit"],
                        data["reserve"],
                        now,
                        now,
                    ),
                )
                version += 1
            else:
                if (
                    not plan
                    or not plan["enabled"]
                    or plan["source_revision"] != rev
                    or data["market"] not in available[rev].markets
                ):
                    raise HTTPException(409, "请先启用当前来源的更新计划")
                if data["action"] == "request":
                    await request_item(conn, owner, rev, data["market"], data["code"], now)
                else:
                    await conn.execute(
                        """UPDATE kline_items SET on_demand=true,next_due=%s,requested_at=%s
                       WHERE owner_id=%s AND source_revision=%s AND market=%s AND NOT identity_conflict AND failures=0
                       AND (priority<3 OR admitted_on=%s) AND stream_id IS NULL""",
                        (now, now, owner, rev, data["market"], now.astimezone(BEIJING).date()),
                    )
                await conn.execute("UPDATE kline_plans SET next_tick=%s WHERE owner_id=%s", (now, owner))
            return response(
                await authority.save_receipt(
                    conn, who.id, rid, op, {"requestId": str(rid), "revision": version}
                )
            )

    @app.get("/api/fire/kline-archive/series")
    async def detail(request: Request, market: str, code: str, period: str = "day", source: str = ""):
        who = await authenticated(request)
        symbol = parse_symbol(market, code)
        if period not in ("day", "week", "month", "year"):
            raise HTTPException(400, "无效周期")
        async with db.connection() as conn, conn.transaction():
            plan = await kline_shared.plan_for_site(conn)
        if who.role != "admin" or plan and plan["owner_id"] != who.id:
            item, bars = await kline_shared.read_series(authority, who, market, symbol, source)
            days = {}
            for bar in bars:
                if bar["d"] in days and days[bar["d"]] != bar:
                    raise HTTPException(409, "同日行情存在冲突")
                days[bar["d"]] = bar
            ordered = list(days.values())
            if len(ordered) != item["day_count"]:
                raise HTTPException(409, "行情更新中，请刷新")
            return response(
                {
                    "item": item,
                    "count": len(ordered),
                    "bars": ordered if period == "day" else aggregate_observed_days(ordered, period),
                    "first": ordered[0]["d"],
                    "last": ordered[-1]["d"],
                }
            )
        async with db.connection() as conn, conn.transaction():
            await lock_read_identity(conn, who, require_admin=True)
            choice = next((p for p in await sources(authority, conn, who.id) if str(p[0]) == source), None)
            if not choice or market not in choice[1].markets:
                raise HTTPException(403, "历史来源已变化")
            item = await (
                await conn.execute(
                    f"""{kline_shared.NAME_CTE} SELECT {ITEM} FROM kline_items i {kline_shared.MATERIAL_NAME_JOIN} WHERE owner_id=%s AND
                source_revision=%s AND market=%s AND code=%s""",
                    (kline_shared.REFERENCE_STOCK_NAMES, who.id, choice[0], market, symbol),
                )
            ).fetchone()
            if item and item["identity_conflict"]:
                raise HTTPException(409, "证券代码对应的标的发生变化，需先核对")
            today = clock(authority).astimezone(ZoneInfo(ZONES[market])).date()
            fingerprint = series_fingerprint(daily(market, symbol, today, today))
            # Use a single authorized read for normal histories. Long-running plans can
            # exceed the proof budget of 256 distinct original pages, even for one year.
            span = await (
                await conn.execute(
                    """SELECT min(source_time) lo,max(source_time) hi,
                count(DISTINCT page_id) pages FROM market_facts WHERE owner_id=%s
                AND source_revision=%s AND series_fingerprint=%s""",
                    (who.id, choice[0], fingerprint),
                )
            ).fetchone()
        windows = [None]
        if span["pages"] > 240:
            windows = []
            cursor = span["lo"]
            while cursor <= span["hi"]:
                windows.append((cursor, cursor + 180 * DAY))
                cursor += 180 * DAY
        by_day = {}
        for window in windows:
            try:
                rows, policy, query, _ = await history.read(
                    who,
                    market,
                    symbol,
                    frame="day",
                    adjust="none",
                    limit=16001,
                    source_revision=source,
                    fact_window=window,
                )
            except HistoryUnavailable:
                continue
            for bar in bar_rows(rows, policy, query, now=clock(authority)):
                if bar["d"] in by_day and by_day[bar["d"]] != bar:
                    raise HTTPException(409, "同一交易日有不同的日线，请检查证券标识")
                by_day[bar["d"]] = bar
        ordered = [by_day[d] for d in sorted(by_day)]
        series = ordered if period == "day" else aggregate_observed_days(ordered, period)
        return response(
            {
                "item": item,
                "bars": series,
                "count": len(ordered),
                "first": ordered[0]["d"] if ordered else None,
                "last": ordered[-1]["d"] if ordered else None,
            }
        )

    @app.post("/api/fire/kline-archive/compare")
    async def compare(request: Request):
        """One requested calendar year. No job, receipt, quote import or comparison state."""
        who = await authenticated(request, True)
        data = await body(request, ("source", "market", "code", "year"))
        market = data.get("market")
        symbol = parse_symbol(market, data.get("code"))
        year = data.get("year")
        zone = ZoneInfo(ZONES[market])
        today = clock(authority).astimezone(zone).date()
        if type(year) is not int or not 1970 <= year <= today.year:
            raise HTTPException(400, "请输入有效年份")
        first = date(year, 1, 1)
        last = date(year, 12, 31)
        if year == today.year:
            try:
                calendar_rev = UUID(data["source"])
            except (ValueError, TypeError, KeyError, AttributeError):
                raise HTTPException(400, "来源标识无效") from None
            async with db.connection() as conn:
                closed = await sessions(conn, market, clock(authority), who.id, calendar_rev)
            if not closed:
                raise HTTPException(409, "交易日历暂不可用")
            last = next(iter(closed))
        if first > last:
            raise HTTPException(400, "当年还没有已结束的交易日")
        query = daily(market, symbol, first, last)

        async def permitted(conn):
            await lock_read_identity(conn, who, require_admin=True)
            if await external_delivery_blocked(conn):
                raise HTTPException(403, "外部行情请求已暂停")
            available = await authority.approved_sources(conn, who.id)
            rev = next(
                (
                    r
                    for r, p in await sources(authority, conn, who.id)
                    if str(r) == data.get("source") and market in p.markets
                ),
                None,
            )
            if not rev:
                raise HTTPException(403, "富途来源不可用")
            active = await (
                await conn.execute(
                    """SELECT 1 FROM kline_items WHERE owner_id=%s AND
                source_revision=%s AND market=%s AND code=%s AND NOT identity_conflict""",
                    (who.id, rev, market, symbol),
                )
            ).fetchone()
            if not active:
                raise HTTPException(409, "请先加入当前证券")
            choices = [
                (r, p)
                for r, p in available
                if p.source == "yahoo"
                and p.source_version == yahoo.VERSION
                and "bars.day" in p.purposes
                and market in p.markets
            ]
            if len(choices) != 1:
                raise HTTPException(409, "请先配置一个可用于本市场的 Yahoo 日线来源")
            reference, policy = choices[0]
            authority.validate_query(policy, query)
            return rev, reference, policy

        if not await app.state.rate_limit(db, "kline-compare:" + who.id, 5, window_seconds=60):
            raise HTTPException(429, "请稍后再对照")
        async with db.connection() as conn, conn.transaction():
            rev, reference, policy = await permitted(conn)
        try:
            raw, _ = await transport.read(policy, query, None)
            facts, issues, cursor = yahoo.parse(raw, query, policy=policy)
            remote = {datetime.fromisoformat(f["at"]).astimezone(zone).date() for f in facts}
            if cursor or issues or not remote or len(remote) != len(facts):
                raise ValueError()
        except (ValueError, TypeError, AttributeError, KeyError, OSError, RuntimeError, OverflowError):
            raise HTTPException(502, "Yahoo 未返回可对照的完整页面，日线未改动") from None
        async with db.connection() as conn, conn.transaction():
            current, other, live = await permitted(conn)
            if (current, other, live.fingerprint) != (rev, reference, policy.fingerprint):
                raise HTTPException(409, "行情来源已变化")
            rows = await (
                await conn.execute(
                    """SELECT DISTINCT (source_time AT TIME ZONE %s)::date AS day
                FROM market_facts WHERE owner_id=%s AND source_revision=%s AND series_fingerprint=%s
                AND source_time>=%s AND source_time<%s""",
                    (
                        ZONES[market],
                        who.id,
                        rev,
                        series_fingerprint(query),
                        datetime.combine(first, time.min, zone),
                        datetime.combine(last + DAY, time.min, zone),
                    ),
                )
            ).fetchall()
            local = {r["day"] for r in rows}
        return response(
            {
                "year": year,
                "through": last,
                "onlyYahoo": sorted(remote - local),
                "onlyLocal": sorted(local - remote),
            }
        )
