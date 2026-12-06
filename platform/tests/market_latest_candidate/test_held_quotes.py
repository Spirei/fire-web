from dataclasses import replace
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from alcor_api.market_calendar import Calendars
from alcor_api.market_worker import schedule, claim, execute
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
        rows = await (await conn.execute("SELECT query,d.revision FROM market_streams s JOIN market_demands d ON s.id=d.stream_id WHERE d.origin='portfolio.latest'")).fetchall()
        assert len(rows)==1 and rows[0]["revision"]==1
        assert rows[0]["query"]["session"]=="AFTER" and rows[0]["query"]["code"]=="AAPL"
    assert await schedule(authority)==1
    task = await claim(db,uuid4())
    assert task
    now[0]=ny("2026-12-04 20:00")
    assert await execute(authority,task,transport)=="authorization_revoked"
    await project(authority)
    assert await schedule(authority)==0
    now[0]=ny("2026-12-06 20:00")
    await project(authority)
    assert await schedule(authority)==1
    task = await claim(db,uuid4())
    async with db.connection() as conn:
        await conn.execute("UPDATE native_ledger_heads SET snapshot=%s WHERE owner_id=%s",(Jsonb({"positions":[]}),policy.owner_id))
    assert await execute(authority,task,transport)=="authorization_revoked"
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
