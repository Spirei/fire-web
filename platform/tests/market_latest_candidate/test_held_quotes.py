import json
from dataclasses import replace
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from alcor_api.market_calendar import Calendars
from alcor_api.market_contract import Query, futu_rows
from alcor_api.market_worker import schedule, claim, claim_batch, execute
from alcor_api.portfolio_latest import project, session
from market_latest_candidate.test_market_authority import market, market_settings  # noqa: F401


def ny(value):
    return datetime.fromisoformat(value).replace(tzinfo=ZoneInfo("America/New_York"))


def test_exchange_boundaries():
    day = {"status": "trading", "source_ids": ["exchange"]}
    for clock, expected in [("03:59","OVERNIGHT"),("04:00","PRE"),("09:30","REGULAR"),
                            ("16:00","AFTER"),("19:59","AFTER"),("20:00","OVERNIGHT")]:
        assert session("US", ny("2026-12-04 " + clock), day) == expected
    assert session("US", ny("2026-12-04 13:00"), dict(day,status="half_day",continuous_close="13:00")) == "AFTER"
    assert session("US", ny("2026-12-04 13:00"), dict(day,status="holiday")) is None
    assert session("US", ny("2026-12-04 13:00"), None) is None


async def test_worker_without_client_deduplicates_rechecks_and_freezes(market):
    client, app, authority, transport, _ = market
    db = app.state.db
    await Calendars(db).ensure_builtin()
    now = [ny("2026-12-04 19:59")]
    authority.clock = lambda: now[0]
    policy = replace(authority.policies[0], id="held-test", source="futu",source_version="futu-sdk-records-v1")
    authority.policies += (policy,)
    response = await client.post("/api/market/sources",json={"request_id":str(uuid4()),"policy_id":policy.id})
    assert response.status_code == 200, response.text
    pos = {"market":"US","code":"AAPL","quantity":2}
    async with db.connection() as conn:
        await conn.execute("INSERT INTO native_ledger_heads(owner_id,revision,snapshot) VALUES(%s,1,%s)",
                           (policy.owner_id,Jsonb({"positions":[pos,pos,dict(pos,code="MSFT",quantity=0)]})))
    await project(authority)
    await project(authority)
    async with db.connection() as conn:
        rows = await (await conn.execute("SELECT query,d.revision FROM market_streams s JOIN market_demands d ON s.id=d.stream_id WHERE d.principal='portfolio.latest'")).fetchall()
        assert len(rows)==1 and rows[0]["revision"]==1
        assert rows[0]["query"]["session"]=="AFTER" and rows[0]["query"]["code"]=="AAPL"
        # This case exercises live authorization. Treat the prior regular
        # checkpoint as complete; closed-window work has its own test below.
        await conn.execute("UPDATE market_demands SET revoked_at=clock_timestamp() WHERE principal LIKE 'portfolio.final:%'")
    assert await schedule(authority)==1
    task = await claim(db,uuid4())
    assert task
    now[0]=ny("2026-12-04 20:00")
    assert await execute(authority,task,transport)=="authorization_revoked"
    await project(authority)
    assert await schedule(authority)==0
    now[0]=ny("2026-12-06 20:00")
    async with db.connection() as conn:
        await conn.execute("UPDATE market_demands SET revoked_at=clock_timestamp() WHERE principal LIKE 'portfolio.final:%'")
    await project(authority)
    assert await schedule(authority)==2
    tasks = await claim_batch(db, uuid4())
    assert len(tasks)==2
    async with db.connection() as conn:
        await conn.execute("UPDATE native_ledger_heads SET snapshot=%s WHERE owner_id=%s",(Jsonb({"positions":[]}),policy.owner_id))
    for task in tasks:
        assert await execute(authority, task, transport)=="authorization_revoked"
    assert transport.calls==0


def test_weekend_tencent_second_does_not_hide_friday_after():
    from alcor_api.market_quote_reads import weekend_pairs

    def row(source, time, session):
        return ({"source_revision":source,"source_time":ny(time)},None,
                {"source":source,"session":session,"requestedSession":session,"price":17,"time":time,
                 "sourceTimestampAuthority":"provider_real_time_minute_clock"},None)

    friday = ny("2026-12-04 16:00").date()
    close = row("futu","2026-12-04 16:00","REGULAR")
    other = row("tencent","2026-12-04 16:00:01","UNKNOWN")
    after = row("futu","2026-12-04 19:59","AFTER")
    regular = [close,other]
    assert weekend_pairs(regular,regular+[after],friday,set()) == [close]
    assert weekend_pairs(regular,[after],friday,{"futu"}) == regular
    assert weekend_pairs(regular,[row("futu","2026-12-03 19:59","AFTER")],friday,set()) == regular
    assert weekend_pairs([other],[after],friday,set()) == [other]


def recorded_tail(*, tick_time="2026-12-04 19:58:15.430", include_trade=True):
    return {
        "records": [{"code": "US.AAPL", "name": "Fixture", "update_time": "2026-12-04 16:00:00",
                     "last_price": 4, "prev_close_price": 4.5}],
        "tradeTicks": [{"code": "US.AAPL", "time": tick_time, "sequence": 1205,
                        "price": 3.8, "type": "ODD_LOT"}] if include_trade else [],
        "realTimeRecords": [{"code": "US.AAPL", "time": "2026-12-04 19:59:00",
                             "is_blank": False, "cur_price": 3.7666, "last_close": 4}],
    }


def test_last_trade_uses_own_clock_and_sequence_before_a_later_minute_proxy():
    data = recorded_tail()
    data["tradeTicks"].extend([
        dict(data["tradeTicks"][0], sequence=1204, price=3.7),
        dict(data["tradeTicks"][0], time="2026-12-04 20:00:00", price=11),
        dict(data["tradeTicks"][0], code="US.MSFT", time="2026-12-04 19:59:59", price=42),
    ])
    query = Query("latest", "US", "AAPL", session="AFTER")
    facts, issues = futu_rows(data, query, observed_at=ny("2026-12-04 20:00:04"))
    assert not issues and len(facts) == 1
    assert facts[0]["at"] == "2026-12-05T00:58:15.430000+00:00"
    assert facts[0]["price"] == "3.8" and facts[0]["tradeSequence"] == 1205
    assert facts[0]["sourceTimestampAuthority"] == "provider_individual_trade_clock"
    assert facts[0]["regularSession"]["price"] == "4"


async def test_weekend_restart_archives_the_closed_window_once_without_clients(market):
    client, app, authority, _, _ = market
    db = app.state.db
    await Calendars(db).ensure_builtin()
    authority.clock = lambda: ny("2026-12-05 10:00")
    policy = replace(authority.policies[0], id="final-futu", source="futu", source_version="futu-sdk-records-v1")
    authority.policies = (policy,)
    assert (await client.post("/api/market/sources", json={
        "request_id": str(uuid4()), "policy_id": policy.id,
    })).status_code == 200
    async with db.connection() as conn:
        await conn.execute("INSERT INTO native_ledger_heads(owner_id,revision,snapshot) VALUES(%s,1,%s)",
                           (policy.owner_id, Jsonb({"positions":[{"market":"US","code":"AAPL","quantity":2}]})))

    class Source:
        fixture = True
        data = recorded_tail(include_trade=False)

        async def read(self, _policy, query, _cursor):
            assert query.session == "AFTER"
            return json.dumps(self.data).encode(), "sdk_json_representation_not_wire_bytes"

    source = Source()
    await project(authority)
    assert await schedule(authority) == 1
    task = await claim(db, uuid4())
    assert await execute(authority, task, source) == "source_outcome_unknown"
    async with db.connection() as conn:
        assert not await (await conn.execute("SELECT 1 FROM market_facts")).fetchone()
        active = await (await conn.execute("SELECT principal,revoked_at FROM market_demands")).fetchall()
        assert active == [{"principal":"portfolio.final:2026-12-04","revoked_at":None}]
        await conn.execute("UPDATE market_demands SET expires_at=clock_timestamp()-interval '2 minutes'")
    source.data = recorded_tail()
    await project(authority)
    assert await schedule(authority) == 1
    task = await claim(db, uuid4())
    assert await execute(authority, task, source) == "observed"
    await project(authority)
    async with db.connection() as conn:
        row = await (await conn.execute("SELECT source_time, contents FROM market_facts")).fetchone()
        assert row["source_time"] == ny("2026-12-04 19:58:15.430")
        assert row["contents"]["price"] == "3.8"
        recorded = await (await conn.execute("SELECT revision, revoked_at FROM market_demands")).fetchone()
        assert recorded["revision"] == 2 and recorded["revoked_at"] is not None
        assert (await (await conn.execute("SELECT count(*) AS n FROM market_source_pages")).fetchone())["n"] == 2
    assert await schedule(authority) == 0


async def test_app_reads_archived_trade_instead_of_later_minute_proxy(market):
    from alcor_api.native_app_auth import issue_grant

    client, app, authority, _, _ = market
    db = app.state.db
    await Calendars(db).ensure_builtin()
    now = [ny("2026-12-04 19:59:20")]
    authority.clock = lambda: now[0]
    policy = replace(authority.policies[0], id="app-futu", source="futu", source_version="futu-sdk-records-v1")
    authority.policies = (policy,)
    assert (await client.post("/api/market/sources", json={
        "request_id": str(uuid4()), "policy_id": policy.id,
    })).status_code == 200
    async with db.connection() as conn:
        await conn.execute("INSERT INTO native_ledger_heads(owner_id,revision,snapshot) VALUES(%s,1,%s)",
                           (policy.owner_id, Jsonb({"positions":[{"market":"US","code":"AAPL","quantity":2}]})))
        user = await (await conn.execute("SELECT * FROM users WHERE id=%s", (policy.owner_id,))).fetchone()
        grant = await issue_grant(conn, user, "portfolio.read", "Closed window regression")

    class Source:
        fixture = True
        after = recorded_tail(include_trade=False)

        async def read(self, _policy, query, _cursor):
            data = self.after if query.session == "AFTER" else {"records": recorded_tail()["records"]}
            return json.dumps(data).encode(), "sdk_json_representation_not_wire_bytes"

    source = Source()
    await project(authority)
    assert await schedule(authority) == 2
    tasks = await claim_batch(db, uuid4())
    assert len(tasks) == 2
    for task in tasks:
        assert await execute(authority, task, source) == "observed"
    now[0] = ny("2026-12-04 20:00:05")
    source.after = recorded_tail(tick_time="2026-12-04 19:58:10")
    await project(authority)
    await schedule(authority)
    task = await claim(db, uuid4())
    assert await execute(authority, task, source) == "observed"
    async with db.connection() as conn:
        last = await (await conn.execute("""
            SELECT d.revoked_at FROM market_demands d JOIN market_streams s ON s.id=d.stream_id
            WHERE d.principal='portfolio.final:2026-12-04' AND s.query->>'session'='AFTER'
        """)).fetchone()
        assert last["revoked_at"] is None
        await conn.execute("UPDATE market_streams SET next_due=clock_timestamp() WHERE query->>'session'='AFTER'")
    now[0] = ny("2026-12-04 20:00:35")
    source.after = recorded_tail()
    task = await claim(db, uuid4())
    assert await execute(authority, task, source) == "observed"

    now[0] = ny("2026-12-05 09:00")
    request = {"items": [{"id":"fixture","market":"US","code":"AAPL"}],
               "includeHistoricalExtended":True,"includeMarketCap":False,"session":"REGULAR"}
    headers = {"authorization":"Bearer "+grant["access_token"]}
    for path in ("/api/v1/quotes", "/api/v2/quotes", "/api/app/quotes"):
        response = await client.post(path, json=request, headers=headers)
        assert response.status_code == 200, response.text
        envelope = response.json()
        quote = envelope.get("data", envelope)["quotes"]["fixture"]
        assert quote["price"] == 4
        after = quote["historicalExtended"]
        assert after["price"] == 3.8 and after["time"] == "2026-12-05T00:58:15.430000+00:00"
        assert after["displayStale"] is True
