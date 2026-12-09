"""Lease maintenance on real isolated PostgreSQL."""
import asyncio
from uuid import uuid4

from alcor_api import market_runtime
from alcor_api.market_contract import Query
from alcor_api.market_worker import claim_batch, renew_latest_leases, schedule

from .test_batch_leases import schedule_114_quotes
from .test_market_authority import demand, market, market_settings, read  # noqa: F401


async def test_only_live_owned_claims_renew_without_resetting_attempts(market):
    client, _, authority, _, revision = market
    db = authority.db
    worker = uuid4()
    for symbol in ('AA', 'BB', 'CC', 'DD', 'EE'):
        await demand(client, revision, Query('latest', 'US', symbol))
    await schedule(authority)
    tasks = await claim_batch(db, worker, kind='market.latest', maximum=5)
    live, expired, reassigned, newer, cancelled = tasks
    async with db.connection() as conn:
        await conn.execute("UPDATE tasks SET lease_until=now()+interval '15 seconds'")
        await conn.execute("UPDATE tasks SET attempts=3,lease_until=now()-interval '1 second' WHERE id=%s", (expired['id'],))
        await conn.execute("UPDATE tasks SET lease_owner=%s WHERE id=%s", (uuid4(), reassigned['id']))
        await conn.execute("UPDATE tasks SET lease_version=lease_version+1 WHERE id=%s", (newer['id'],))
        await conn.execute("UPDATE tasks SET status='cancel_requested' WHERE id=%s", (cancelled['id'],))
        before = {r['id']: r for r in await (await conn.execute("SELECT * FROM tasks")).fetchall()}
    await renew_latest_leases(db, worker, tasks)
    async with db.connection() as conn:
        after = {r['id']: r for r in await (await conn.execute("SELECT * FROM tasks")).fetchall()}
    for task_id, row in after.items():
        if task_id == live['id']:
            assert row['lease_until'] > before[task_id]['lease_until']
            assert dict(before[task_id], lease_until=row['lease_until']) == row
        else:
            assert before[task_id] == row
    assert await claim_batch(db, uuid4(), kind='market.latest') == []


async def test_live_batch_renews_during_provider_read_and_commits_once(market, monkeypatch):
    client, _, authority, transport, revision = market
    await demand(client, revision)
    renewed = asyncio.Event()
    renew = market_runtime.renew_latest_leases

    async def observed_renew(db, worker, tasks):
        await renew(db, worker, tasks)
        async with db.connection() as conn:
            row = await (await conn.execute("SELECT lease_until FROM tasks WHERE id=%s", (tasks[0]['id'],))).fetchone()
        assert row['lease_until'] > tasks[0]['lease_until']
        renewed.set()

    monkeypatch.setattr(market_runtime, 'renew_latest_leases', observed_renew)
    transport.hook = renewed.wait
    async with asyncio.timeout(25):
        assert await market_runtime.batch_cycle(authority, transport, uuid4(), allow_history=False)
    assert transport.calls == 1
    assert len((await read(client, revision)).json()['facts']) == 1
    async with authority.db.connection() as conn:
        row = await (await conn.execute("SELECT status,attempts FROM tasks")).fetchone()
        assert row == {'status': 'queued', 'attempts': 0}
        assert (await (await conn.execute("SELECT count(*) AS n FROM market_source_pages")).fetchone())['n'] == 1


async def test_backlogged_owner_publishes_114_distinct_quotes_in_bounded_batches(market):
    client, _, authority, transport, revision = market
    await schedule_114_quotes(client, authority, revision)
    for _ in range(6):
        assert await market_runtime.batch_cycle(authority, transport, uuid4(), allow_history=False)
    async with authority.db.connection() as conn:
        jobs = await (await conn.execute(
            "SELECT count(*) AS total, count(*) FILTER (WHERE page_count>0) AS observed FROM market_data_jobs"
        )).fetchone()
        assert jobs == {'total': 114, 'observed': 114}
        assert (await (await conn.execute(
            "SELECT count(*) AS n FROM tasks WHERE status='failed' OR attempts>0"
        )).fetchone())['n'] == 0
