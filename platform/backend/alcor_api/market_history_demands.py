"""Explicit bounded history intent over the existing source/worker authority."""
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from .market_authority import Authority, query_from
from .market_contract import Query, canonical, digest, series_fingerprint
from .market_worker import Bound


async def prepare(authority,who,request_id,items,days=330,*,minute=False,adjust='none',observation=False,opportunistic=False,source_revision=None):
    if type(days) is not int or not 1<=days<=3300:raise HTTPException(400,'历史期间无效')
    if adjust not in ('none','qfq','hfq'):raise HTTPException(400,'历史复权口径无效')
    if not isinstance(items,list) or not 1<=len(items)<=100:raise HTTPException(400,'历史证券数量无效')
    rid=UUID(str(request_id));operation={'action':'history.prepare','items':items,'days':days,'minute':minute,'adjust':adjust}
    if source_revision is not None:
        source_revision = UUID(str(source_revision))
        operation['sourceRevision'] = str(source_revision)
    async with authority.db.connection() as conn,conn.transaction():
        # Automatic chart observation renews source demand. Hold the current
        # write scope with shared identity proof, like quote observation; the
        # source/intent lock still serializes mutations. Explicit preparation
        # keeps its original exclusive native identity lock.
        await authority.owner_lock(
            conn, who, shared_identity=observation,
            opportunistic=not observation or opportunistic,
        )
        prior=await authority.receipt(conn,who.id,rid,operation)
        if prior:return prior
        bound=Authority(Bound(conn,authority.db.settings),policy_provider=authority.policy_provider,policies=authority.policies)
        configs=await (await conn.execute('SELECT revision FROM market_source_configs WHERE owner_id=%s',(who.id,))).fetchall()
        policies=[]
        for config in configs:
            if source_revision is not None and config['revision'] != source_revision:continue
            try:_,policy=await authority.config(conn,who.id,config['revision'])
            except HTTPException:continue
            policies.append((config['revision'],policy))
        end=datetime.now(UTC).date();begin=end-timedelta(days=7 if minute else int(days*365/252)+20)
        settled = None
        if minute and any(item['market'] == 'US' for item in items):
            local_day = datetime.now(ZoneInfo('America/New_York')).date()
            # Read only the active plan. Stop at the first unknown/missing day.
            calendar_rows = await (await conn.execute(
                """SELECT day,status FROM market_calendar_days d JOIN market_calendar_active a
                   ON a.singleton AND a.revision=d.revision WHERE market='US' AND day BETWEEN %s AND %s
                   ORDER BY day DESC""", (local_day-timedelta(days=10), local_day)
            )).fetchall()
            for offset, row in enumerate(calendar_rows):
                if row['day'] != local_day-timedelta(days=offset):
                    break
                if row['status'] in ('trading', 'half_day'):
                    if offset:
                        settled = row['day']
                    break
                if row['status'] not in ('holiday', 'weekend'):
                    break
        archive_revision = None
        if not minute:
            from .kline_archive import observe
            archive_revision = await observe(conn, who.id, items, datetime.now(UTC))
        streams=[];unavailable=[]
        for item in items:
            query=Query('price_series' if minute else 'bars',item['market'],item['code'],frame='minute' if minute else 'day',adjust=adjust if not minute and item.get('instrument','equity')=='equity' else 'none',session='ALL' if minute and item['market']=='US' else 'REGULAR',instrument=item.get('instrument','equity'),start=begin.isoformat(),through=end.isoformat()).validate()
            usable=[]
            queries={}
            for revision,policy in policies:
                candidate = query
                if minute and query.market == 'US' and policy.source == 'yahoo':
                    last = settled or datetime.now(ZoneInfo('America/New_York')).date()
                    candidate = replace(query, kind='bars', start=(last-timedelta(days=1)).isoformat(), through=last.isoformat())
                try:authority.validate_query(policy,candidate)
                except HTTPException:continue
                queries[revision] = candidate
                usable.append((revision,policy))
            if not usable:
                unavailable.append(item);continue
            revisions = [revision for revision,_ in usable]
            # Read cooldowns and terminal-empty results in one round trip per
            # item. The same revision may have facts from overlapping windows.
            outcomes = await (await conn.execute("""
                SELECT DISTINCT s.source_revision,'failed' AS outcome FROM market_streams s
                JOIN tasks t ON t.id=s.current_task_id
                WHERE s.owner_id=%s AND s.source_revision=ANY(%s)
                  AND (s.query->>'kind'=%s OR %s AND s.query->>'kind'='latest')
                  AND s.query->>'market'=%s AND s.query->>'code'=%s AND s.query->>'instrument'=%s
                  AND t.status='failed' AND t.finished_at>statement_timestamp()-interval '60 seconds'
                UNION ALL
                SELECT s.source_revision,'empty' FROM market_streams s
                JOIN tasks t ON t.id=s.current_task_id AND t.status='succeeded'
                JOIN market_coverage_receipts c ON c.task_id=t.id AND c.stream_id=s.id AND c.owner_id=s.owner_id
                WHERE %s AND s.owner_id=%s AND s.source_revision=ANY(%s) AND s.query_fingerprint=%s
                  AND c.point_count=0 AND NOT EXISTS (
                    SELECT 1 FROM market_facts f WHERE f.owner_id=s.owner_id
                      AND f.source_revision=s.source_revision AND f.series_fingerprint=%s)
            """, (who.id,revisions,query.kind,minute,query.market,query.code,query.instrument,
                  not minute,who.id,revisions,digest(asdict(query)),series_fingerprint(query)))).fetchall()
            empty = {row['source_revision'] for row in outcomes if row['outcome']=='empty'}
            usable = [candidate for candidate in usable if candidate[0] not in empty]
            if not usable:
                unavailable.append(item)
                continue
            failed = {row['source_revision'] for row in outcomes if row['outcome']=='failed'}
            usable = [candidate for candidate in usable if candidate[0] not in failed] or usable
            # Reuse the existing authorized history rather than introducing a
            # parallel series every time a page is reopened.
            existing=await (await conn.execute("SELECT source_revision FROM market_streams WHERE owner_id=%s AND source_revision=ANY(%s) AND query->>'kind'=%s AND query->>'frame'=%s AND query->>'adjust'=%s AND query->>'session'=%s AND query->>'market'=%s AND query->>'code'=%s AND query->>'instrument'=%s ORDER BY id LIMIT 1",(who.id,[v[0] for v in usable],query.kind,query.frame,query.adjust,query.session,query.market,query.code,query.instrument))).fetchone()
            # Whole-series US backfills require bounded calendar pages. A
            # recent completed Futu stream must not pin every long repair to
            # the same partially collected history when Yahoo is licensed.
            bulk = [v for v in usable if v[1].source == 'yahoo'] if (
                not minute and days >= 330 and query.market == 'US' and query.adjust == 'qfq'
                and source_revision is None
            ) else []
            archive = [v for v in usable if v[0] == archive_revision and v[1].source == 'futu'
                       and query.instrument == 'equity' and query.adjust == 'none']
            if archive:
                usable = archive
            elif bulk:
                usable = bulk
            elif existing:
                usable = [v for v in usable if v[0] == existing['source_revision']]
            else:
                order=getattr(authority.db.settings,'_legacy_quote_order',None) or ['futu','tencent','eastmoney','yahoo']
                usable.sort(key=lambda row:order.index(row[1].source) if row[1].source in order else 99)
                usable=[v for v in usable if v[1].source==usable[0][1].source]
            if len(usable)!=1:raise HTTPException(409,'历史来源不唯一，请先核对行情源配置')
            revision,policy=usable[0]
            query=queries[revision]
            if archive:
                from .kline_archive import clock, reusable_stream
                cached = await reusable_stream(conn, who.id, revision, query, days, clock(authority))
                if cached:
                    streams.append(str(cached))
                    continue
            if settled and query.market == 'US' and policy.source == 'futu':
                historical = replace(query, kind='bars', start=(settled-timedelta(days=1)).isoformat(),
                                     through=settled.isoformat()).validate()
                try:
                    authority.validate_query(policy, historical)
                except HTTPException:
                    pass
                else:
                    query = historical
            stream=await (await conn.execute('SELECT s.id,t.status FROM market_streams s LEFT JOIN tasks t ON t.id=s.current_task_id WHERE s.owner_id=%s AND s.source_revision=%s AND s.query_fingerprint=%s',(who.id,revision,digest(asdict(query))))).fetchone()
            if stream and (stream['status'] in ('queued','running') or (not minute or settled and query.kind == 'bars') and stream['status']=='succeeded'):
                streams.append(str(stream['id']));continue
            principal=str(getattr(who,'grant_id',None) or 'web:'+who.token_hash)
            old=await (await conn.execute('SELECT revision FROM market_demands WHERE owner_id=%s AND stream_id=%s AND principal=%s',(who.id,stream['id'],principal))).fetchone() if stream else None
            result=await bound.demand(who,uuid5(rid,'history:'+str(revision)+canonical(asdict(query))),revision,asdict(query),old['revision'] if old else 0,observed=True)
            streams.append(result['streamId'])
        return await authority.save_receipt(conn,who.id,rid,operation,{'requestId':str(rid),'purpose':'history.prepare','state':'accepted','streams':streams,'unavailable':unavailable})


async def progress(authority,who,request_id):
    """Observe the original intent; never renew demand or retry a provider here."""
    async with authority.db.connection() as conn,conn.transaction():
        await conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        await authority.authorize_read(conn,who)
        saved=await authority.receipt(conn,who.id,UUID(str(request_id)))
        if not saved or saved.get('purpose')!='history.prepare':raise HTTPException(404,'本人历史采集请求不存在')
        identifiers=[UUID(value) for value in saved['streams']]
        rows=await (await conn.execute('SELECT s.id,s.source_revision,s.query,t.status,c.point_count FROM market_streams s LEFT JOIN tasks t ON t.id=s.current_task_id LEFT JOIN market_coverage_receipts c ON c.task_id=t.id AND c.owner_id=s.owner_id AND c.stream_id=s.id WHERE s.owner_id=%s AND s.id=ANY(%s)',(who.id,identifiers))).fetchall() if identifiers else []
        if len(rows)!=len(set(identifiers)):raise HTTPException(409,'历史采集范围已变化')
        unavailable = list(saved['unavailable'])
        for row in rows:
            _,policy=await authority.config(conn,who.id,row['source_revision'])
            query = query_from(row['query'])
            authority.validate_query(policy,query)
            if query.frame == 'day' and row['status'] == 'succeeded' and row['point_count'] == 0:
                existing = await (await conn.execute("""SELECT 1 FROM market_facts WHERE owner_id=%s
                    AND source_revision=%s AND series_fingerprint=%s LIMIT 1""",
                    (who.id,row['source_revision'],series_fingerprint(query)))).fetchone()
                if not existing:
                    unavailable.append({'market':query.market,'code':query.code,'instrument':query.instrument})
        pending=any(row['status'] in (None,'queued','running','cancel_requested') for row in rows)
        # A source job can reach its terminal page successfully while the
        # requested history preparation yields no readable series. Existing
        # Apps issue a new authorized preparation on this signal. Once every
        # eligible revision is exhausted, the next receipt lists unavailable
        # items without starting new jobs or asking the App to retry again.
        failed = (any(row['status'] in ('failed','cancelled') for row in rows)
                  or len(unavailable) > len(saved['unavailable']))
        return {'requestId':str(request_id),'pending':pending,'failed':failed,'unavailable':unavailable,
                'state':'pending' if pending else 'failed' if failed else 'complete',
                'streams':[{'id':str(row['id']),'state':row['status'] or 'pending'} for row in rows]}
