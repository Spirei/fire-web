"""Legacy Web session intent and source-aware reads without invented old writes."""

import asyncio
import hashlib
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from request_telemetry_tables import REQUEST_TELEMETRY_TABLES
from alcor_api.backups import tables_and_hashes
from alcor_api.legacy_identity import WEB_COOKIE
from alcor_api.market_alert_reader import project_alert_demands
from market_latest_candidate.test_market_alerts import attach
from market_subscription_candidate.test_subscriptions import items, native
from price_alerts_candidate.test_price_alerts import upsert

HERE=Path(__file__).parent


async def old_web(client):
    response=await client.post('/api/auth/login',json={'username':'MarketReader','password':'Synthetic9Pass'})
    assert response.status_code==200,response.text
    return client.cookies.get(WEB_COOKIE)


def legacy(app,token):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver',cookies={WEB_COOKIE:token},headers={'origin':'http://testserver'})


async def write(client,*,body=None,method='POST',uid=None,headers=None):
    uid=uid or str(uuid4())
    return await client.request(method,'/api/market/subscriptions',json=body or items(),headers={'x-alcor-request-id':uid,**(headers or {})})


async def hashes(app):
    async with app.state.db.connection() as conn,conn.transaction():
        observed = await tables_and_hashes(conn)
    # Request quotas and the independent recorder are not collection, renewal or business writes.
    telemetry = REQUEST_TELEMETRY_TABLES | {"auth_rate_limits"}
    return {name:value for name,value in observed.items() if name not in telemetry}


async def test_old_cookie_uses_same_UUID_subscriptions_and_receipts_all_GETs_are_pure(market):
    client,app,_authority,transport,_revision=market;token=await old_web(client)
    async with legacy(app,token) as old:
        uid=str(uuid4());accepted=await write(old,uid=uid)
        assert accepted.status_code==200,accepted.text
        assert accepted.json()['requestId']==uid and accepted.json()['subscriptions'][0]['code']=='AAPL'
        before=await hashes(app)
        for path in ['/api/market/operations/'+uid,'/api/market/subscriptions']:
            response=await old.get(path);assert response.status_code==200,response.text
            assert response.headers['cache-control']=='no-store'
        assert await hashes(app)==before and transport.calls==0
        replay=await write(old,uid=uid)
        assert replay.json()==accepted.json() and replay.headers['x-alcor-operation-replay']=='true'
        removed=await write(old,method='DELETE',body={'all':True})
        assert removed.status_code==200 and removed.json()['subscriptions']==[]
        assert (await old.get('/api/market/operations/'+uid)).json()==accepted.json()


async def test_old_cookie_strict_origin_UUID_auth_precedence_and_expiry_withdraw_context(market):
    client,app,_authority,transport,_revision=market;token=await old_web(client)
    async with legacy(app,token) as old:
        for headers in [{'origin':'http://untrusted.invalid'},{'authorization':'Bearer invalid'}]:
            denied=await write(old,headers=headers)
            assert denied.status_code in (401,403) and denied.headers['x-alcor-retire-context']=='true'
        no_uuid=await old.post('/api/market/subscriptions',json=items())
        assert no_uuid.status_code==400
        old.headers.pop('origin')
        denied=await write(old);assert denied.status_code==403
        old.headers['origin']='http://testserver'
        uid=str(uuid4());assert (await write(old,uid=uid)).status_code==200
        async with app.state.db.connection() as conn:await conn.execute("UPDATE sessions SET expires_at=clock_timestamp()-interval '1 second' WHERE client_id='legacy-web'")
        for path in ['/api/market/subscriptions','/api/market/operations/'+uid]:
            denied=await old.get(path)
            assert denied.status_code==401 and denied.headers['x-alcor-retire-context']=='true'
    assert transport.calls==0


async def test_native_cannot_get_admin_shared_view_and_role_changes_block_late_old_cookie_writes(market):
    client,app,_authority,transport,_revision=market
    headers,_=await native(app,'portfolio.read')
    denied=await client.get('/api/market/pool?scope=shared',headers=headers)
    assert denied.status_code==404
    token=await old_web(client)
    async with legacy(app,token) as old:
        async def chunks():
            async with app.state.db.connection() as conn:await conn.execute("UPDATE users SET role='user' WHERE username='MarketReader'")
            yield json.dumps(items()).encode()
        denied=await old.post('/api/market/subscriptions',content=chunks(),headers={'x-alcor-request-id':str(uuid4()),'content-type':'application/json'})
        assert denied.status_code==403 and denied.headers['x-alcor-retire-context']=='true'
        denied=await old.get('/api/market/pool?scope=shared');assert denied.status_code==404
        async with app.state.db.connection() as conn:assert (await (await conn.execute('SELECT count(*) AS n FROM market_demands')).fetchone())['n']==0
    assert transport.calls==0
