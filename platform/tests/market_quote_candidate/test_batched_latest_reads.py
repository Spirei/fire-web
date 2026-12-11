"""Actual PG batch retrieval preserves each security and existing read boundaries."""
from dataclasses import asdict
from uuid import uuid4

from alcor_api.market_contract import Query,canonical
from alcor_api.market_worker import claim_batch,execute,schedule
from alcor_api.request_timing import TimedConnection
from market_latest_candidate.test_market_authority import demand
from market_quote_candidate.test_quote_reads import quoted,AT,body,hashes  # noqa: F401 -- shared isolated observed fixture


async def test_nineteen_securities_use_one_stream_and_fact_read_without_crossing_symbols(quoted,monkeypatch):
    client,app,authority,transport,revision,headers,original=quoted
    async def collect(policy,query,cursor):
        transport.calls+=1
        price=1000+int(query.code[3:])
        value={**original,'price':str(price),'prevClose':'1000','open':str(price),
               'high':str(price+1),'low':str(price-1),'name':query.code}
        return canonical({'query':asdict(query),'licenseRevision':policy.license_revision,
                          'facts':[value],'nextCursor':None}).encode(),'controlled_http_response_body'
    transport.read=collect
    for number in range(1,19):
        await demand(client,revision,query=Query('latest','US',f'SYN{number:02}'))
    await schedule(authority)
    tasks=await claim_batch(app.state.db,uuid4(),maximum=20)
    assert len(tasks)==18
    for task in tasks:assert await execute(authority,task,transport)=='observed'
    statements=[]; config_reads=[]; original_execute=TimedConnection.execute
    async def recorded(conn,query,params=None,**options):
        if isinstance(query, str) and query.lstrip().startswith('SELECT c.* FROM market_source_configs'):
            config_reads.append(query)
        if isinstance(query,str) and ('JOIN unnest' in query and 'market_streams' in query or 'COALESCE(trade.fact,latest.fact)' in query and 'market_facts' in query):
            statements.append(query)
        return await original_execute(conn,query,params,**options)
    monkeypatch.setattr(TimedConnection,'execute',recorded)
    requested=[{'id':'apple','market':'US','code':'AAPL'},
               *[{'id':str(n),'market':'US','code':f'SYN{n:02}'} for n in range(1,19)],
               {'id':'alias','market':'US','code':'AAPL'},
               {'id':'ambiguous','market':'US','code':'AAPL'},
               {'id':'ambiguous','market':'US','code':'SYN01'}]
    before=await hashes(app);calls=transport.calls
    response=await client.post('/api/market/quotes/read',json=body(*requested),headers=headers)
    assert response.status_code==200,response.text
    values=response.json()['quotes'];states=response.json()['quoteStates']
    assert len(values)==20 and values['apple']==values['alias']
    assert values['apple']['price']==120
    assert {n:values[str(n)]['price'] for n in range(1,19)}=={n:1000+n for n in range(1,19)}
    assert 'ambiguous' not in values and states['ambiguous']['state']=='ambiguous_request_id'
    assert len(statements)==2 and sum('JOIN unnest' in q for q in statements)==1
    assert not config_reads, 'Current source proof should arrive with the stream lookup'
    assert await hashes(app)==before and transport.calls==calls


async def test_quote_read_aborts_lock_only_transaction_after_validating_identity(quoted, monkeypatch):
    from alcor_api import market_quote_reads

    client, app, _, _, _, headers, original = quoted
    lock_identity = market_quote_reads.lock_read_identity
    transactions = []

    async def record_identity_lock(conn, who, **options):
        proof = await lock_identity(conn, who, **options)
        row = await (await conn.execute("SELECT pg_current_xact_id()::text AS id")).fetchone()
        transactions.append(row["id"])
        return proof

    monkeypatch.setattr(market_quote_reads, "lock_read_identity", record_identity_lock)
    response = await client.post("/api/market/quotes/read", json=body(), headers=headers)
    assert response.status_code == 200
    quote = response.json()["quotes"]["known"]
    assert quote["price"] == 120 and quote["time"] == original["at"]
    assert len(transactions) == 1
    async with app.state.db.connection() as conn:
        status = await (await conn.execute("SELECT pg_xact_status(%s::xid8) AS status", transactions)).fetchone()
    assert status["status"] == "aborted"


async def test_cached_fact_revalidates_same_time_correction_and_source_permission(quoted, monkeypatch):
    from psycopg.types.json import Jsonb
    from alcor_api.market_contract import digest

    client, app, _, _, revision, headers, _ = quoted
    full_reads = []
    original_execute = TimedConnection.execute

    async def recorded(conn, query, params=None, **options):
        if isinstance(query, str) and 'COALESCE(trade.fact,latest.fact)' in query:
            full_reads.append(tuple(params[2]))
        return await original_execute(conn, query, params, **options)

    monkeypatch.setattr(TimedConnection, 'execute', recorded)
    async def read():
        response = await client.post('/api/market/quotes/read', json=body(), headers=headers)
        assert response.status_code == 200, response.text
        return response.json()['quotes']

    assert (await read())['known']['price'] == 120
    assert (await read())['known']['price'] == 120
    assert full_reads == [(False,), (True,)]
    async with app.state.db.connection() as conn, conn.transaction():
        row = await (await conn.execute('SELECT * FROM market_facts WHERE source_revision=%s', (revision,))).fetchone()
        contents = {**row['contents'], 'price': '121'}
        await conn.execute("""INSERT INTO market_facts
            (owner_id,source_revision,series_fingerprint,stream_id,page_id,id,source_time,contents,fingerprint)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (row['owner_id'], revision, row['series_fingerprint'], row['stream_id'], row['page_id'],
             uuid4(), row['source_time'], Jsonb(contents), digest(contents)))
    assert (await read())['known']['price'] == 121
    assert full_reads == [(False,), (True,), (True,)]
    async with app.state.db.connection() as conn, conn.transaction():
        await conn.execute('INSERT INTO market_source_revocations(owner_id,revision,request_id) VALUES(%s,%s,%s)',
                           (row['owner_id'], revision, uuid4()))
    assert await read() == {}
    assert full_reads == [(False,), (True,), (True,)]


async def test_older_trade_backfill_supersedes_a_previously_read_minute_proxy(quoted):
    from datetime import timedelta
    from psycopg.types.json import Jsonb
    from alcor_api.market_contract import digest

    client, app, _, _, revision, headers, _ = quoted
    async with app.state.db.connection() as conn:
        base = await (await conn.execute('SELECT * FROM market_facts WHERE source_revision=%s', (revision,))).fetchone()

    async def add_fact(seconds, clock, price):
        at = base['source_time'] + timedelta(seconds=seconds)
        value = {**base['contents'], 'at': at.isoformat(), 'price': price, 'sourceTimestampAuthority': clock}
        async with app.state.db.connection() as conn, conn.transaction():
            await conn.execute("""INSERT INTO market_facts
                (owner_id,source_revision,series_fingerprint,stream_id,page_id,id,source_time,contents,fingerprint)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (base['owner_id'], revision, base['series_fingerprint'], base['stream_id'], base['page_id'],
                 uuid4(), at, Jsonb(value), digest(value)))

    async def price():
        response = await client.post('/api/market/quotes/read', json=body(), headers=headers)
        assert response.status_code == 200
        return response.json()['quotes']['known']['price']

    await add_fact(4, 'provider_real_time_minute_clock', '123')
    assert await price() == 123
    assert await price() == 123
    await add_fact(1, 'provider_individual_trade_clock', '121')
    assert await price() == 121
    await add_fact(2, 'provider_individual_trade_clock', '122')
    assert await price() == 122
