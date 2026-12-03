"""Native device approval, claim, and activation."""
import hmac
import re

from fastapi import Request, Response
from psycopg.types.json import Jsonb

from .legacy_identity import LegacyError, assert_native_origin, body, envelope
from .native_app_auth import BASE_SCOPE, CLIENT, active_grant, authenticate, issue_grant, opaque, prune_grants
from .native_device_approval import key_bundle, verify
from .security import digest


PATH = '/api/v2/auth/qr-login'
PURPOSE = 'native-qr-login'
TTL = 120
POLL_INTERVAL = 3
DIRECT_ACTIONS = {
    'start_direct': 'start',
    'approve_direct': 'approve',
    'approve_camera': 'approve',
    'approve_session': 'approve',
    'claim_direct': 'claim',
}
FIELDS = {
    'start': ('verifier', 'device', 'approval_key'),
    'start_direct': ('verifier', 'device', 'approval_key'),
    'poll': ('ticket', 'verifier'),
    'poll_scan': ('ticket', 'verifier'),
    'scan': ('ticket',),
    'approval_status': ('ticket',),
    'cancel': ('ticket', 'verifier'),
    'approve': ('ticket', 'code_hash', 'signature'),
    'approve_direct': ('ticket', 'signature'),
    'approve_camera': ('ticket', 'signature'),
    'approve_session': ('ticket', 'session_proof'),
    'claim': ('ticket', 'verifier', 'code'),
    'claim_direct': ('ticket', 'verifier'),
    'activate': ('ticket', 'verifier', 'grant_id'),
}
DEVICES = {'iphone': 'iPhone', 'ipad': 'iPad'}
HEX = r'[a-f0-9]{64}'


def qr_login_discovery():
    return {'version': 3, 'path': PATH, 'expires_in': TTL, 'poll_interval': POLL_INTERVAL,
            'direct_approval': True, 'camera_approval': True, 'session_approval': True,
            'scan_status': True, 'approval_status': True}


def matches(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def unavailable():
    return LegacyError(409, 40105, '登录二维码无效、已使用或已过期，请重新生成')


def limit_error(seconds=900):
    return LegacyError(429, 42901, '尝试过于频繁，请稍后再试', headers={'Retry-After': str(seconds)})


async def challenge(conn, ticket_hash, *, verifier_hash=None, lock=False):
    return await (await conn.execute(
        '''SELECT *, floor(extract(epoch FROM expires_at - clock_timestamp()) * 1000)::integer AS remaining_ms
           FROM identity_challenges
           WHERE id=%s AND purpose=%s AND (%s::text IS NULL OR binding=%s)
           AND expires_at>clock_timestamp()''' + (' FOR UPDATE' if lock else ''),
        (ticket_hash, PURPOSE, verifier_hash, verifier_hash),
    )).fetchone()


def mount_native_qr_login(app, settings, db, rate_limit, auth_result):
    @app.post(PATH, tags=['legacy-native-identity'])
    async def native_qr_login(request: Request, response: Response):
        if f'{request.url.scheme}://{request.url.netloc}' != settings.public_origin:
            raise LegacyError(403, 40301, '请求来源不受信任')
        assert_native_origin(request, settings)
        data = await body(request, ('action', 'client_id', 'ticket', 'verifier', 'device', 'account',
                                    'code_hash', 'approval_key', 'qr_approval_key', 'code', 'signature',
                                    'session_proof', 'grant_id'), limit=1536)
        requested = data.get('action')
        if not isinstance(requested, str) or requested not in FIELDS or data.get('client_id') != CLIENT:
            raise LegacyError(400, 40002, '请求参数无效')
        fields = {'client_id', 'action', *FIELDS[requested]}
        optional = {'start': 'account', 'start_direct': 'qr_approval_key'}.get(requested)
        if set(data) != fields and (not optional or set(data) != fields | {optional}):
            raise LegacyError(400, 40002, '请求参数无效')
        direct = requested in DIRECT_ACTIONS
        action = DIRECT_ACTIONS.get(requested, requested)
        if action != 'start' and not matches(data['ticket'], r'fqr_[A-Za-z0-9_-]{43}'):
            raise LegacyError(400, 40002, '请求参数无效')
        if action not in {'approve', 'scan', 'approval_status'} and not matches(data['verifier'], HEX):
            raise LegacyError(400, 40002, '请求参数无效')

        address = getattr(request.state, 'trusted_gateway_client', None)
        if not address and request.client:
            address = request.client.host
        if address and action in {'start', 'approve', 'scan', 'approval_status'}:
            cap = {'start': 120, 'approve': 180, 'scan': 360, 'approval_status': 360}[action]
            if not await rate_limit(db, digest(f'{PURPOSE}:{action}:address:{address}'), cap):
                raise limit_error()

        authorization = request.headers.getlist('authorization')
        if action in {'approve', 'scan', 'approval_status'}:
            if len(authorization) != 1 or not matches(authorization[0], r'Bearer fat_[A-Za-z0-9_-]{43}'):
                raise LegacyError(401, 40101, '请先登录')
            if action == 'scan':
                value = await record_scan(data['ticket'], authorization[0][7:])
                return envelope(value, request, response)
            if action == 'approval_status':
                value = await approval_status(data['ticket'], authorization[0][7:])
                return envelope(value, request, response)
            if not direct and not matches(data['code_hash'], HEX):
                raise LegacyError(400, 40002, '请求参数无效')
            if requested == 'approve_session' and not matches(data['session_proof'], HEX):
                raise LegacyError(400, 40002, '请求参数无效')
            await approve(data, authorization[0][7:], direct, requested)
            return envelope({'status': 'approved'}, request, response)

        if authorization:
            raise LegacyError(400, 40002, '请求参数无效')
        verifier_hash = digest(data['verifier'])
        if action == 'start':
            device, account = data['device'], data.get('account')
            if not isinstance(device, str) or device not in DEVICES or data['approval_key'] is None:
                raise LegacyError(400, 40002, '请求参数无效')
            if 'account' in data and (not isinstance(account, str) or len(account) > 254 or not account.strip()
                                      or any(ord(c) < 32 or ord(c) == 127 for c in account)):
                raise LegacyError(400, 40002, '请求参数无效')
            camera = 'qr_approval_key' in data
            if camera and data['qr_approval_key'] is None:
                raise LegacyError(400, 40002, '请求参数无效')
            approval_key = key_bundle(data['approval_key'], data.get('qr_approval_key'))
            if not await rate_limit(db, digest(PURPOSE + ':global-start'), 1200):
                raise limit_error()
            if not await rate_limit(db, digest(PURPOSE + ':key:' + data['approval_key']), 12):
                raise limit_error()
            value = await start(verifier_hash, device, account.strip() if account else None, approval_key, direct, camera)
        else:
            ticket_hash = digest(data['ticket'])
            if action == 'cancel':
                value = await cancel(ticket_hash, verifier_hash)
            elif action == 'activate':
                if not matches(data['grant_id'], r'fg_[A-Za-z0-9_-]{43}'):
                    raise LegacyError(400, 40002, '请求参数无效')
                value = await activate(ticket_hash, verifier_hash, data['grant_id'], request.state.request_id)
            elif action == 'claim':
                code_hash = None
                if not direct:
                    if not matches(data['code'], r'[0-9]{6}'):
                        raise LegacyError(400, 40002, '授权码格式无效')
                    code_hash = digest('alcor-qr-code-v3\n' + data['ticket'] + '\n' + data['code'])
                value = await claim(ticket_hash, verifier_hash, code_hash)
                if value is None:
                    raise LegacyError(403, 40104, '授权码不正确，请核对后重试')
            else:
                value = await poll(ticket_hash, verifier_hash, show_scan=action == 'poll_scan')
        return envelope(value, request, response)

    async def start(verifier_hash, device, account, approval_key, direct, camera):
        ticket = opaque('fqr_')
        async with db.connection() as conn, conn.transaction():
            binding = {'bind_on_approval': True}
            if account is not None:
                accounts = await (await conn.execute('''SELECT id FROM users WHERE active AND
                    (lower(username)=lower(%s) OR (email<>'' AND lower(email)=lower(%s))) LIMIT 2''',
                    (account, account))).fetchall()
                expected_account = accounts[0]['id'] if len(accounts) == 1 else None
                binding = {'account': expected_account}
            await conn.execute('''DELETE FROM identity_challenges WHERE id IN (
                SELECT id FROM identity_challenges WHERE purpose=%s AND expires_at<=clock_timestamp()
                AND (NOT (payload ? 'activated') OR expires_at + interval '15 seconds' <= clock_timestamp())
                ORDER BY expires_at LIMIT 100 FOR UPDATE SKIP LOCKED)''', (PURPOSE,))
            await conn.execute('''DELETE FROM identity_app_grants WHERE id IN (
                SELECT id FROM identity_app_grants WHERE pending_until<=clock_timestamp()
                ORDER BY pending_until LIMIT 100 FOR UPDATE SKIP LOCKED)''')
            await conn.execute('''INSERT INTO identity_challenges(id,purpose,binding,payload,expires_at)
                VALUES(%s,%s,%s,%s,clock_timestamp()+make_interval(secs=>%s))''',
                (digest(ticket), PURPOSE, verifier_hash, Jsonb({'device': device, **binding, 'direct': direct, 'camera': camera,
                    'approval_key': approval_key}), TTL))
        return {'status': 'pending', 'ticket': ticket, 'expires_in': TTL}

    def eligible(grant):
        return grant and grant['client_id'] == CLIENT and set(BASE_SCOPE.split()) <= set(grant['scope'].split())

    async def record_scan(ticket, token):
        ticket_hash = digest(ticket)
        async with db.connection() as conn, conn.transaction():
            grant = await authenticate(conn, token, 'portfolio.read')
            if not eligible(grant):
                raise LegacyError(403, 40301, '当前设备的授权范围不足，无法批准扫码登录')
            row = await challenge(conn, ticket_hash, lock=True)
            if not row or row['user_id'] is not None or row['remaining_ms'] <= 0:
                raise unavailable()
            payload = row['payload']
            if not (payload.get('direct') is True and payload.get('camera') is True):
                raise unavailable()
            # A scan leaves the account unbound and grants no approval.
            if payload.get('scanned') is not True:
                await conn.execute('UPDATE identity_challenges SET payload=%s WHERE id=%s',
                                   (Jsonb({**payload, 'scanned': True}), ticket_hash))
            return {'status': 'scanned', 'remaining_ms': row['remaining_ms']}

    async def approval_status(ticket, token):
        async with db.connection() as conn:
            grant = await authenticate(conn, token, 'portfolio.read')
            if not eligible(grant):
                raise unavailable()
            row = await (await conn.execute('''SELECT payload FROM identity_challenges
                WHERE id=%s AND purpose=%s AND user_id=%s AND payload->>'grant'=%s
                  AND (expires_at>clock_timestamp() OR
                       ((payload ? 'activated') AND expires_at + interval '15 seconds'>clock_timestamp()))''',
                (digest(ticket), PURPOSE, grant['user_id'], grant['id']))).fetchone()
            if not row:
                raise unavailable()
            return {'status': 'activated' if row['payload'].get('activated') is True else 'approved'}

    async def approve(data, token, direct, requested):
        camera = requested in {'approve_camera', 'approve_session'}
        ticket_hash = digest(data['ticket'])
        async with db.connection() as conn, conn.transaction():
            grant = await authenticate(conn, token, 'portfolio.read', lock=True)
            if not eligible(grant):
                raise LegacyError(403, 40301, '当前设备的授权范围不足，无法批准扫码登录')
            if requested == 'approve_session':
                # Only existing grants that predate camera-key enrollment use
                # the current refresh credential as proof. Keep enrolled grants
                # bound to their device key. The raw refresh token stays in Keychain.
                key = grant['approval_public_key'] or ''
                if key.startswith('v2:'):
                    raise LegacyError(403, 40301, '当前会话需要使用已登记的扫码密钥')
                refresh = await (await conn.execute('''SELECT token_hash FROM identity_app_refresh_tokens
                    WHERE grant_id=%s AND used_at IS NULL LIMIT 2''', (grant['id'],))).fetchall()
                proof = '\n'.join(('alcor-qr-session-v1', grant['id'], data['ticket'], digest(token))).encode()
                if len(refresh) != 1 or not hmac.compare_digest(
                        data['session_proof'], hmac.digest(bytes.fromhex(refresh[0]['token_hash']), proof, 'sha256').hex()):
                    raise LegacyError(403, 40301, '当前会话无法确认扫码登录，请重试')
            elif camera:
                verify(grant, data['signature'], 'alcor-qr-camera-v5', grant['id'], data['ticket'], camera=True)
            elif direct:
                verify(grant, data['signature'], 'alcor-qr-approve-v4', grant['id'], data['ticket'])
            else:
                verify(grant, data['signature'], 'alcor-qr-approve-v3', grant['id'], data['ticket'], data['code_hash'])
            row = await challenge(conn, ticket_hash, lock=True)
            if not row or row['user_id'] is not None:
                raise unavailable()
            payload = row['payload']
            if payload.get('direct', False) != direct or payload.get('camera', False) != camera:
                raise unavailable()
            if payload.get('bind_on_approval') is not True and payload.get('account') != grant['user_id']:
                raise LegacyError(403, 40301, '此二维码与当前登录账户不匹配')
            approved = await (await conn.execute('''SELECT count(*) AS total FROM identity_challenges
                WHERE purpose=%s AND user_id=%s AND expires_at>clock_timestamp()
                AND NOT (payload ? 'activated')''', (PURPOSE, grant['user_id']))).fetchone()
            if approved['total'] >= 4:
                raise limit_error(TTL)
            await conn.execute('UPDATE identity_challenges SET user_id=%s,payload=%s,attempts=0 WHERE id=%s',
                               (grant['user_id'], Jsonb({**payload, 'grant': grant['id'], 'code_hash': data.get('code_hash')}), ticket_hash))

    async def poll(ticket_hash, verifier_hash, *, show_scan):
        async with db.connection() as conn, conn.transaction():
            row = await challenge(conn, ticket_hash, verifier_hash=verifier_hash)
            if not row or row['payload'].get('claim') or row['payload'].get('activated'):
                raise unavailable()
            if row['user_id'] is None:
                updated = await (await conn.execute(
                    '''UPDATE identity_challenges SET attempts=attempts+1
                       WHERE id=%s AND user_id IS NULL AND expires_at>clock_timestamp() AND attempts<45
                       RETURNING payload''',
                    (ticket_hash,))).fetchone()
                if updated:
                    return {'status': 'scanned' if show_scan and updated['payload'].get('scanned') is True else 'pending'}
                row = await challenge(conn, ticket_hash, verifier_hash=verifier_hash)
                if not row:
                    raise unavailable()
                if row['user_id'] is None:
                    raise limit_error(POLL_INTERVAL)
            return {'status': 'approved'}

    async def claim(ticket_hash, verifier_hash, code_hash):
        async with db.connection() as conn, conn.transaction():
            row = await challenge(conn, ticket_hash, verifier_hash=verifier_hash)
            if not row or row['user_id'] is None or row['payload'].get('claim') or row['payload'].get('activated'):
                raise unavailable()
            # Lock order is owner, source grant, challenge, and finally target grant.
            source_id = row['payload']['grant']
            grant = await active_grant(conn, source_id, lock=True)
            row = await challenge(conn, ticket_hash, verifier_hash=verifier_hash, lock=True)
            if (not eligible(grant) or not row or row['user_id'] != grant['user_id']
                    or row['payload'].get('grant') != source_id or row['payload'].get('claim') or row['attempts'] >= 5):
                raise unavailable()
            if row['payload'].get('direct', False) != (code_hash is None):
                raise unavailable()
            if code_hash is not None and not hmac.compare_digest(row['payload']['code_hash'], code_hash):
                await conn.execute('UPDATE identity_challenges SET attempts=attempts+1 WHERE id=%s', (ticket_hash,))
                return None
            user = await (await conn.execute('SELECT * FROM users WHERE id=%s', (grant['user_id'],))).fetchone()
            pair = await issue_grant(conn, user, BASE_SCOPE, DEVICES[row['payload']['device']], passkey_id=grant['passkey_id'],
                                     approval_key=row['payload']['approval_key'], pending_until=row['expires_at'],
                                     activation_hash=digest(ticket_hash + ':' + verifier_hash))
            await conn.execute('UPDATE identity_challenges SET payload=%s WHERE id=%s',
                               (Jsonb({'grant': source_id, 'claim': pair['grant_id']}), ticket_hash))
            return await auth_result(conn, user, pair)

    async def activate(ticket_hash, verifier_hash, grant_id, request_id):
        proof = digest(ticket_hash + ':' + verifier_hash)
        async with db.connection() as conn, conn.transaction():
            owner = await (await conn.execute('''SELECT id FROM users WHERE id=(
                SELECT user_id FROM identity_app_grants WHERE id=%s AND qr_activation_hash=%s) FOR UPDATE''',
                (grant_id, proof))).fetchone()
            if not owner:
                raise unavailable()
            if await active_grant(conn, grant_id):
                return {'status': 'activated'}
            row = await challenge(conn, ticket_hash, verifier_hash=verifier_hash)
            if not row or row['user_id'] != owner['id'] or row['payload'].get('claim') != grant_id:
                raise unavailable()
            source_id = row['payload']['grant']
            if not eligible(await active_grant(conn, source_id, lock=True)):
                raise unavailable()
            row = await challenge(conn, ticket_hash, verifier_hash=verifier_hash, lock=True)
            if not row or row['payload'].get('claim') != grant_id:
                raise unavailable()
            await prune_grants(conn, owner['id'], source_id)
            updated = await (await conn.execute(
                '''UPDATE identity_app_grants SET pending_until=NULL WHERE id=%s AND qr_activation_hash=%s
                   AND pending_until>clock_timestamp() RETURNING id''', (grant_id, proof))).fetchone()
            if not updated or not await active_grant(conn, grant_id):
                raise unavailable()
            await conn.execute('UPDATE identity_challenges SET payload=%s WHERE id=%s',
                               (Jsonb({'activated': True, 'grant': source_id}), ticket_hash))
            await conn.execute('''INSERT INTO audit_events(actor_id,action,target_id,request_id)
                VALUES(%s,'identity.app.qr_login',%s,%s)''', (owner['id'], grant_id, request_id))
            return {'status': 'activated'}

    async def cancel(ticket_hash, verifier_hash):
        async with db.connection() as conn, conn.transaction():
            row = await challenge(conn, ticket_hash, verifier_hash=verifier_hash, lock=True)
            if not row:
                raise unavailable()
            if row['payload'].get('activated'):
                return {'status': 'activated'}
            if claim := row['payload'].get('claim'):
                await conn.execute('DELETE FROM identity_app_grants WHERE id=%s AND pending_until IS NOT NULL', (claim,))
            await conn.execute('DELETE FROM identity_challenges WHERE id=%s', (ticket_hash,))
            return {'status': 'cancelled'}
