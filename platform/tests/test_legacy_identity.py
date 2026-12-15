import asyncio
import time
import copy
import hashlib
from datetime import datetime, timedelta, timezone
import httpx
import pytest
from psycopg.conninfo import conninfo_to_dict
from alcor_api.identity_import import import_trial_snapshot
from alcor_api.native_identity import totp_code
from alcor_api.native_app_auth import REFRESH_ATTEMPT_HEADER, issue_grant
from alcor_api.security import digest
from test_identity_import import snapshot

async def test_trial_copy_preserves_existing_web_session_without_mutating_source(db,settings,client):
    data,_=snapshot()
    raw_session='a'*64
    now=datetime.now(timezone.utc)
    data['sessions']=[{'token_hash':hashlib.sha256(raw_session.encode()).hexdigest(),
        'user_id':'source-user-001','created_at':now.isoformat(),
        'expires_at':(now+timedelta(days=6)).isoformat(),'auth_method':'totp'}]
    original=copy.deepcopy(data)
    await import_trial_snapshot(db,data,source_key=b'SyntheticIdentityKey9',expected_database=conninfo_to_dict(settings.database_url.get_secret_value())['dbname'])
    client.cookies.set('fire_session',raw_session)
    response=await client.get('/api/auth/me')
    assert response.status_code==200,response.text
    assert response.json()['user']['id']=='source-user-001'
    assert (await client.get('/api/session')).status_code==401
    await client.post('/api/auth/logout')
    assert (await client.get('/api/auth/me')).status_code==401
    assert data==original
    # Logout revoked only the trial database row; source snapshot stays intact.
    assert data['sessions'][0]['token_hash']==hashlib.sha256(raw_session.encode()).hexdigest()

async def prepare(db,settings):
    data,_=snapshot()
    await import_trial_snapshot(db,data,source_key=b'SyntheticIdentityKey9',expected_database=conninfo_to_dict(settings.database_url.get_secret_value())['dbname'])
    return data

async def test_legacy_web_login_remains_native_and_uses_original_cookie_protocol(db,settings,client):
    await prepare(db,settings)
    response=await client.post('/api/auth/login',json={'username':'sourceadmin','password':'SyntheticSource9'})
    assert response.status_code==200,response.text
    assert response.json()['requires2fa'] and len(response.json()['ticket'])==48
    assert 'fire_session' not in client.cookies
    result=await client.post('/api/auth/login/totp',json={'ticket':response.json()['ticket'],'code':'ABCD-1234-5678-90EF'})
    assert result.status_code==200,result.text
    assert result.json()['user']['id']=='source-user-001'
    assert 'fire_session' in client.cookies and 'alcor_session' not in client.cookies
    me=await client.get('/api/auth/me');assert me.json()['user']['id']=='source-user-001'
    assert (await client.get('/api/session')).status_code==401
    assert (await client.get('/api/v2/auth/me')).status_code==401
    await client.post('/api/auth/logout')
    assert (await client.get('/api/auth/me')).status_code==401

async def test_native_v2_login_has_no_cookie_coupling_and_tokens_rotate_without_replay(db,settings,client,app):
    await prepare(db,settings)
    discovered=await client.get('/api/v2/auth/config')
    assert discovered.status_code==200 and discovered.json()['data']['native_login']['login_path']=='/api/v2/auth/login'
    assert discovered.headers['x-alcor-api-version']=='2'
    contract=discovered.json()['data']['records_contract']
    assert contract['supported'] is True and contract['version']==1
    assert contract['records_path']=='/api/v2/records'
    assert contract['record_path']=='/api/v2/records/{id}'
    assert contract['operation_path']=='/api/v2/records/operations/{requestId}'
    assert contract['search_path']=='/api/v2/search'
    assert contract['read_scope']=='portfolio.read' and contract['write_scope']=='portfolio.write'
    assert contract['idempotency']=='reject-duplicate-query-original' and contract['automatic_mutation_replay'] is False
    assert discovered.json()['data']['chart_series']=={'version':1,'path':'/api/v2/chart-series','markets':['US','HK','CN']}
    response=await client.post('/api/v2/auth/login',json={'client_id':'fire-ios','username':'SourceAdmin','password':'SyntheticSource9','device_name':'QA iOS'})
    assert response.status_code==200,response.text
    challenge=response.json()['data'];assert challenge['status']=='requires_2fa' and challenge['purpose']=='login'
    assert not client.cookies
    result=await client.post('/api/v2/auth/login/totp',json={'client_id':'fire-ios','challenge_token':challenge['challenge_token'],'code':'ABCD-1234-5678-90EF'})
    assert result.status_code==200,result.text
    pair=result.json()['data'];assert pair['status']=='authenticated' and pair['apiVersion']==2 and pair['user']['id']=='source-user-001'
    assert pair['user']['role']=='user' and pair['scope']=='portfolio.read portfolio.write'
    assert not client.cookies
    headers={'authorization':'Bearer '+pair['access_token']}
    assert (await client.get('/api/v2/auth/me',headers=headers)).json()['data']['id']=='source-user-001'
    assert (await client.get('/api/meta',headers=headers)).status_code==200
    assert (await client.get('/api/users',headers=headers)).status_code==401
    rotated=await client.post('/api/v2/auth/token',data={'grant_type':'refresh_token','client_id':'fire-ios','refresh_token':pair['refresh_token']})
    assert rotated.status_code==200,rotated.text
    next_pair=rotated.json()['data']
    assert next_pair['grant_id']==pair['grant_id'] and next_pair['access_token']!=pair['access_token']
    replay=await client.post('/api/v2/auth/token',data={'grant_type':'refresh_token','client_id':'fire-ios','refresh_token':pair['refresh_token']})
    assert replay.status_code==401
    assert (await client.get('/api/v2/auth/me',headers={'authorization':'Bearer '+next_pair['access_token']})).status_code==401

async def test_native_refresh_recovers_lost_response_without_weakening_reuse_detection(db,settings,client):
    await prepare(db, settings)
    async with db.connection() as conn, conn.transaction():
        user = await (await conn.execute("SELECT * FROM users WHERE id='source-user-001'")).fetchone()
        original = await issue_grant(conn, user, 'portfolio.read portfolio.write', 'QA iOS')

    async def rotate(pair, proof):
        return await client.post('/api/app/auth/token', headers={REFRESH_ATTEMPT_HEADER: proof}, json={
            'grant_type': 'refresh_token', 'client_id': 'fire-ios', 'refresh_token': pair['refresh_token'],
        })

    attempt = 'a' * 43
    responses = await asyncio.gather(rotate(original, attempt), rotate(original, attempt))
    assert [r.status_code for r in responses] == [200, 200]
    issued, recovered = (r.json()['data'] for r in responses)
    assert recovered['access_token'] == issued['access_token']
    assert recovered['refresh_token'] == issued['refresh_token']
    assert recovered['grant_id'] == original['grant_id']
    assert 0 < recovered['expires_in'] <= 900
    assert responses[0].headers['cache-control'] == 'no-store'

    async with db.connection() as conn, conn.transaction():
        await conn.execute('UPDATE identity_app_access_tokens SET expires_at=clock_timestamp() WHERE token_hash=%s',
                           (digest(issued['access_token']),))
    after_restart = await rotate(original, attempt)
    assert after_restart.status_code == 200
    assert after_restart.json()['data']['refresh_token'] == issued['refresh_token']
    assert after_restart.json()['data']['expires_in'] == 0

    next_response = await rotate(after_restart.json()['data'], 'b' * 43)
    assert next_response.status_code == 200
    next_pair = next_response.json()['data']
    headers = {'authorization': 'Bearer ' + next_pair['access_token']}
    assert (await rotate(original, attempt)).status_code == 401
    assert (await client.get('/api/app/auth/me', headers=headers)).status_code == 200

    assert (await rotate(issued, 'c' * 43)).status_code == 401
    assert (await client.get('/api/app/auth/me', headers=headers)).status_code == 401
    assert (await rotate(issued, 'b' * 43)).status_code == 401


async def test_native_grant_renews_for_90_idle_days_with_a_180_day_limit(db,settings,client):
    await prepare(db, settings)
    async with db.connection() as conn, conn.transaction():
        user = await (await conn.execute("SELECT * FROM users WHERE id='source-user-001'")).fetchone()
        pair = await issue_grant(conn, user, 'portfolio.read portfolio.write', 'QA iOS')
        grant_id = pair['grant_id']
        lifetime = await (await conn.execute('SELECT expires_at-created_at AS lifetime FROM identity_app_grants WHERE id=%s',
                                             (grant_id,))).fetchone()
        assert lifetime['lifetime'] == timedelta(days=90)
        await conn.execute("UPDATE identity_app_grants SET created_at=clock_timestamp()-interval '100 days' WHERE id=%s",
                           (grant_id,))

    async def rotate(refresh):
        return await client.post('/api/v2/auth/token', json={
            'grant_type': 'refresh_token', 'client_id': 'fire-ios', 'refresh_token': refresh,
        })

    result = await rotate(pair['refresh_token'])
    assert result.status_code == 200, result.text
    next_pair = result.json()['data']
    async with db.connection() as conn, conn.transaction():
        lifetime = await (await conn.execute('SELECT expires_at-created_at AS lifetime FROM identity_app_grants WHERE id=%s',
                                             (grant_id,))).fetchone()
        assert lifetime['lifetime'] == timedelta(days=180)
        await conn.execute("UPDATE identity_app_grants SET created_at=clock_timestamp()-interval '180 days' WHERE id=%s",
                           (grant_id,))
    assert (await rotate(next_pair['refresh_token'])).status_code == 401
    assert (await client.get('/api/v2/auth/me', headers={'authorization': 'Bearer ' + next_pair['access_token']})).status_code == 401


async def test_legacy_v1_ticket_and_bearer_shape_do_not_become_v2_cookie_fallback(db,settings,client):
    await prepare(db,settings)
    first=await client.post('/api/v1/auth/login',json={'username':'SourceAdmin','password':'SyntheticSource9'})
    assert first.status_code==200,first.text
    ticket=first.json()['data']['ticket'];assert len(ticket)==48
    result=await client.post('/api/v1/auth/login/totp',json={'ticket':ticket,'code':'ABCD-1234-5678-90EF'})
    assert result.status_code==200,result.text
    token=result.json()['data']['token'];assert len(token)==64
    assert (await client.get('/api/v1/auth/me',headers={'authorization':'Bearer '+token})).status_code==200
    assert (await client.get('/api/v2/auth/me',headers={'authorization':'Bearer '+token})).status_code==401
    assert (await client.post('/api/v2/auth/login',json={'client_id':'wrong-client','username':'SourceAdmin','password':'SyntheticSource9'})).status_code==400

async def test_native_login_and_factor_can_complete_during_account_read(db, settings, client):
    fixture = await prepare(db, settings)
    async with db.connection() as reader, reader.transaction():
        await reader.execute("SELECT id FROM users WHERE id=%s FOR SHARE", ('source-user-001',))
        login = await client.post('/api/app/auth/login', json={
            'client_id': 'fire-ios', 'username': 'SourceAdmin', 'password': 'SyntheticSource9',
        })
        assert login.status_code == 200, login.text
        factor = await client.post('/api/app/auth/login/totp', json={
            'client_id': 'fire-ios', 'challenge_token': login.json()['data']['challenge_token'],
            'code': totp_code(fixture['users'][0]['totp_secret'], int(time.time())),
        })
        assert factor.status_code == 200, factor.text
        assert factor.json()['data']['status'] == 'authenticated'

    token = factor.json()['data']['access_token']
    profile = await client.get('/api/app/auth/me', headers={'authorization': 'Bearer ' + token})
    assert profile.status_code == 200
    assert profile.json()['data']['id'] == fixture['users'][0]['id']


async def test_app_refresh_during_unrelated_account_read(client, db, admin):
    from test_legacy_devices import grant
    pair = await grant(db, admin, 'portfolio.read')
    async with db.connection() as reader, reader.transaction():
        await reader.execute('SELECT id FROM users WHERE id=%s FOR SHARE', (admin,))
        response = await client.post('/api/app/auth/token', json={
            'client_id': 'fire-ios', 'grant_type': 'refresh_token', 'refresh_token': pair['refresh_token'],
        })
        assert response.status_code == 200, response.text
        assert response.json()['data']['grant_id'] == pair['grant_id']
