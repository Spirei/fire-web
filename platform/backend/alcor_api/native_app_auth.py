"""Native fire-ios grant/token semantics; independent of legacy backend availability."""
import json
import re
import secrets
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

from .security import Identity, digest

CLIENT='fire-ios'
REDIRECT='com.fire.app:/oauth/callback'
BASE_SCOPE='portfolio.read portfolio.write'
ACCOUNT_SESSION='native-sync-v1'
REFRESH_ATTEMPT_HEADER = 'x-alcor-refresh-attempt'
APP_GRANT_IDLE_DAYS = 90
APP_GRANT_MAX_DAYS = 180
SELF_CREDENTIALS='account.self-credentials'
ACCOUNT_SCOPES=frozenset({
    SELF_CREDENTIALS,
    'assets.read', 'positions.read', 'cash.read', 'orders.read',
    'profile.write', 'feed.read', 'feed.write', 'resources.read', 'resources.write',
})


def account_session_scope(scope):
    granted = set(scope.split())
    if not set(BASE_SCOPE.split()) <= granted:
        return scope
    return ' '.join((*scope.split(), *sorted(ACCOUNT_SCOPES - granted)))

SCOPES=set(BASE_SCOPE.split())|{SELF_CREDENTIALS,'assets.read','positions.read','cash.read','orders.read','orders.write','orders.cancel','profile.write','feed.read','feed.write','security.read','security.write','resources.read','resources.write'}


def parse_scopes(value):
    if not isinstance(value,str) or len(value)>512:raise HTTPException(400,'请求权限无效')
    scopes=list(dict.fromkeys(value.split()))
    if not scopes or not set(scopes)<=SCOPES or 'portfolio.read' not in scopes:
        raise HTTPException(403,'不支持的授权范围')
    for prefix in ('feed','security','resources'):
        if prefix+'.write' in scopes and prefix+'.read' not in scopes:raise HTTPException(403,'不支持的授权范围')
    return ' '.join(scopes)


def opaque(prefix):return prefix+secrets.token_urlsafe(32)


async def security_stamp(conn,user):
    factor=await (await conn.execute('SELECT source_stamp,totp_enabled,totp_secret_ciphertext FROM identity_security WHERE user_id=%s',(user['id'],))).fetchone()
    if factor and factor['source_stamp']:return factor['source_stamp']
    return digest(f'{user["password_hash"]}:{int(bool(factor and factor["totp_enabled"]))}:{factor["totp_secret_ciphertext"] if factor else ""}')


async def token_pair(conn,grant_id):
    access,refresh=opaque('fat_'),opaque('frt_')
    await conn.execute("""WITH issued AS (
        INSERT INTO identity_app_access_tokens(token_hash,grant_id,expires_at)
        VALUES(%s,%s,clock_timestamp()+interval '15 minutes') RETURNING grant_id
    ) INSERT INTO identity_app_refresh_tokens(token_hash,grant_id)
      SELECT %s,grant_id FROM issued""", (digest(access), grant_id, digest(refresh)))
    return {'access_token':access,'refresh_token':refresh,'token_type':'Bearer','expires_in':900,'grant_id':grant_id}


async def prune_grants(conn, user_id, preserve_grant_id=None):
    slots = 19 - int(preserve_grant_id is not None)
    old=await (await conn.execute('''SELECT id FROM identity_app_grants WHERE user_id=%s
        AND pending_until IS NULL AND (%s::text IS NULL OR id<>%s)
        ORDER BY created_at DESC,id DESC OFFSET %s''',(user_id,preserve_grant_id,preserve_grant_id,slots))).fetchall()
    if old:await conn.execute('DELETE FROM identity_app_grants WHERE id=ANY(%s)',([row['id'] for row in old],))


async def issue_grant(conn,user,scope,device_name,passkey_id=None,preserve_grant_id=None,*,approval_key=None,pending_until=None,activation_hash=None):
    scope=parse_scopes(scope);now=datetime.now(UTC)
    await consent_descriptor(conn,user)
    if pending_until is None:await prune_grants(conn,user['id'],preserve_grant_id)
    grant_id=opaque('fg_')
    await conn.execute('''INSERT INTO identity_app_grants(id,user_id,client_id,scope,device_name,security_stamp,session_version,passkey_id,created_at,last_used_at,expires_at,
        approval_public_key,pending_until,qr_activation_hash)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',(grant_id,user['id'],CLIENT,scope,device_name,await security_stamp(conn,user),user['session_version'],passkey_id,now,now,now+timedelta(days=APP_GRANT_IDLE_DAYS),approval_key,pending_until,activation_hash))
    return {**await token_pair(conn,grant_id),'scope':scope}


_GRANT_PROOF = f'''SELECT g.*,u.username,u.email,u.password_hash,u.role,u.active,u.session_version AS current_version,
        g.pending_until IS NULL AND g.expires_at>clock_timestamp() AND g.created_at+interval '{APP_GRANT_MAX_DAYS} days'>clock_timestamp() AS valid,
        s.source_stamp,s.totp_enabled,s.totp_secret_ciphertext,s.user_id AS security_present,
        (g.passkey_id IS NULL OR EXISTS(
          SELECT 1 FROM identity_passkeys p WHERE p.id=g.passkey_id AND p.user_id=g.user_id)) AS passkey_present
        FROM identity_app_grants g JOIN users u ON u.id=g.user_id
        LEFT JOIN identity_security s ON s.user_id=u.id'''


def grant_proof_valid(row):
    """One query carries every grant, user, factor and passkey fact."""
    if (not row or not row['valid'] or row['revoked_at'] or not row['active']
            or row['session_version']!=row['current_version']):return False
    factor=row['security_present'] is not None
    # A present factor with no stored secret digests as the literal None, while
    # a user without a factor row digests as an empty string.
    secret=row['totp_secret_ciphertext'] if factor else ''
    stamp=row['source_stamp'] or digest(
        f'{row["password_hash"]}:{int(bool(factor and row["totp_enabled"]))}:{secret}'
    )
    return row['security_stamp']==stamp and row['passkey_present']


async def active_grant(conn,grant_id,*,lock=False,shared=False,rotating=False):
    predicate,params='g.id=%s',(grant_id,)
    if lock or shared:
        # Sync and broker readers already hold the owner before their grant.
        # A joined FOR UPDATE can instead lock g first and then wait for u,
        # deadlocking those readers. Establish the same explicit row order for
        # every native proof, including token rotation and consent operations.
        # Rotation updates the grant and refresh token, never the user.
        mode='SHARE' if shared or rotating else 'UPDATE'
        owner=await(await conn.execute(
            'SELECT id FROM users WHERE id=(SELECT user_id FROM identity_app_grants WHERE id=%s) FOR '+mode,
            (grant_id,),
        )).fetchone()
        if not owner:return None
        # The first lookup is only a lock target, never authorization. Reject
        # a changed relationship instead of locking an unverified second owner.
        predicate+=' AND g.user_id=%s'
        params+=(owner['id'],)
    grant_lock = ' FOR SHARE OF g' if shared else ' FOR UPDATE OF g' if lock else ''
    row=await (await conn.execute(_GRANT_PROOF+' WHERE '+predicate+grant_lock,params)).fetchone()
    return row if grant_proof_valid(row) else None


async def authenticate(conn,token,scope=None,*,lock=False,shared=False):
    if not re.fullmatch(r'fat_[A-Za-z0-9_-]{43}',token):raise HTTPException(401,'需要有效的 App 连接')
    hashed = digest(token)
    proof = _GRANT_PROOF + ''' JOIN identity_app_access_tokens t ON t.grant_id=g.id
        WHERE t.token_hash=%s AND t.expires_at>clock_timestamp()'''
    if lock or shared:
        # Resolve the token and lock only its owner in the first statement.
        # The second statement locks the same grant after its owner and
        # rechecks the exact token, including expiry during the owner wait.
        mode = 'SHARE' if shared else 'UPDATE'
        target = await (await conn.execute('''
            SELECT g.id AS grant_id, u.id AS owner_id
            FROM identity_app_access_tokens t JOIN identity_app_grants g ON g.id=t.grant_id
            JOIN users u ON u.id=g.user_id
            WHERE t.token_hash=%s AND t.expires_at>clock_timestamp()
        ''' + f' FOR {mode} OF u', (hashed,))).fetchone()
        grant = None if target is None else await (await conn.execute(
            proof + f' AND g.id=%s AND g.user_id=%s FOR {mode} OF g,u',
            (hashed, target['grant_id'], target['owner_id']),
        )).fetchone()
    else:
        grant = await (await conn.execute(proof, (hashed,))).fetchone()
    if not grant_proof_valid(grant):raise HTTPException(401,'连接已失效，请重新连接')
    if scope and scope not in grant['scope'].split():raise HTTPException(403,'连接缺少此操作的授权范围')
    from .request_activity import bind_account
    bind_account(grant['user_id'])
    return grant


def refresh_receipt_cipher(refresh, attempt):
    # The random attempt secret is held by the client. The database stores
    # only its hash and authenticated ciphertext, never the returned tokens.
    return AESGCM(bytes.fromhex(digest(f'fire-ios-refresh-v1:{refresh}:{attempt}')))


async def recovered_rotation(conn, row, grant, refresh, attempt):
    receipt = row['rotation_receipt']
    if receipt is None:
        # A delayed retry of the exact attempt cannot revoke a newer rotation.
        return None
    nonce, ciphertext = receipt[:12], receipt[12:]
    result = json.loads(refresh_receipt_cipher(refresh, attempt).decrypt(
        nonce, ciphertext, grant['id'].encode(),
    ))
    expiration = await (await conn.execute('''SELECT greatest(0,floor(
        extract(epoch FROM expires_at-clock_timestamp())))::int AS remaining
        FROM identity_app_access_tokens WHERE token_hash=%s AND grant_id=%s''',
        (digest(result['access_token']), grant['id']))).fetchone()
    # The client can save the valid successor refresh token and immediately
    # renew again if the original access token has aged out.
    result['expires_in'] = expiration['remaining'] if expiration else 0
    return result


async def rotate(conn,client_id,refresh,*,account_session=False,attempt=None):
    if client_id!=CLIENT or not re.fullmatch(r'frt_[A-Za-z0-9_-]{43}',refresh):return None
    token_hash=digest(refresh)
    candidate=await (await conn.execute('SELECT grant_id FROM identity_app_refresh_tokens WHERE token_hash=%s',(token_hash,))).fetchone()
    # Issuing or revoking a grant locks its owner before deleting grants and their
    # dependent tokens. Use the same order, then reread the exact refresh token.
    grant=await active_grant(conn,candidate['grant_id'],lock=True,rotating=True) if candidate else None
    if not grant:return None
    row=await (await conn.execute('''SELECT used_at,rotation_attempt_hash,rotation_receipt
        FROM identity_app_refresh_tokens WHERE token_hash=%s AND grant_id=%s FOR UPDATE''',
        (token_hash,grant['id']))).fetchone()
    if not row:return None
    attempt_hash = digest(attempt) if attempt else None
    if row['used_at']:
        if attempt_hash and row['rotation_attempt_hash'] and secrets.compare_digest(attempt_hash, row['rotation_attempt_hash']):
            return await recovered_rotation(conn, row, grant, refresh, attempt)
        await conn.execute('UPDATE identity_app_grants SET revoked_at=clock_timestamp() WHERE id=%s',(grant['id'],))
        return None
    scope = account_session_scope(grant['scope']) if account_session else grant['scope']
    if scope != grant['scope']:
        # Access tokens created under the previous policy cannot inherit the
        # expanded grant. The new pair is issued after this change commits.
        await conn.execute('DELETE FROM identity_app_access_tokens WHERE grant_id=%s', (grant['id'],))
    await conn.execute("""UPDATE identity_app_grants SET scope=%s,
        expires_at=LEAST(created_at+(%s * interval '1 day'),clock_timestamp()+(%s * interval '1 day')),
        last_used_at=clock_timestamp() WHERE id=%s""", (scope, APP_GRANT_MAX_DAYS, APP_GRANT_IDLE_DAYS, grant['id']))
    result = {**await token_pair(conn,grant['id']),'scope':scope}
    receipt = None
    if attempt:
        nonce = secrets.token_bytes(12)
        receipt = nonce + refresh_receipt_cipher(refresh, attempt).encrypt(
            nonce, json.dumps(result).encode(), grant['id'].encode(),
        )
    await conn.execute('''UPDATE identity_app_refresh_tokens SET rotation_receipt=NULL
        WHERE grant_id=%s AND rotation_receipt IS NOT NULL''', (grant['id'],))
    await conn.execute('''UPDATE identity_app_refresh_tokens
        SET used_at=clock_timestamp(),rotation_attempt_hash=%s,rotation_receipt=%s WHERE token_hash=%s''',
        (attempt_hash, receipt, token_hash))
    return result


async def lock_native_mutation(conn,who):
    return await lock_native_identity(conn,who)


async def lock_native_identity(conn,who,*,shared=False):
    # Reads hold the same current credential proof through commit, but do not
    # serialize independent reads. Rotation/revocation still requires UPDATE.
    grant=await authenticate(conn,who.native_access_token,lock=not shared,shared=shared)
    if grant['id']!=who.grant_id or grant['user_id']!=who.id:raise HTTPException(401,'操作授权已变化，请重新登录核对')
    if getattr(who,'required_scope',None) and who.required_scope not in grant['scope'].split():raise HTTPException(403,'连接缺少此操作的授权范围')
    return grant


def identity_from_grant(grant,token,scope=None):
    who=Identity(id=grant['user_id'],username=grant['username'],role=grant['role'],token_hash=digest(token),csrf='',expires_at=grant['expires_at'])
    who.grant_id=grant['id'];who.native_access_token=token;who.native_client=True;who.required_scope=scope
    return who

async def remember_consent(conn,user,scope):
    scope=parse_scopes(scope)
    await conn.execute('''INSERT INTO identity_app_consents(user_id,client_id,scope,security_stamp,revision,updated_at) VALUES(%s,%s,%s,%s,%s,clock_timestamp())
        ON CONFLICT(user_id,client_id) DO UPDATE SET scope=excluded.scope,security_stamp=excluded.security_stamp,revision=excluded.revision,updated_at=excluded.updated_at''',(user['id'],CLIENT,scope,await security_stamp(conn,user),opaque('fcr_')))


async def consent_descriptor(conn,user):
    stamp=await security_stamp(conn,user)
    saved=await (await conn.execute('SELECT * FROM identity_app_consents WHERE user_id=%s AND client_id=%s',(user['id'],CLIENT))).fetchone()
    if saved:return {'scope':saved['scope'] if saved['security_stamp']==stamp else BASE_SCOPE,'revision':digest(saved['revision']+stamp)}
    chosen=BASE_SCOPE
    grants=await (await conn.execute('SELECT id FROM identity_app_grants WHERE user_id=%s AND revoked_at IS NULL ORDER BY created_at DESC,id DESC',(user['id'],))).fetchall()
    for candidate in grants:
        grant=await active_grant(conn,candidate['id'])
        if not grant:continue
        try:scope=parse_scopes(grant['scope'])
        except HTTPException:continue
        if set(scope.split())-set(BASE_SCOPE.split()):chosen=scope;break
    await remember_consent(conn,user,chosen)
    return await consent_descriptor(conn,user)


async def revoke_presented_token(conn,token,request_id):
    """Revoke this native token family once; caller owns the audit transaction."""
    if not re.fullmatch(r'(fat|frt)_[A-Za-z0-9_-]{43}',token):return False
    table='identity_app_access_tokens' if token.startswith('fat_') else 'identity_app_refresh_tokens'
    found=await(await conn.execute(f'SELECT g.id,g.user_id FROM identity_app_grants g JOIN {table} t ON t.grant_id=g.id WHERE t.token_hash=%s',(digest(token),))).fetchone()
    if not found:return False
    from psycopg.errors import LockNotAvailable
    try:
        await conn.execute('SELECT id FROM users WHERE id=%s FOR NO KEY UPDATE NOWAIT',(found['user_id'],))
        await conn.execute('SELECT id FROM identity_app_grants WHERE id=%s FOR UPDATE NOWAIT',(found['id'],))
    except LockNotAvailable:
        raise HTTPException(503,'连接状态正在变化，请核对后重试') from None
    pending=await (await conn.execute('DELETE FROM identity_app_grants WHERE id=%s AND pending_until IS NOT NULL RETURNING id',(found['id'],))).fetchone()
    if pending:return True
    row=await(await conn.execute('UPDATE identity_app_grants SET revoked_at=clock_timestamp() WHERE id=%s AND revoked_at IS NULL RETURNING id,user_id',(found['id'],))).fetchone()
    if row:
        from .broker_position_transfers import purge_broker_position_transfer_previews
        await purge_broker_position_transfer_previews(conn, row['user_id'])
        from .fund_sources import purge_fund_source_previews
        await purge_fund_source_previews(conn, row['user_id'])
        await conn.execute("INSERT INTO audit_events(actor_id,action,target_id,request_id) VALUES(%s,'identity.app.revoked',%s,%s)",(row['user_id'],row['id'],request_id))
    return bool(row)
