"""Register a batch of latest-price observations under the caller's owner lock."""
from dataclasses import asdict
from uuid import uuid4, uuid5

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .market_authority import query_from
from .market_contract import canonical, digest
from .security import lock_read_identity


async def observe_batch(conn, authority, who, request_id, targets, session):
    """Keep child receipts, exact lease revisions and source cadence atomic."""
    if not targets:
        return set()
    principal = str(getattr(who, 'grant_id', None) or 'web:'+who.token_hash)
    revisions, desired = zip(*targets)
    rows = await (await conn.execute("""
        SELECT w.n,s.id,s.query,d.revision,d.expires_at,d.session_version,
            d.revoked_at IS NULL AND d.expires_at>clock_timestamp() AND d.hot_until>clock_timestamp() AS hot,
            d.revoked_at IS NULL AND d.expires_at>clock_timestamp() AND d.hot_until>clock_timestamp()+interval '60 seconds' AS fresh,
            u.session_version AS current_version,t.status,j.state
        FROM unnest(%s::uuid[],%s::text[],%s::text[],%s::text[],%s::text[]) WITH ORDINALITY
             AS w(revision,market,code,instrument,session,n)
        JOIN users u ON u.id=%s
        LEFT JOIN LATERAL (SELECT id,query,current_task_id FROM market_streams
            WHERE owner_id=u.id AND source_revision=w.revision AND query->>'kind'='latest'
              AND query->>'market'=w.market AND query->>'code'=w.code
              AND query->>'instrument'=w.instrument AND (%s OR query->>'session'=w.session)
            FOR UPDATE) s ON true
        LEFT JOIN LATERAL (SELECT revision,expires_at,session_version,revoked_at,hot_until FROM market_demands
            WHERE owner_id=u.id AND stream_id=s.id AND principal=%s FOR UPDATE) d ON true
        LEFT JOIN tasks t ON t.id=s.current_task_id
        LEFT JOIN market_data_jobs j ON j.task_id=t.id ORDER BY w.n
    """,(list(revisions),[q.market for q in desired],[q.code for q in desired],
         [q.instrument for q in desired],[q.session for q in desired],who.id,session is None,principal))).fetchall()
    if len(rows) != len(targets):
        raise HTTPException(409,'该证券存在多个采集口径，请先明确需求范围')

    if any(row['revision'] is None for row in rows):
        active = await (await conn.execute("""SELECT DISTINCT s.query->>'market' AS market,
            s.query->>'code' AS code,s.query->>'instrument' AS instrument
            FROM market_demands d JOIN market_streams s ON s.owner_id=d.owner_id AND s.id=d.stream_id
            WHERE d.owner_id=%s AND d.revoked_at IS NULL AND d.expires_at>clock_timestamp()
              AND s.query->>'kind'='latest'""",(who.id,))).fetchall()
        occupied = {(r['market'],r['code'],r['instrument']) for r in active}
        if len(occupied | {(q.market,q.code,q.instrument) for q in desired}) > 256:
            # The established single-demand path handles LRU eviction and protected demands.
            return None

    new_streams, renew, wake, children = [], [], [], []
    expires = {}
    policies = {}
    for (revision, requested), row in zip(targets,rows):
        if revision not in policies:
            _, policies[revision] = await authority.config(conn,who.id,revision)
        query = query_from(row['query']) if row['id'] else requested
        authority.validate_query(policies[revision],query)
        wire = asdict(query)
        stream = row['id'] or uuid4()
        if not row['id']:
            new_streams.append({'id':str(stream),'revision':str(revision),'hash':digest(wire),'query':wire})
        child = uuid5(request_id,'subscription:'+str(revision)+':'+canonical(wire))
        expected = row['revision'] or 0
        op = {'action':'demand.register','sourceRevision':str(revision),'query':wire,
              'expectedRevision':expected,'observation':True}
        children.append((child,stream,digest(op)))
        sleeping = row['state']=='sleeping'
        same_session = row['session_version']==row['current_version']
        healthy = row['status'] is None or row['status'] in ('queued','running') and not sleeping
        if row['fresh'] and same_session and healthy:
            expires[stream] = (expected,row['expires_at'])
        else:
            renew.append(stream)
        if not row['hot'] or not same_session or sleeping:
            wake.append(stream)

    child_ids = [child for child,_,_ in children]
    prior = await (await conn.execute("""SELECT 1 FROM market_data_operations WHERE owner_id=%s AND request_id=ANY(%s)
        UNION ALL SELECT 1 FROM market_diagnostic_admissions WHERE owner_id=%s AND request_id=ANY(%s) LIMIT 1""",
        (who.id,child_ids,who.id,child_ids))).fetchone()
    if prior:
        # Delegate replay/conflicting explicit UUIDs before any mutation.
        return None
    if new_streams:
        await conn.execute("""INSERT INTO market_streams(owner_id,source_revision,id,query_fingerprint,query)
            SELECT %s,v.revision,v.id,v.hash,v.query FROM jsonb_to_recordset(%s) v(id uuid,revision uuid,hash text,query jsonb)""",
            (who.id,Jsonb(new_streams)))
    if renew:
        leases = await (await conn.execute("""INSERT INTO market_demands(owner_id,stream_id,principal,native_grant_id,
            session_version,expires_at,hot_until,origin,revoked_at)
            SELECT u.id,v.id,%s,%s,u.session_version,clock_timestamp()+interval '7 days',
                   clock_timestamp()+interval '90 seconds','client',NULL
            FROM users u CROSS JOIN unnest(%s::uuid[]) v(id) WHERE u.id=%s
            ON CONFLICT(owner_id,stream_id,principal) DO UPDATE SET revision=market_demands.revision+1,
              session_version=excluded.session_version,expires_at=excluded.expires_at,
              hot_until=excluded.hot_until,revoked_at=NULL RETURNING stream_id,revision,expires_at""",
            (principal,getattr(who,'grant_id',None),renew,who.id))).fetchall()
        expires.update({r['stream_id']:(r['revision'],r['expires_at']) for r in leases})
        await conn.execute("""UPDATE market_streams SET demand_generation=demand_generation+1,
            next_due=CASE WHEN id=ANY(%s::uuid[]) THEN least(next_due,clock_timestamp()) ELSE next_due END
            WHERE owner_id=%s AND id=ANY(%s)""",(wake,who.id,renew))
    receipts = []
    for child,stream,fingerprint in children:
        version,expiry=expires[stream]
        receipts.append({'id':str(child),'fingerprint':fingerprint,'result':{
            'requestId':str(child),'streamId':str(stream),'revision':version,'revoked':False,
            'expiresAt':expiry.isoformat(),'collection':'worker_pending','observation':True}})
    await conn.execute("""INSERT INTO market_data_operations(owner_id,request_id,fingerprint,result)
        SELECT %s,v.id,v.fingerprint,v.result FROM jsonb_to_recordset(%s) v(id uuid,fingerprint text,result jsonb)""",
        (who.id,Jsonb(receipts)))
    # A grant can expire while SQL is awaiting I/O. Verify the entire group
    # before its enclosing transaction publishes any new lease or receipt.
    await lock_read_identity(conn, who, require_admin=False)
    for revision in policies:
        await authority.config(conn,who.id,revision)
    return set(expires)
