"""Local PG and synthetic SDK only. No real upstream data or credentials."""

# ruff: noqa: F811  (shared pytest web fixture)
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from alcor_api.kline_archive import choose_interval, floor_day, in_slot, sessions
from alcor_api.kline_directory import parse
from alcor_api.kline_worker import tick
from alcor_api.market_authority import Policy
from alcor_api.market_calendar import Calendars
from alcor_api.market_worker import claim, execute, schedule
from alcor_api.native_app_auth import issue_grant
from test_legacy_site_settings import legacy  # noqa: F401

URL = "/api/fire/kline-archive"
AT = datetime(2026, 12, 12, 0, 40, tzinfo=UTC)


class Synthetic:
    fixture = True

    def __init__(self):
        self.calls = []
        self.left = 80

    async def diagnostic(self, policy, action):
        assert action == "futu.quota"
        return {"historyKl": {"used_quota": 20, "remain_quota": self.left}}

    async def read(self, policy, query, cursor):
        self.calls.append(query)
        records = [
            {
                "code": "US.TEST",
                "time_key": d + " 00:00:00",
                "open": 10,
                "high": 12,
                "low": 9,
                "close": 11,
                "volume": 10,
            }
            for d in ("2026-12-09", "2026-12-11")
            if query.start <= d <= query.through
        ]
        return json.dumps(
            {"records": records, "nextCursor": None}
        ).encode(), "sdk_json_representation_not_wire_bytes"


async def configure(app, admin, client, legacy):
    a = app.state.market_authority
    a.policy_provider = None
    a.clock = lambda: AT
    a.policies = (
        Policy(
            "isolated",
            "futu",
            "futu-sdk-records-v1",
            "fixture",
            "f" * 64,
            admin,
            "test",
            ("bars.day", "futu.quota"),
            ("US", "HK", "CN"),
            True,
        ),
    )
    await Calendars(a.db).ensure_builtin()
    cfg = await client.post("/api/market/sources", json={"request_id": str(uuid4()), "policy_id": "isolated"})
    assert cfg.status_code == 200, cfg.text
    rev = cfg.json()["revision"]
    resp = await legacy.get(URL)
    assert resp.status_code == 200, resp.text
    meta = resp.json()
    assert meta["config"]["dailyLimit"] is None
    assert meta["sourceRevision"] == rev and not meta["config"]["enabled"]
    payload = dict(action="save", revision=0, requestId=str(uuid4()), sourceRevision=rev, **meta["config"])
    payload.update(enabled=True, expandCatalog=False)
    res = await legacy.post(URL, json=payload)
    assert res.status_code == 200, res.text
    assert (await legacy.post(URL, json=payload)).json() == res.json()
    assert (await legacy.post(URL, json={**payload, "dailyLimit": 9})).status_code == 409
    ask = {
        "action": "request",
        "revision": 1,
        "requestId": str(uuid4()),
        "sourceRevision": rev,
        "market": "US",
        "code": "TEST",
    }
    assert (await legacy.post(URL, json=ask)).status_code == 200
    return a, rev, payload


async def test_archive_worker_routes_and_privacy(app, admin, client, legacy):
    a, rev, payload = await configure(app, admin, client, legacy)
    fake = Synthetic()
    assert (await legacy.get(URL, headers={"x-alcor-expected-account": "someone-else"})).status_code == 403
    assert (await legacy.get(URL, headers={"authorization": "Bearer not-web"})).status_code == 403
    assert await tick(a, fake) == "check_quota"
    a.clock = lambda: AT + timedelta(seconds=5)
    assert await tick(a, fake) == "running"
    assert await tick(a, fake) == "idle"
    assert await schedule(a) == 1
    task = await claim(a.db, uuid4(), kind="market.history")
    assert await execute(a, task, fake) == "complete"
    assert len(fake.calls) == 1
    a.clock = lambda: AT + timedelta(seconds=15)
    await tick(a, fake)
    res = await legacy.get(URL)
    assert res.status_code == 200, res.text
    assert "no-store" in res.headers["cache-control"]
    assert res.json()["issues"][0]["code"] == "TEST"
    item = res.json()["items"][0]
    assert item["day_count"] == 2 and item["gaps"] == ["2026-12-10"], item
    archive = (await legacy.get(URL, params={"view": "archived", "day": "2026-12-12"})).json()
    assert archive["total"] == 1
    assert [archive["items"][0][key] for key in ("days", "weeks", "months", "years")] == [2, 1, 1, 1]
    # An archive row created before period metadata was introduced remains readable.
    async with a.db.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM kline_archive_days WHERE owner_id=%s AND source_revision=%s", (admin, rev))
    restored = (await legacy.get(URL, params={"view": "archived", "day": "2026-12-12"})).json()
    assert restored == archive
    async with a.db.connection() as conn:
        assert (await (await conn.execute("SELECT count(*) FROM kline_archive_days")).fetchone())["count"] == 0
    for period, count in (("day", 2), ("week", 1), ("month", 1), ("year", 1)):
        result = await legacy.get(
            URL + "/series", params={"market": "US", "code": "TEST", "period": period, "source": rev}
        )
        assert result.status_code == 200, result.text
        series = result.json()
        assert len(series["bars"]) == count and series["count"] == 2
        assert series["bars"][0]["c"] == 11
    day = (await legacy.get(URL + "/series", params={"market": "US", "code": "TEST", "source": rev})).json()
    async with a.db.connection() as conn, conn.transaction():
        user = await (await conn.execute("SELECT * FROM users WHERE id=%s", (admin,))).fetchone()
        grant = await issue_grant(conn, user, "portfolio.read", "Synthetic archive reader")
    headers = {"authorization": "Bearer " + grant["access_token"]}
    params = {"market": "US", "code": "TEST", "view": "history"}
    for version in (1, 2):
        url = f"/api/v{version}/stock-detail"
        raw = await client.get(url, params={**params, "adjust": "none"}, headers=headers)
        assert raw.status_code == 200, raw.text
        assert raw.json()["data"] == {
            "market": "US", "code": "TEST", "historyLimit": 320, "adjust": "none",
            "source": "futu", "sourceRevision": rev, "kline": day["bars"],
        }
        missing = await client.get(url, params=params, headers=headers)
        assert missing.status_code == 503 and missing.json()["code"] == 50002
    assert len(fake.calls) == 1
    from datetime import date

    from alcor_api.kline_archive import daily, reusable_stream

    async with a.db.connection() as conn:
        # A narrower closed-day request reuses the same stream. An earlier gap cannot be hidden.
        end = date(2026, 12, 11)
        assert await reusable_stream(conn, admin, rev, daily("US", "TEST", end, end), 1, AT)
        assert not await reusable_stream(conn, admin, rev, daily("US", "TEST", date(2026, 12, 9), end), 2, AT)
    pause = {**payload, "revision": 1, "enabled": False, "requestId": str(uuid4())}
    assert (await legacy.post(URL, json=pause)).status_code == 200
    assert await tick(a, fake) == "idle"
    assert await schedule(a) == 0
    revoked = await client.request("DELETE", "/api/market/sources/" + rev, json={"request_id": str(uuid4())})
    assert revoked.status_code == 200
    assert (await legacy.get(URL)).json()["items"] == []
    assert (
        await legacy.get(URL + "/series", params={"market": "US", "code": "TEST", "source": rev})
    ).status_code == 403


async def test_quota_and_calendar(app, admin, client, legacy):
    a, _rev, _payload = await configure(app, admin, client, legacy)
    fake = Synthetic()
    fake.left = 1
    assert await tick(a, fake) == "check_quota"
    a.clock = lambda: AT + timedelta(seconds=3)
    assert await tick(a, fake) == "reserved"
    assert await schedule(a) == 0 and not fake.calls
    async with a.db.connection() as conn:
        days = await sessions(conn, "US", AT)
    end = next(iter(days))
    summary = end, end, end, 1, []
    assert choose_interval(days, summary, [], AT, deep=False) == (None, "current")
    first, why = choose_interval(days, summary, [], AT, deep=True)
    assert why == "early" and first[0] == floor_day(end)
    following, _ = choose_interval(
        days,
        (first[0], end, end, 20, []),
        [{"lo": first[0], "hi": first[1], "created_at": AT}],
        AT,
        deep=True,
    )
    assert following[0] == first[1] + timedelta(days=1)


async def test_archive_pages_at_catalogue_scale(app, admin, client, legacy):
    from time import perf_counter

    a, rev, _ = await configure(app, admin, client, legacy)
    async with a.db.connection() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO kline_items(owner_id,source_revision,market,code,name,day_count,last_collected)
            SELECT %s,%s,m,m||lpad(n::text,4,'0'),m||' Fixture '||n,20,%s
            FROM unnest(ARRAY['US','HK','CN']) m CROSS JOIN generate_series(1,3200) n""",
            (admin, rev, AT),
        )
    async def read(**params):
        start = perf_counter()
        response = await legacy.get(URL, params=params)
        print(f"{params} {(perf_counter()-start)*1000:.1f} ms")
        assert response.status_code == 200, response.text
        return response.json()

    first = await read(view="securities", market="US")
    next_page = await read(view="securities", market="US", page=2)
    last = await read(view="securities", market="US", page=161)
    assert first["total"] == 3201 and len(first["items"]) == len(next_page["items"]) == 20
    assert {i["code"] for i in first["items"]}.isdisjoint(i["code"] for i in next_page["items"])
    assert last["items"][-1]["code"] == "US3200"
    assert (await read(view="securities", search="Fixture 3199"))["total"] == 3
    assert (await read(view="securities", search="US3200"))["items"][0]["code"] == "US3200"
    archived = await read(view="archived", market="HK", day="2026-12-12", page=2)
    assert archived["total"] == 3200 and len(archived["items"]) == 10
    assert archived["items"][0]["weeks"] is None
    assert (await read(view="calendar", market="HK", month="2026-12"))["dates"] == ["2026-12-12"]
    assert (await read(view="calendar", month="2026-11"))["dates"] == []


async def test_archive_falls_back_to_exact_reference_name(app, admin, client, legacy):
    a, rev, _ = await configure(app, admin, client, legacy)
    async with a.db.connection() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO kline_items(owner_id,source_revision,market,code,name,day_count,last_collected,identity_conflict)
            SELECT %s,%s,'US',v.code,v.name,1,%s,v.conflict FROM (VALUES
                ('FBL',' ',false),('GGLL','ggll',false),('METU','',true),('GGLS','现有证券名',false)
            ) v(code,name,conflict)""",
            (admin, rev, AT),
        )
    names = {"FBL": "GraniteShares 2x Long META Daily ETF", "GGLL": "Direxion Daily GOOGL Bull 2X Shares"}
    page = (await legacy.get(URL, params={"view": "securities", "market": "US"})).json()
    items = {item["code"]: item["name"] for item in page["items"]}
    assert {code: items[code] for code in names} == names
    assert items["METU"] == "" and items["GGLS"] == "现有证券名"
    for code, name in names.items():
        for view in ("securities", None):
            params = {"search": name, **({"view": view} if view else {})}
            result = (await legacy.get(URL, params=params)).json()
            assert [(item["code"], item["name"]) for item in result["items"]] == [(code, name)]
        series = await legacy.get(URL + "/series", params={"market": "US", "code": code, "source": rev})
        assert series.status_code == 200 and series.json()["item"]["name"] == name
    archived = (await legacy.get(URL, params={"view": "archived", "day": "2026-12-12"})).json()
    assert {(item["code"], item["name"]) for item in archived["items"]} >= set(names.items())


def test_directory_roundtrip_and_cross_midnight():
    rows = parse(
        "HK", [["HK.00700", "示例", "555"], ["HK.00700", "示例", "555"], ["US.SKIP", "别的市场", "888"]]
    )
    assert len(rows) == 1 and rows[0]["code"] == "00700"
    plan = {"start_minute": 1430, "duration": 35}
    assert in_slot(plan, datetime(2026, 12, 12, 16, 3, tzinfo=UTC))
    assert not in_slot(plan, datetime(2026, 12, 12, 16, 25, tzinfo=UTC))


async def test_comparison_is_transient(app, admin, client, legacy, monkeypatch):
    from alcor_api.market_transport import Transport
    from alcor_api.market_yahoo_history import VERSION

    a, rev, _ = await configure(app, admin, client, legacy)
    fake = Synthetic()
    await tick(a, fake)
    a.clock = lambda: AT + timedelta(seconds=5)
    await tick(a, fake)
    assert await schedule(a) == 1
    assert await execute(a, await claim(a.db, uuid4(), kind="market.history"), fake) == "complete"
    info = {"market": "US", "code": "TEST", "source": rev, "year": 2026}
    assert (await legacy.post(URL + "/compare", json=info)).status_code == 409
    a.policies += (
        Policy("ref", "yahoo", VERSION, "reference", "b" * 64, admin, "test", ("bars.day",), ("US",), True),
    )
    cfg = await client.post("/api/market/sources", json={"request_id": str(uuid4()), "policy_id": "ref"})
    assert cfg.status_code == 200, cfg.text
    calls = []

    async def reference(self, policy, query, cursor):
        assert policy.source == "yahoo" and query.code == "TEST" and cursor is None
        calls.append(1)
        quotes = {"open": [3, 3], "high": [5, 5], "low": [1, 1], "close": [4, 4]}
        return json.dumps(
            {
                "chart": {
                    "error": None,
                    "result": [
                        {
                            "meta": {"symbol": "TEST", "instrumentType": "EQUITY", "currency": "USD"},
                            "timestamp": [
                                int(datetime(2026, 12, d, 15, tzinfo=UTC).timestamp()) for d in (9, 10)
                            ],
                            "indicators": {"quote": [quotes]},
                        }
                    ],
                }
            }
        ).encode(), "http_response_body"

    monkeypatch.setattr(Transport, "read", reference)
    assert (
        await legacy.post(URL + "/compare", json=info, headers={"x-alcor-expected-account": "other"})
    ).status_code == 403
    res = await legacy.post(URL + "/compare", json=info)
    assert res.status_code == 200, res.text
    assert calls == [1] and "no-store" in res.headers["cache-control"]
    assert res.json() == {
        "year": 2026,
        "through": "2026-12-11",
        "onlyLocal": ["2026-12-11"],
        "onlyYahoo": ["2026-12-10"],
    }
    async with a.db.connection() as conn:
        facts = await (
            await conn.execute("SELECT source_revision FROM market_facts WHERE owner_id=%s", (admin,))
        ).fetchall()
        assert len(facts) == 2 and all(str(r["source_revision"]) == rev for r in facts)
        assert (
            await (
                await conn.execute(
                    "SELECT count(*) AS n FROM market_source_pages WHERE owner_id=%s", (admin,)
                )
            ).fetchone()
        )["n"] == 1


async def test_directory_and_limits(app, admin, client, legacy, monkeypatch):
    from alcor_api import kline_directory

    a, _rev, payload = await configure(app, admin, client, legacy)
    payload.update(revision=1, expandCatalog=True, dailyLimit=0, requestId=str(uuid4()))
    assert (await legacy.post(URL, json=payload)).status_code == 200
    calls = []

    async def fetch(t, p, venue):
        calls.append(venue)
        return parse(venue, [["US.TEST", "样本", "500", "2003-01-03"], ["US.OTHER", "样本二", "501"]])

    monkeypatch.setattr(kline_directory, "fetch", fetch)
    fake = Synthetic()
    assert await tick(a, fake) == "waiting"
    data = (await legacy.get(URL)).json()
    assert calls == ["US"] and len(data["items"]) == 2 and not fake.calls
    assert data["directory"]["US"]["count"] == 2
    assert (await legacy.get(URL + "?search=test")).json()["items"][0]["listing_day"] == "2003-01-03"
    assert (await legacy.get(URL + "?search=other")).json()["items"][0]["name"] == "样本二"
    assert await schedule(a) == 0


async def test_new_year_calendar_is_local_to_plan(app, admin, client, legacy, monkeypatch):
    from alcor_api import kline_directory

    a, rev, _ = await configure(app, admin, client, legacy)
    fake = Synthetic()
    now = datetime(2027, 1, 5, 0, 40, tzinfo=UTC)
    a.clock = lambda: now
    assert await tick(a, fake) == "calendar_US"

    async def fetch(t, p, m, first, last):
        assert m == "US" and first < now.date() < last
        return [now.date() - timedelta(days=1)]

    monkeypatch.setattr(kline_directory, "trading_days", fetch)
    a.clock = lambda: now + timedelta(seconds=6)
    assert await tick(a, fake) == "calendar_HK"
    meta = (await legacy.get(URL)).json()
    assert meta["markets"][0]["end"] == "2027-01-04" and not meta["markets"][1]["end"]
    assert not fake.calls
    async with a.db.connection() as conn:
        assert not await sessions(conn, "US", now, "other", rev)


def test_unchanged_close_reuses_exact_receipt():
    end = AT.date() - timedelta(days=1)
    days = {end: AT - timedelta(hours=2)}
    single = [{"lo": end, "hi": end, "created_at": AT, "point_count": 1}]
    assert choose_interval(days, (end, end, None, 1, []), single, AT, deep=False) == (None, "current")
    assert choose_interval(days, (end, end, None, 1, []), [], AT, deep=False) == ((end, end), "close")


async def test_logged_in_shared_history_does_not_grant_collection(app, settings, admin, client, legacy):
    import httpx
    from alcor_api.cli import create_user

    a, rev, payload = await configure(app, admin, client, legacy)
    fake = Synthetic()
    await tick(a, fake)
    a.clock = lambda: AT + timedelta(seconds=5)
    await tick(a, fake)
    assert await schedule(a) == 1
    assert await execute(a, await claim(a.db, uuid4(), kind="market.history"), fake) == "complete"
    a.clock = lambda: AT + timedelta(seconds=15)
    await tick(a, fake)
    catalog_id = uuid4()
    async with a.db.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO asset_catalog_sources(id,actor_id,source_label,sha256,original_text,manifest,result) "
            "VALUES(%s,%s,'synthetic',%s,'{}','{}','{}')",
            (catalog_id, admin, "0" * 64),
        )
        await conn.execute(
            "INSERT INTO asset_catalog_entries(id,type,market,code,name,source_id,material_state) "
            "VALUES('stock:US:TEST','stock','US','TEST','合成证券',%s,'{}')",
            (catalog_id,),
        )
        await conn.execute("UPDATE kline_items SET name='TEST' WHERE market='US' AND code='TEST'")
    assert (await legacy.get(URL, params={"search": "合成证券"})).json()["items"][0]["name"] == "合成证券"
    await create_user(settings, "KlineReader", "Synthetic9Pass", role="user")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"origin": "http://testserver"},
    ) as peer:
        assert (await peer.get(URL)).status_code == 401
        query = {"source": rev, "market": "US", "code": "TEST"}
        assert (await peer.get(URL + "/series", params=query)).status_code == 401
        assert (
            await peer.post("/api/auth/login", json={"username": "KlineReader", "password": "Synthetic9Pass"})
        ).status_code == 200
        listing = (await peer.get(URL)).json()
        assert listing["owner"] != admin and listing["canManage"] is False
        assert listing["sourceRevision"] == rev
        assert not {"quota", "directory", "config", "markets", "lastRun", "issues"} & listing.keys()
        assert len(listing["items"]) == 1
        assert listing["items"][0]["name"] == "合成证券"
        shared_search = (await peer.get(URL, params={"search": "合成证券"})).json()
        assert shared_search["items"] == listing["items"]
        paged = (await peer.get(URL, params={"view": "securities", "search": "合成证券", "market": "US"})).json()
        assert paged["total"] == 1 and paged["items"][0]["name"] == "合成证券"
        assert (await peer.get(URL, params={"view": "archived"})).status_code == 403
        assert (await peer.get(URL, params={"view": "calendar", "month": "2026-12"})).status_code == 403
        (total,) = listing["totals"]
        assert set(total) == {"market", "stored", "bars", "bytes", "last_update"}
        assert total["stored"] == 1 and total["bytes"] > 0 and total["last_update"]
        assert not {"priority", "last_attempt", "state", "owner_id"} & listing["items"][0].keys()
        for period in ("day", "week", "month", "year"):
            q = {**query, "period": period}
            received = await peer.get(URL + "/series", params=q)
            assert received.status_code == 200, received.text
            public = received.json()
            assert public["bars"] == (await legacy.get(URL + "/series", params=q)).json()["bars"]
            assert public["item"]["name"] == "合成证券"
            assert "priority" not in public["item"] and "no-store" in received.headers["cache-control"]
        assert (await peer.post(URL, json=payload)).status_code == 403
        assert (await peer.post(URL + "/compare", json={**query, "year": 2026})).status_code == 403
        assert (await peer.get(URL + "/series", params={**query, "source": str(uuid4())})).status_code == 403
        assert (await peer.get(URL + "/series", params={**query, "code": "NOPE"})).status_code == 404
        assert len(fake.calls) == 1
        pause = {**payload, "revision": 1, "enabled": False, "requestId": str(uuid4())}
        assert (await legacy.post(URL, json=pause)).status_code == 200
        assert (await peer.get(URL + "/series", params=query)).status_code == 200
        await client.request("DELETE", "/api/market/sources/" + rev, json={"request_id": str(uuid4())})
        assert not (await peer.get(URL)).json()["items"]
        assert (await peer.get(URL + "/series", params=query)).status_code == 403


def test_adaptive_budget():
    from alcor_api.kline_archive import daily_budget

    plan = {"quota_at": AT, "quota_left": 160, "reserve": 20, "daily_limit": None}
    assert daily_budget(plan, 0) == 20
    assert daily_budget(dict(plan, quota_left=150), 10) == 20
    assert daily_budget(dict(plan, quota_left=19), 0) == 0
    assert daily_budget(dict(plan, quota_left=21), 0) == 1
    assert daily_budget(dict(plan, quota_left=90), 0) == 10
    assert daily_budget(dict(plan, quota_at=None), 0) is None
    assert daily_budget(dict(plan, daily_limit=3), 0) == 3


def test_listing_hint_never_overrides_actual_history():
    from datetime import date

    end = date(2026, 12, 11)
    hint = date(2015, 4, 1)
    days = {end: AT}
    window, reason = choose_interval(days, (end, end, end, 1, []), [], AT, deep=True, listing=hint)
    assert reason == "early" and window[0] == hint
    # The next page follows the first, instead of starting years before IPO.
    following, _ = choose_interval(
        days,
        (hint, end, end, 2, []),
        [{"lo": hint, "hi": window[1], "created_at": AT}],
        AT,
        deep=True,
        listing=hint,
    )
    assert following[0] == window[1] + timedelta(days=1)
    older, _ = choose_interval(
        days, (hint - timedelta(days=1), end, end, 2, []), [], AT, deep=True, listing=hint
    )
    assert older[0] == floor_day(end)


async def test_budget_changes_after_quota_refresh(app, admin, client, legacy):
    a, rev, _ = await configure(app, admin, client, legacy)
    fake = Synthetic()
    async with a.db.connection() as conn, conn.transaction():
        await conn.execute(
            """INSERT INTO kline_items(owner_id,source_revision,market,code,admitted_on,next_due)
          VALUES (%s,%s,'US','PREVIOUS',%s,%s)""",
            (admin, rev, AT.date(), AT + timedelta(days=1)),
        )
    fake.left = 26
    assert await tick(a, fake) == "check_quota"
    a.clock = lambda: AT + timedelta(seconds=4)
    assert await tick(a, fake) == "waiting"
    assert (await legacy.get(URL)).json()["quota"]["budget"] == 1
    assert await schedule(a) == 0
    fake.left = 160
    a.clock = lambda: AT + timedelta(minutes=3)
    assert await tick(a, fake) == "check_quota"
    a.clock = lambda: AT + timedelta(minutes=3, seconds=4)
    assert await tick(a, fake) == "running"
    assert await schedule(a) == 1
