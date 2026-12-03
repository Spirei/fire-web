"""Single-use device proofs for creating a new native authorization."""
import base64
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .native_app_auth import opaque
from .security import digest

PATH = '/api/v2/auth/device-proof'
PURPOSE = 'native-device-proof'


def invalid():
    return HTTPException(403, '需要在已验证的设备上重新登录后确认授权')


def decode(value, maximum):
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not re.fullmatch('[A-Za-z0-9_-]+', value):
        raise ValueError('Invalid device proof encoding')
    raw = base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))
    if base64.urlsafe_b64encode(raw).decode().rstrip('=') != value:
        raise ValueError('Invalid device proof encoding')
    return raw


def public_key(value):
    raw = decode(value, 87)
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError('Invalid device approval key')
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


def optional_key(value):
    if value is not None:
        try:
            public_key(value)
        except ValueError:
            raise HTTPException(400, '设备授权公钥无效') from None
    return value


def key_bundle(approval_key, qr_approval_key=None):
    interactive = optional_key(approval_key)
    qr = optional_key(qr_approval_key)
    if qr is None:
        return interactive
    if interactive is None or interactive == qr:
        raise HTTPException(400, '扫码密钥必须与设备授权密钥分开')
    # This field already travels with the grant when permissions are replaced.
    return f'v2:{interactive}:{qr}'


def verify(grant, signature, *fields, camera=False):
    key = grant['approval_public_key'] or ''
    try:
        interactive, qr = key[3:].split(':') if key.startswith('v2:') else (key, '')
        public_key(qr if camera else interactive).verify(
            decode(signature, 100), '\n'.join(fields).encode('utf-8'), ec.ECDSA(hashes.SHA256()),
        )
    except (ValueError, InvalidSignature):
        raise invalid() from None


async def begin(conn, grant, operation, value):
    if not grant['approval_public_key']:
        raise invalid()
    token = opaque('fdp_')
    active = await (await conn.execute('''SELECT count(*) AS total FROM identity_challenges
        WHERE purpose=%s AND binding=%s AND expires_at>clock_timestamp()''', (PURPOSE, grant['id']))).fetchone()
    if active['total'] >= 6:
        raise HTTPException(429, '尝试过于频繁，请稍后再试', headers={'Retry-After': '90'})
    await conn.execute('''DELETE FROM identity_challenges WHERE id IN (
        SELECT id FROM identity_challenges WHERE purpose=%s AND expires_at<=clock_timestamp()
        ORDER BY expires_at LIMIT 50 FOR UPDATE SKIP LOCKED)''', (PURPOSE,))
    await conn.execute('''INSERT INTO identity_challenges(id,purpose,user_id,binding,payload,expires_at)
        VALUES(%s,%s,%s,%s,%s,clock_timestamp()+interval '90 seconds')''',
        (digest(token), PURPOSE, grant['user_id'], grant['id'], Jsonb({'operation': operation, 'value': value})))
    return {'challenge': token}


async def consume(conn, grant, operation, value, token, signature):
    if not isinstance(token, str) or not re.fullmatch('fdp_[A-Za-z0-9_-]{43}', token):
        raise invalid()
    verify(grant, signature, 'alcor-device-proof-v1', token, operation, value)
    row = await (await conn.execute('''DELETE FROM identity_challenges WHERE id=%s AND purpose=%s
        AND user_id=%s AND binding=%s AND payload=%s AND expires_at>clock_timestamp() RETURNING id''',
        (digest(token), PURPOSE, grant['user_id'], grant['id'], Jsonb({'operation': operation, 'value': value})))).fetchone()
    if not row:
        raise invalid()
