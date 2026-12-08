import asyncio
import base64
import hmac
import secrets

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from alcor_api.app_api import APP_PREFIX
from alcor_api.cli import create_user
from alcor_api.native_app_auth import BASE_SCOPE
from alcor_api.security import digest
from test_app_connection_protocol import protocol


PATH = '/api/v2/auth/qr-login'
PROOF = '/api/v2/auth/device-proof'
APP_QR = APP_PREFIX + '/auth/qr-login'
APP_PROOF = APP_PREFIX + '/auth/device-proof'


def encoded(value):
    return base64.urlsafe_b64encode(value).decode().rstrip('=')


def public_key(key):
    return encoded(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))


def signed(key, *fields):
    return encoded(key.sign('\n'.join(fields).encode(), ec.ECDSA(hashes.SHA256())))


def bearer(result):
    return {'authorization': 'Bearer ' + result['access_token']}


async def connect(client, key=None, username='AdminOne', *, prefix='/api/v2', camera=None):
    body = {'client_id': 'fire-ios', 'username': username, 'password': 'Synthetic9Pass'}
    if key is not None:
        body['approval_key'] = public_key(key)
    if camera is not None:
        body['qr_approval_key'] = public_key(camera)
    response = await client.post(prefix + '/auth/login', json=body)
    assert response.status_code == 200, response.text
    return response.json()['data']


async def request(client, action, *, headers=None, path=PATH, **fields):
    return await client.post(path, json={'client_id': 'fire-ios', 'action': action, **fields}, headers=headers)


async def start(client, *, account='adminone', path=PATH):
    verifier, code = secrets.token_hex(32), f'{secrets.randbelow(1_000_000):06d}'
    target_key = ec.generate_private_key(ec.SECP256R1())
    response = await request(client, 'start', path=path, verifier=verifier, device='iphone',
                             approval_key=public_key(target_key), **({} if account is None else {'account': account}))
    assert response.status_code == 200, response.text
    protocol(response, 2)
    pending = response.json()['data']
    assert set(pending) == {'status', 'ticket', 'expires_in'}
    assert pending['status'] == 'pending' and pending['expires_in'] == 120
    return {'ticket': pending['ticket'], 'verifier': verifier}, code, target_key


async def approve(client, target, code, key, source, headers=None, *, path=PATH):
    fields = {'ticket': target['ticket'], 'code_hash': digest('alcor-qr-code-v3\n' + target['ticket'] + '\n' + code)}
    return await request(client, 'approve', path=path, **fields, headers=bearer(source) if headers is None else headers,
                         signature=signed(key, 'alcor-qr-approve-v3', source['grant_id'], fields['ticket'], fields['code_hash']))


async def permission_proof(client, key, headers, operation, value, path=PROOF):
    response = await client.post(path, json={'client_id': 'fire-ios', 'operation': operation, 'value': value}, headers=headers)
    assert response.status_code == 200, response.text
    obj = response.json()
    token = obj.get('data', obj)['challenge']
    return {'device_challenge': token,
            'device_signature': signed(key, 'alcor-device-proof-v1', token, operation, value)}


async def test_app_qr_and_device_proof_share_tickets_and_grants_with_v2(client, admin):
    response = await client.get(APP_PREFIX + '/auth/config')
    protocol(response, 2)
    config = response.json()['data']['native_login']
    assert config['qr_login'] == {'version': 3, 'path': APP_QR, 'expires_in': 120, 'poll_interval': 3, 'direct_approval': True, 'camera_approval': True, 'session_approval': True, 'scan_status': True, 'approval_status': True}
    assert config['device_proof'] == {'version': 1, 'path': APP_PROOF}

    source_key = ec.generate_private_key(ec.SECP256R1())
    source = await connect(client, source_key, prefix=APP_PREFIX)
    target, code, target_key = await start(client, path=APP_QR)
    # The fixture already has a signed-in Web cookie and CSRF token.
    assert (await approve(client, target, code, source_key, source, {}, path=APP_QR)).status_code == 401
    assert (await approve(client, target, code, source_key, source)).status_code == 200
    assert (await request(client, 'poll', path=APP_QR, **target)).json()['data'] == {'status': 'approved'}
    claimed = await request(client, 'claim', path=APP_QR, **target, code=code)
    protocol(claimed, 2)
    assert claimed.status_code == 200, claimed.text
    pair = claimed.json()['data']
    headers = bearer(pair)
    profile = APP_PREFIX + '/auth/me'
    assert (await client.get(profile, headers=headers)).status_code == 401
    history_path = '/api/account/operation-history?kind=api'
    history_id = 'api:app:' + pair['grant_id']
    history = await client.get(history_path)
    assert history.status_code == 200, history.text
    assert history_id not in {item['id'] for item in history.json()['items']}
    assert (await request(client, 'activate', **target, grant_id=pair['grant_id'])).json()['data'] == {'status': 'activated'}
    assert pair['user']['id'] == admin and pair['grant_id'] != source['grant_id']
    assert (await client.get(profile, headers=headers)).json()['data'] == pair['user']
    history = await client.get(history_path)
    assert history.status_code == 200, history.text
    assert history_id in {item['id'] for item in history.json()['items']}

    proof_request = {'client_id': 'fire-ios', 'operation': 'permissions', 'value': 'profile.write'}
    assert (await client.post(APP_PROOF, json=proof_request)).status_code == 401
    proof = await permission_proof(client, target_key, headers, 'permissions', 'profile.write', APP_PROOF)
    command = {'client_id': 'fire-ios', 'scope': 'profile.write'} | proof
    upgraded = await client.post('/api/v2/auth/permissions', json=command, headers=headers)
    assert upgraded.status_code == 200, upgraded.text
    assert upgraded.json()['data']['replaces_grant_id'] == pair['grant_id']
    assert (await client.post(APP_PREFIX + '/auth/permissions', json=command, headers=headers)).status_code == 403


async def test_native_qr_requires_device_account_and_code_then_activates_once(client, admin, db, settings):
    config = (await client.get('/api/v2/auth/config')).json()['data']['native_login']
    assert config['qr_login'] == {'version': 3, 'path': PATH, 'expires_in': 120, 'poll_interval': 3, 'direct_approval': True, 'camera_approval': True, 'session_approval': True, 'scan_status': True, 'approval_status': True}
    assert 'qr_login' not in (await client.get('/api/v1/auth/config')).json()['data']['native_login']
    source_key = ec.generate_private_key(ec.SECP256R1())
    source = await connect(client, source_key)
    headers = bearer(source)
    target, code, target_key = await start(client)
    ticket = target['ticket']
    async with db.connection() as conn:
        row = await (await conn.execute('SELECT * FROM identity_challenges WHERE id=%s', (digest(ticket),))).fetchone()
        assert row['user_id'] is None and row['binding'] == digest(target['verifier'])
        assert 'code_hash' not in row['payload'] and row['payload']['account'] == admin
    assert (await request(client, 'poll', **target)).json()['data'] == {'status': 'pending'}
    assert (await approve(client, target, code, source_key, source, {})).status_code == 401
    assert (await approve(client, target, code, source_key, source, {**headers, 'origin': 'http://elsewhere'})).status_code == 403
    assert (await approve(client, target, code, target_key, source)).status_code == 403
    await create_user(settings, 'OtherAccount', 'Synthetic9Pass', role='user')
    other = await connect(client, target_key, 'OtherAccount')
    assert (await approve(client, target, code, target_key, other)).status_code == 403
    another_grant = await connect(client, source_key)
    assert (await approve(client, target, code, source_key, source, bearer(another_grant))).status_code == 403
    assert (await approve(client, target, code, source_key, source)).json()['data'] == {'status': 'approved'}
    assert (await approve(client, target, code, source_key, source)).status_code == 409
    assert (await request(client, 'poll', ticket=ticket, verifier=secrets.token_hex(32))).status_code == 409
    assert (await request(client, 'poll', **target)).json()['data'] == {'status': 'approved'}
    assert (await request(client, 'claim', **target)).status_code == 400
    incorrect = f'{(int(code) + 1) % 1_000_000:06d}'
    assert (await request(client, 'claim', **target, code=incorrect)).status_code == 403
    races = await asyncio.gather(*(request(client, 'claim', **target, code=code) for _ in range(2)))
    assert sorted(reply.status_code for reply in races) == [200, 409]
    success = next(reply for reply in races if reply.status_code == 200)
    protocol(success, 2)
    result = success.json()['data']
    assert result['user']['id'] == admin and result['scope'] == BASE_SCOPE and result['user']['role'] == 'user'
    assert result['grant_id'] != source['grant_id']
    assert (await client.get('/api/v2/auth/me', headers=bearer(result))).status_code == 401
    assert (await request(client, 'activate', ticket=ticket, verifier=secrets.token_hex(32), grant_id=result['grant_id'])).status_code == 409
    activated = await asyncio.gather(*(request(client, 'activate', **target, grant_id=result['grant_id']) for _ in range(2)))
    assert all(reply.json()['data']['status'] == 'activated' for reply in activated)
    profile = await client.get('/api/v2/auth/me', headers=bearer(result))
    assert profile.json()['data'] == result['user']
    assert (await request(client, 'poll', **target)).status_code == 409
    assert (await request(client, 'cancel', **target)).json()['data']['status'] == 'activated'
    assert (await client.get('/api/v2/auth/me', headers=headers)).status_code == 200
    await permission_proof(client, target_key, bearer(result), 'permissions', 'profile.write')
    async with db.connection() as conn:
        row = await (await conn.execute("SELECT count(*) AS total FROM audit_events WHERE action='identity.app.qr_login' AND actor_id=%s", (admin,))).fetchone()
        assert row['total'] == 1


@pytest.mark.parametrize('reason', ['expired', 'cancelled', 'revoked', 'security-change', 'lost-receipt'])
async def test_native_qr_never_leaves_an_active_session_without_activation(client, admin, db, reason):
    key = ec.generate_private_key(ec.SECP256R1())
    source = await connect(client, key)
    target, code, _ = await start(client)
    pending = None
    if reason == 'expired':
        async with db.connection() as conn:
            await conn.execute('UPDATE identity_challenges SET expires_at=clock_timestamp() WHERE id=%s', (digest(target['ticket']),))
        assert (await approve(client, target, code, key, source)).status_code == 409
    else:
        assert (await approve(client, target, code, key, source)).status_code == 200
        if reason in {'revoked', 'lost-receipt', 'cancelled'}:
            pending = (await request(client, 'claim', **target, code=code)).json()['data']
        if reason == 'cancelled':
            assert (await request(client, 'cancel', ticket=target['ticket'], verifier=secrets.token_hex(32))).status_code == 409
            assert (await request(client, 'cancel', **target)).json()['data']['status'] == 'cancelled'
            assert (await request(client, 'activate', **target, grant_id=pending['grant_id'])).status_code == 409
        elif reason == 'revoked':
            assert (await client.post('/api/v2/auth/revoke', json={'client_id': 'fire-ios', 'token': source['refresh_token']})).status_code == 200
            assert (await request(client, 'activate', **target, grant_id=pending['grant_id'])).status_code == 409
        elif reason == 'security-change':
            async with db.connection() as conn:
                await conn.execute('UPDATE users SET session_version=session_version+1 WHERE id=%s', (admin,))
    failed = await request(client, 'claim', **target, code=code)
    assert failed.status_code == 409 and failed.json()['code'] == 40105
    if pending:
        assert (await client.get('/api/v2/auth/me', headers=bearer(pending))).status_code == 401
    async with db.connection() as conn:
        row = await (await conn.execute('SELECT count(*) AS total FROM identity_app_grants WHERE user_id=%s AND pending_until IS NULL', (admin,))).fetchone()
        assert row['total'] == 1


async def test_read_only_or_unenrolled_grant_cannot_approve_and_bearer_cannot_expand(client, admin, db):
    target, code, key = await start(client)
    unregistered = await connect(client)
    refresh = {'client_id': 'fire-ios', 'grant_type': 'refresh_token', 'refresh_token': unregistered['refresh_token']}
    assert (await client.post('/api/v2/auth/token', json=refresh | {'approval_key': public_key(key)})).status_code == 400
    verified = await connect(client, key)
    assert (await approve(client, target, code, key, unregistered)).status_code == 403
    async with db.connection() as conn:
        await conn.execute("UPDATE identity_app_grants SET scope='portfolio.read' WHERE id=%s", (verified['grant_id'],))
    headers = bearer(verified)
    assert (await approve(client, target, code, key, verified)).status_code == 403
    scope = 'portfolio.write'
    permissions = {'client_id': 'fire-ios', 'scope': scope}
    url = '/api/v2/auth/permissions'
    assert (await client.post(url, json=permissions, headers=headers)).status_code == 403
    descriptor = (await client.get('/api/v2/auth/consent', headers=headers)).json()['data']
    assert (await client.post('/api/v2/auth/consent', json={'client_id': 'fire-ios', 'revision': descriptor['revision']}, headers=headers)).status_code == 403
    proof = await permission_proof(client, key, headers, 'permissions', scope)
    assert (await client.post(url, json=permissions | proof | {'scope': 'profile.write'}, headers=headers)).status_code == 403
    accepted = await client.post(url, json=permissions | proof, headers=headers)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['data']['scope'] == BASE_SCOPE
    assert (await client.post(url, json=permissions | proof, headers=headers)).status_code == 403


async def test_cancellation_and_activation_agree_on_the_final_session(client, admin):
    key = ec.generate_private_key(ec.SECP256R1())
    source = await connect(client, key)
    target, code, _ = await start(client)
    assert (await approve(client, target, code, key, source)).status_code == 200
    pending = (await request(client, 'claim', **target, code=code)).json()['data']
    cancelled, activated = await asyncio.gather(
        request(client, 'cancel', **target), request(client, 'activate', **target, grant_id=pending['grant_id']),
    )
    profile = await client.get('/api/v2/auth/me', headers=bearer(pending))
    if activated.status_code == 200:
        assert cancelled.json()['data']['status'] == 'activated' and profile.status_code == 200
    else:
        assert activated.status_code == 409
        assert cancelled.json()['data']['status'] == 'cancelled' and profile.status_code == 401


async def test_approval_code_guesses_are_bounded(client, admin, db):
    key = ec.generate_private_key(ec.SECP256R1())
    source = await connect(client, key)
    target, code, _ = await start(client)
    assert (await approve(client, target, code, key, source)).status_code == 200
    incorrect = f'{(int(code) + 1) % 1_000_000:06d}'
    for _ in range(5):
        response = await request(client, 'claim', **target, code=incorrect)
        assert response.status_code == 403 and response.json()['code'] == 40104
    assert (await request(client, 'claim', **target, code=code)).status_code == 409
    async with db.connection() as conn:
        row = await (await conn.execute('SELECT count(*) AS total FROM identity_app_grants WHERE user_id=%s', (admin,))).fetchone()
        assert row['total'] == 1


async def test_direct_qr_binds_only_on_signed_approval(client, admin):
    key = ec.generate_private_key(ec.SECP256R1())
    source = await connect(client, key)
    target, code, wrong = await start(client, account=None)
    assert (await approve(client, target, code, wrong, source)).status_code == 403
    assert (await approve(client, target, code, key, source)).status_code == 200
    assert (await approve(client, target, code, key, source)).status_code == 409
    result = (await request(client, 'claim', **target, code=code)).json()['data']
    assert result['user']['id'] == admin
    assert (await request(client, 'activate', **target, grant_id=result['grant_id'])).status_code == 200
    unknown, code, _ = await start(client, account='missing-account')
    assert (await approve(client, unknown, code, key, source)).status_code == 403


async def test_direct_qr_legacy_source_verifies_without_restarting_target(client, admin):
    source = await connect(client, prefix=APP_PREFIX)
    key = ec.generate_private_key(ec.SECP256R1())
    target, code, _ = await start(client, account=None, path=APP_QR)
    denied = await approve(client, target, code, key, source, path=APP_QR)
    assert denied.status_code == 403 and denied.json()['code'] == 40301
    assert (await request(client, 'poll', **target, path=APP_QR)).json()['data']['status'] == 'pending'
    verified = await connect(client, key, prefix=APP_PREFIX)
    assert (await approve(client, target, code, key, verified, path=APP_QR)).status_code == 200
    wrong = f'{(int(code) + 1) % 1_000_000:06d}'
    assert (await request(client, 'claim', **target, code=wrong, path=APP_QR)).json()['code'] == 40104
    pair = (await request(client, 'claim', **target, code=code, path=APP_QR)).json()['data']
    assert (await request(client, 'activate', **target, grant_id=pair['grant_id'], path=APP_QR)).status_code == 200
    for device in (verified, pair):
        me = await client.get(APP_PREFIX + '/auth/me', headers=bearer(device))
        assert me.json()['data']['id'] == admin


async def test_signed_qr_approval_logs_in_and_reads_the_same_ledger(client, admin):
    from test_trading import setup as trading_setup

    _, record = await trading_setup(client, name='Synthetic QR account', qty='2', cost='10')
    key = ec.generate_private_key(ec.SECP256R1())
    source = await connect(client, key)
    headers = bearer(source)
    asset_path = APP_PREFIX + '/account-assets?currency=USD'
    source_snapshot = await client.get(asset_path, headers=headers)
    assert source_snapshot.status_code == 200, source_snapshot.text
    verifier = secrets.token_hex(32)
    target_key = ec.generate_private_key(ec.SECP256R1())
    response = await request(client, 'start_direct', verifier=verifier, device='iphone',
                             approval_key=public_key(target_key))
    assert response.status_code == 200, response.text
    ticket = response.json()['data']['ticket']
    target = {'ticket': ticket, 'verifier': verifier}
    approval = {'ticket': ticket, 'signature': signed(key, 'alcor-qr-approve-v4', source['grant_id'], ticket)}
    assert (await request(client, 'claim_direct', **target)).status_code == 409
    assert (await request(client, 'approve_direct', **approval)).status_code == 401
    assert (await approve(client, target, '123456', key, source)).status_code == 409
    assert (await request(client, 'approve_direct', headers=headers, **approval)).status_code == 200
    assert (await request(client, 'approve_direct', headers=headers, **approval)).status_code == 409
    assert (await request(client, 'claim_direct', ticket=ticket, verifier=secrets.token_hex(32))).status_code == 409
    assert (await request(client, 'claim', **target, code='123456')).status_code == 409
    assert (await request(client, 'poll', **target)).json()['data']['status'] == 'approved'
    response = await request(client, 'claim_direct', **target)
    assert response.status_code == 200, response.text
    pair = response.json()['data']
    assert pair['scope'] == BASE_SCOPE and pair['grant_id'] != source['grant_id']
    assert (await client.get(asset_path, headers=bearer(pair))).status_code == 401
    assert (await request(client, 'activate', **target, grant_id=pair['grant_id'])).status_code == 200
    assert (await client.get(APP_PREFIX + '/auth/me', headers=bearer(pair))).json()['data']['id'] == admin
    new_snapshot = await client.get(asset_path, headers=bearer(pair))
    assert new_snapshot.status_code == 200, new_snapshot.text
    old, new = (r.json()['data'] for r in (source_snapshot, new_snapshot))
    assert new['accountId'] == old['accountId'] == admin
    for snapshot in (old, new):
        assert any(p['recordId'] == record['id'] and p['qty'] == 2 for p in snapshot['positions'])
    assert new['cash']['nativeBalancesByCurrency'] == old['cash']['nativeBalancesByCurrency']
    assert new['snapshotRevision'] == old['snapshotRevision']
    assert (await request(client, 'claim_direct', **target)).status_code == 409


async def test_camera_login_uses_a_separate_key_and_starts_the_same_account(client, admin):
    make_key = lambda: ec.generate_private_key(ec.SECP256R1())
    interactive, camera = make_key(), make_key()
    source = await connect(client, interactive, prefix=APP_PREFIX, camera=camera)
    headers = bearer(source)
    verifier = secrets.token_hex(32)
    response = await request(client, 'start_direct', path=APP_QR, verifier=verifier, device='iphone',
                             approval_key=public_key(make_key()), qr_approval_key=public_key(make_key()))
    assert response.status_code == 200, response.text
    ticket = response.json()['data']['ticket']

    async def approve_camera(key, grant=source):
        return await request(client, 'approve_camera', path=APP_QR, headers=bearer(grant),
                             ticket=ticket, signature=signed(key, 'alcor-qr-camera-v5', grant['grant_id'], ticket))

    legacy = await connect(client, interactive)
    assert (await approve_camera(camera, legacy)).status_code == 403
    assert (await approve_camera(interactive)).status_code == 403
    assert (await request(client, 'approve_direct', path=APP_QR, headers=headers, ticket=ticket,
                          signature=signed(interactive, 'alcor-qr-approve-v4', source['grant_id'], ticket))).status_code == 409
    target = dict(ticket=ticket, verifier=verifier)
    assert (await approve_camera(camera)).status_code == 200
    assert (await approve_camera(camera)).status_code == 409
    result = await request(client, 'claim_direct', path=APP_QR, **target)
    assert result.status_code == 200, result.text
    grant = result.json()['data']
    assert grant['user']['id'] == admin and grant['grant_id'] != source['grant_id']
    assert (await request(client, 'activate', path=APP_QR, **target, grant_id=grant['grant_id'])).status_code == 200

    proof = await client.post(APP_PROOF, headers=headers,
                              json={'client_id': 'fire-ios', 'operation': 'permissions', 'value': 'profile.write'})
    token = proof.json()['data']['challenge']
    command = {'client_id': 'fire-ios', 'scope': 'profile.write', 'device_challenge': token}
    signature = signed(camera, 'alcor-device-proof-v1', token, 'permissions', 'profile.write')
    assert (await client.post(APP_PREFIX + '/auth/permissions', headers=headers,
                              json={**command, 'device_signature': signature})).status_code == 403
    signature = signed(interactive, 'alcor-device-proof-v1', token, 'permissions', 'profile.write')
    assert (await client.post(APP_PREFIX + '/auth/permissions', headers=headers,
                              json={**command, 'device_signature': signature})).status_code == 200


async def test_existing_session_confirms_camera_login_and_reads_same_positions(client, admin):
    from test_trading import setup as trading_setup

    _, record = await trading_setup(client, name='Synthetic existing session scan', qty='2', cost='10')
    source = await connect(client, ec.generate_private_key(ec.SECP256R1()), prefix=APP_PREFIX)
    headers = bearer(source)
    target_key = ec.generate_private_key(ec.SECP256R1())
    camera_key = ec.generate_private_key(ec.SECP256R1())
    verifier = secrets.token_hex(32)
    created = await request(client, 'start_direct', path=APP_QR, verifier=verifier, device='iphone',
                            approval_key=public_key(target_key), qr_approval_key=public_key(camera_key))
    assert created.status_code == 200, created.text
    ticket = created.json()['data']['ticket']
    target = {'ticket': ticket, 'verifier': verifier}

    def proof(credentials):
        message = '\n'.join(('alcor-qr-session-v1', credentials['grant_id'], ticket,
                             digest(credentials['access_token']))).encode()
        return hmac.digest(bytes.fromhex(digest(credentials['refresh_token'])), message, 'sha256').hex()

    assets = APP_PREFIX + '/account-assets?currency=USD'
    source_snapshot = await client.get(assets, headers=headers)
    assert source_snapshot.status_code == 200, source_snapshot.text
    enrolled = await connect(client, target_key, camera=camera_key, prefix=APP_PREFIX)
    denied = await request(client, 'approve_session', path=APP_QR, ticket=ticket,
                           session_proof=proof(enrolled), headers=bearer(enrolled))
    assert denied.status_code == 403
    assert (await request(client, 'poll', path=APP_QR, **target)).json()['data']['status'] == 'pending'

    approved = await request(client, 'approve_session', path=APP_QR, ticket=ticket,
                             session_proof=proof(source), headers=headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()['data'] == {'status': 'approved'}
    status = await request(client, 'approval_status', path=APP_QR, ticket=ticket, headers=headers)
    assert status.json()['data'] == {'status': 'approved'}
    assert (await request(client, 'poll', path=APP_QR, **target)).json()['data']['status'] == 'approved'
    claimed = await request(client, 'claim_direct', path=APP_QR, **target)
    assert claimed.status_code == 200, claimed.text
    pair = claimed.json()['data']
    assert pair['user']['id'] == admin and pair['grant_id'] != source['grant_id']
    assert pair['scope'] == BASE_SCOPE
    assert (await request(client, 'activate', path=APP_QR, **target, grant_id=pair['grant_id'])).status_code == 200
    result = await client.get(assets, headers=bearer(pair))
    assert result.status_code == 200, result.text
    old, new = (response.json()['data'] for response in (source_snapshot, result))
    assert old['accountId'] == new['accountId'] == admin
    assert new['cash']['nativeBalancesByCurrency'] == old['cash']['nativeBalancesByCurrency']
    assert any(position['recordId'] == record['id'] for position in new['positions'])
    status = await request(client, 'approval_status', path=APP_QR, ticket=ticket, headers=headers)
    assert status.json()['data'] == {'status': 'activated'}
    assert (await request(client, 'approval_status', path=APP_QR, ticket=ticket,
                          headers=bearer(enrolled))).status_code == 409


async def test_camera_scan_tracks_progress_without_approving_and_honors_invalidation(client, admin, db):
    make_key = lambda: ec.generate_private_key(ec.SECP256R1())
    source = await connect(client, make_key(), prefix=APP_PREFIX)
    headers = bearer(source)

    async def new_target():
        verifier = secrets.token_hex(32)
        result = await request(client, 'start_direct', path=APP_QR, verifier=verifier, device='iphone',
                               approval_key=public_key(make_key()), qr_approval_key=public_key(make_key()))
        assert result.status_code == 200, result.text
        return {'ticket': result.json()['data']['ticket'], 'verifier': verifier}

    target = await new_target()
    ticket = target['ticket']
    assert (await request(client, 'poll_scan', path=APP_QR, **target)).json()['data'] == {'status': 'pending'}
    assert (await request(client, 'scan', path=APP_QR, ticket=ticket)).status_code == 401
    first = await request(client, 'scan', path=APP_QR, headers=headers, ticket=ticket)
    second = await request(client, 'scan', path=APP_QR, headers=headers, ticket=ticket)
    assert first.status_code == second.status_code == 200
    first_receipt, second_receipt = (response.json()['data'] for response in (first, second))
    assert first_receipt['status'] == second_receipt['status'] == 'scanned'
    assert 0 < second_receipt['remaining_ms'] <= first_receipt['remaining_ms'] <= 120_000
    assert (await request(client, 'poll_scan', path=APP_QR, **target)).json()['data'] == {'status': 'scanned'}
    assert (await request(client, 'poll', path=APP_QR, **target)).json()['data'] == {'status': 'pending'}
    assert (await request(client, 'claim_direct', path=APP_QR, **target)).status_code == 409

    assert (await request(client, 'cancel', path=APP_QR, **target)).status_code == 200
    assert (await request(client, 'scan', path=APP_QR, headers=headers, ticket=ticket)).json()['code'] == 40105
    target = await new_target()
    async with db.connection() as conn:
        await conn.execute('UPDATE identity_challenges SET expires_at=clock_timestamp() WHERE id=%s',
                           (digest(target['ticket']),))
    assert (await request(client, 'scan', path=APP_QR, headers=headers, ticket=target['ticket'])).json()['code'] == 40105
    assert (await request(client, 'poll_scan', path=APP_QR, **target)).json()['code'] == 40105


async def test_daily_account_upgrade_needs_refresh_proof_and_does_not_grant_security_admin(client, admin, db):
    source = await connect(client)
    assert set(source['scope'].split()) == {'portfolio.read', 'portfolio.write'}
    config = (await client.get('/api/app/auth/config')).json()['data']
    policy = config['native_login']['account_session']
    assert policy == 'native-sync-v1'
    assert config['security']['account_change']['current_account_session'] is True
    request_body = {'client_id': 'fire-ios', 'grant_type': 'refresh_token', 'account_session': policy}
    bad = await client.post('/api/app/auth/token', headers=bearer(source),
                            json={**request_body, 'refresh_token': source['access_token']})
    assert bad.status_code != 200
    refreshed = await client.post('/api/app/auth/token', json={**request_body, 'refresh_token': source['refresh_token']})
    assert refreshed.status_code == 200, refreshed.text
    current = refreshed.json()['data']
    assert current['grant_id'] == source['grant_id']
    assert (await client.get('/api/app/auth/me', headers=bearer(source))).status_code == 401
    scopes = set(current['scope'].split())
    assert {'cash.read', 'orders.read', 'profile.write', 'account.self-credentials'} <= scopes
    assert scopes.isdisjoint({'security.write', 'orders.write', 'orders.cancel'})
    me = await client.get('/api/app/auth/me', headers=bearer(current))
    assert me.status_code == 200 and me.json()['data']['id'] == admin
    proof = await client.post('/api/app/auth/password-change/verify', headers=bearer(current),
                              json={'currentPassword': 'wrong synthetic password'})
    assert proof.status_code == 403 and proof.json()['code'] == 40103
    denied = await client.get('/api/app/auth/totp', headers=bearer(current))
    assert denied.status_code == 403
