"""Owner subscription intent over the same PG demands; no source collection in HTTP."""

import re
from dataclasses import asdict
from uuid import UUID, uuid5

from fastapi import HTTPException
from psycopg import Rollback

from .card_preferences import JS_WHITESPACE
from .market_authority import Authority, active_demands, query_from
from .market_contract import MARKETS, Query, canonical, public_items
from .market_pool_reads import PoolReads
from .market_worker import Bound


def subscription_items(raw,*,remove=False):
    if remove and isinstance(raw,dict) and set(raw)=={"all"} and raw.get("all") is True:return None
    if not isinstance(raw,dict) or set(raw)!={"items"} or not isinstance(raw["items"],list) or not 1<=len(raw["items"])<=100:
        raise HTTPException(400,"请提供 1 至 100 个有效的 market / code")
    for value in raw["items"]:
        if not isinstance(value,dict) or set(value)!={"market","code"} or value.get("market") not in MARKETS or not isinstance(value.get("code"),str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}",value["code"].strip(JS_WHITESPACE)):
            raise HTTPException(400,"请提供 1 至 100 个有效的 market / code")
    items=public_items(raw["items"])
    if not items:raise HTTPException(400,"请提供 1 至 100 个有效的 market / code")
    return sorted(({"market":row["market"],"code":row["code"]} for row in items),key=lambda row:(row["market"],row["code"]))


class Subscriptions:
    def __init__(self,authority):self.authority,self.db=authority,authority.db

    @staticmethod
    async def current_role(conn, who, identity):
        """Reuse the role already returned by the identity lock on hot paths."""
        role = identity.get('role') if isinstance(identity, dict) else None
        if role is None:
            row = await (await conn.execute('SELECT role FROM users WHERE id=%s', (who.id,))).fetchone()
            role = row['role'] if row else None
        return role

    @staticmethod
    def query(item, instrument=None, session=None, policy=None):
        return Query('latest', item['market'], item['code'],
                     instrument=instrument or ('asset' if item['market'] == 'ASSET' else 'equity'),
                     session=(session or 'REGULAR') if item['market']=='US' and (policy is None or policy.source=='futu' or policy.source=='yahoo' and session in ('PRE','AFTER')) else 'REGULAR').validate()

    async def approved_sources(self,conn,who):
        return await self.authority.approved_sources(conn, who.id)

    async def source(self,conn,who,items,selected,source_preference=None,instrument=None,session=None,*,configs=None,batch_cooldowns=None):
        if selected is not None:
            _,policy=await self.authority.config(conn,who.id,selected)
            if not {item["market"] for item in items}<=set(policy.markets) or "latest" not in policy.purposes:raise HTTPException(403,"当前来源许可未覆盖此市场")
            for item in items:
                self.authority.validate_query(policy,self.query(item,instrument,session,policy))
            return selected
        approved, families, sessions = [], {}, {}
        for revision,policy in configs if configs is not None else await self.approved_sources(conn,who):
            if {item["market"] for item in items}<=set(policy.markets) and "latest" in policy.purposes:
                try:
                    for item in items:
                        query = self.query(item, instrument, session, policy)
                        self.authority.validate_query(policy, query)
                except (HTTPException,ValueError):continue
                if source_preference in ("futu","tencent")and any(item["market"]!="ASSET"for item in items)and policy.source!=source_preference:continue
                approved.append(revision)
                families[revision] = policy.source
                if len(items) == 1:
                    sessions[revision] = query.session
        if source_preference=="auto"and approved:
            base_order = getattr(self.db.settings, "_legacy_quote_order", None) or ["futu", "tencent", "eastmoney", "yahoo"]
            order = [*base_order, *([] if "hithink" in base_order else ["hithink"])]
            # A refused or failed security must not permanently pin an entire
            # market to that provider. Retry the preferred source after 60s;
            # other currently approved sources may serve that security now.
            cooling = set()
            if len(items) == 1:
                item = items[0]
                if batch_cooldowns is None:
                    from .market_source_failures import recent_failed_sources
                    cooling = await recent_failed_sources(conn, who.id, approved, item['market'], item['code'], self.query(item,instrument,session).instrument)
                else:
                    cooling = batch_cooldowns.get((item['market'], item['code']), set())
            usable = [revision for revision in approved if (revision, sessions.get(revision)) not in cooling] or approved
            for provider in ("futu", *(provider for provider in order if provider != "futu")):
                prioritized = [r for r in usable if families[r] == provider]
                if prioritized:
                    approved = prioritized
                    break
        if not approved:raise HTTPException(503,"本人行情来源尚未配置或未获当前许可")
        if len(approved)!=1:raise HTTPException(409,"存在多个行情来源，请明确选择当前来源版本")
        return approved[0]

    async def fastest_plan(self, conn, who, items, configs, session, instrument):
        from .market_source_failures import cooldowns_for_demands
        from .market_source_speed import RANKED_PROVIDERS, read_samples, score

        samples = await read_samples(conn, who.id)
        futu_revisions = [revision for revision, policy in configs if policy.source == "futu"]
        futu_cooldowns = await cooldowns_for_demands(conn, who.id, futu_revisions, [
            (item["market"], item["code"], instrument or "equity")
            for item in items if item["market"] != "ASSET"
        ])
        rows = await (await conn.execute(
            """SELECT s.query->>'market' AS market,s.query->>'code' AS code,s.query->>'session' AS session,s.source_revision,f.sequence
                 FROM unnest(%s::text[],%s::text[]) AS requested(market,code)
                 JOIN market_streams s ON s.owner_id=%s AND s.query->>'kind'='latest'
                    AND (s.query->>'market',s.query->>'code')=(requested.market,requested.code)
                 JOIN LATERAL (
                    SELECT f.sequence FROM market_facts f WHERE f.owner_id=s.owner_id AND f.stream_id=s.id
                       AND f.source_time BETWEEN clock_timestamp()-interval '90 seconds' AND clock_timestamp()+interval '5 seconds'
                       AND f.contents->>'cached' IS DISTINCT FROM 'true'
                    ORDER BY f.source_time DESC,f.sequence DESC LIMIT 1
                 ) f ON true
                 WHERE s.source_revision=ANY(%s)""",
            ([item["market"] for item in items], [item["code"] for item in items], who.id,
             [revision for revision, _ in configs]),
        )).fetchall()
        ready = {}
        for row in rows:
            key = row["market"], row["code"], row["source_revision"], row["session"]
            ready[key] = min(row["sequence"], ready.get(key, row["sequence"]))
        plan = {}
        cold_budget = 24
        for item in items:
            market, code = item["market"], item["code"]
            if market == "ASSET":
                try:
                    plan[market, code] = [await self.source(conn, who, [item], None, "auto", instrument, session, configs=configs)]
                except HTTPException:
                    plan[market, code] = []
                continue
            choices = {}
            ambiguous = set()
            for revision, policy in configs:
                if policy.source not in RANKED_PROVIDERS or market not in policy.markets or "latest" not in policy.purposes:
                    continue
                try:
                    query = self.query(item, instrument, session, policy)
                    self.authority.validate_query(policy, query)
                except (HTTPException, ValueError):
                    continue
                if policy.source in choices:
                    ambiguous.add(policy.source)
                choices[policy.source] = (revision, score(samples, revision, market, query.session), query.session)
            available = {
                provider: value for provider, value in choices.items()
                if provider not in ambiguous and (market, code, value[0], value[2]) not in futu_cooldowns
            }
            ranked = sorted(available.values(),
                            key=lambda value: (value[1] is None, value[1] or (0, 0), str(value[0])))
            ranked_revisions = [revision for revision, _, _ in ranked]
            stable = next((revision for revision, sample, _ in ranked if sample is not None), None)
            current = [(ready[market, code, revision, kind], revision) for revision, _, kind in ranked
                       if (market, code, revision, kind) in ready]
            if current:
                # Keep an already-ready source working while the measured leader warms up.
                selected = [min(current)[1]]
                if stable is not None and stable not in selected:
                    selected.append(stable)
            elif cold_budget > 0 and len(ranked_revisions) > 1:
                selected = ranked_revisions
                cold_budget -= 1
            else:
                selected = ranked_revisions[:1]
            # Both batch readers prefer a fresh licensed Futu observation.
            # Keep requesting it once its cooldown ends, even when the backup
            # is already serving quotes and wins the measured speed ranking.
            futu = available.get("futu")
            if futu is not None and futu[0] not in selected:
                selected.insert(0, futu[0])
            plan[market, code] = selected
        return plan

    async def hot_observation(self, conn, who, items, selected, session, source_preference, instrument):
        """Renew an already-hot licensed demand without per-item registration."""
        if not items:
            return None
        try:
            revision = selected
            if revision is None:
                revision = await self.source(conn, who, items, None, source_preference, instrument, session)
            _, policy = await self.authority.config(conn, who.id, revision)
        except (HTTPException, ValueError, TypeError):
            return None
        if "latest" not in policy.purposes:
            return None
        pairs = sorted({(item["market"], item["code"]) for item in items})
        principal = str(getattr(who, "grant_id", None) or "web:" + who.token_hash)
        rows = await (await conn.execute(
            """SELECT s.id,s.query FROM market_streams s
               JOIN market_demands d ON d.owner_id=s.owner_id AND d.stream_id=s.id
               JOIN users u ON u.id=d.owner_id
               LEFT JOIN tasks t ON t.id=s.current_task_id
               LEFT JOIN market_data_jobs j ON j.task_id=t.id
               WHERE s.owner_id=%s AND s.source_revision=%s AND d.principal=%s
                 AND d.revoked_at IS NULL AND d.expires_at>clock_timestamp()
                 AND d.hot_until>clock_timestamp() AND d.session_version=u.session_version AND u.active
                 AND s.query->>'kind'='latest'
                 AND (t.id IS NULL OR (t.status IN ('queued','running') AND COALESCE(j.state,'')<>'sleeping'))
                 AND (s.query->>'market',s.query->>'code') IN
                     (SELECT * FROM unnest(%s::text[],%s::text[]))""",
            (who.id, revision, principal, [market for market, _ in pairs], [code for _, code in pairs]),
        )).fetchall()
        if not rows:
            return None
        # Query is immutable and includes instrument, session, and frame. Match
        # complete queries while validating each requested security only once.
        desired_pairs = {}
        for item in items:
            try:
                desired = self.query(item, instrument, session, policy)
            except (HTTPException, ValueError):
                continue
            desired_pairs[desired] = (item["market"], item["code"])
        matches = {}
        for row in rows:
            try:
                stored = query_from(row["query"])
            except (ValueError, TypeError, KeyError):
                continue
            pair = desired_pairs.get(stored)
            if pair is not None:
                matches.setdefault(pair, set()).add(row["id"])
        if set(matches) != set(pairs):
            return None
        streams = sorted({stream_id for ids in matches.values() for stream_id in ids}, key=str)
        await conn.execute(
            """UPDATE market_demands SET hot_until=clock_timestamp()+interval '90 seconds',
               expires_at=clock_timestamp()+interval '7 days'
               WHERE owner_id=%s AND principal=%s AND stream_id=ANY(%s)
                 AND revoked_at IS NULL AND expires_at>clock_timestamp()""",
            (who.id, principal, streams),
        )
        return {"affectedStreams": len(streams), "collection": "worker_pending"}

    async def mutate(self,who,request_id,items,*,remove=False,selected=None,observe=False,legacy_generated=False,source_preference=None,instrument=None,session=None, skip_unavailable=False):
        if instrument not in (None,'equity','index','asset'):
            raise HTTPException(400,'行情证券类型无效')
        if session not in (None,'REGULAR','PRE','AFTER','OVERNIGHT'):raise HTTPException(400,'行情时段无效')
        request_id=UUID(str(request_id));selected=UUID(str(selected)) if selected is not None else None
        operation={"action":"subscriptions.remove" if remove else "subscriptions.observe" if observe else "subscriptions.register","items":items,"sourceRevision":str(selected) if selected else None}
        if instrument is not None:operation['instrument']=instrument
        if session is not None:operation['session']=session
        if skip_unavailable:operation['availableSourcesOnly']=True
        async with self.db.connection() as conn,conn.transaction() as transaction:
            if observe and legacy_generated and not remove:
                # An immutable accepted receipt needs current credential proof,
                # not the Worker's exclusive source/intent mutation lock.
                from .security import lock_read_identity
                identity=await lock_read_identity(conn,who,require_admin=False)
                if await self.current_role(conn,who,identity)!=who.role:raise HTTPException(403,'账号权限已变化')
                previous=await self.authority.receipt(conn,who.id,request_id,operation)
                if previous:
                    if transaction.savepoint_name:
                        return previous,True
                    # Only identity locks were acquired. Release them without
                    # a durable commit. Psycopg consumes this at context exit.
                    raise Rollback(transaction)
            identity=await self.authority.owner_lock(
                conn, who, shared_identity=observe and not remove,
                opportunistic=observe and legacy_generated and not remove,
            )
            if await self.current_role(conn,who,identity)!=who.role:raise HTTPException(403,"账号权限已变化")
            previous=await self.authority.receipt(conn,who.id,request_id,operation)
            if previous:return previous,True
            if observe and not remove and source_preference != "fastest":
                hot = await self.hot_observation(conn, who, items, selected, session, source_preference, instrument)
                if hot is not None:
                    result = {
                        "requestId": str(request_id), "status": "accepted", "revoked": False,
                        "affectedStreams": hot["affectedStreams"], "collection": hot["collection"],
                        "subscriptions": None, "observation": True,
                        "legacyClientIdempotency": not legacy_generated, "receiptId": str(request_id),
                    }
                    return await self.authority.save_receipt(conn, who.id, request_id, operation, result), False
            # Nested domain operations use this exact PG connection/transaction.
            # Their UUID/CAS/limits/source checks remain the existing implementation.
            bound=Authority(Bound(conn,self.db.settings),policy_provider=lambda:tuple(self.authority.policy_provider()) if self.authority.policy_provider else self.authority.policies)
            streams=set()
            if not remove:
                # This cache belongs only to the already locked owner operation.
                # Each demand still rechecks its selected actual config/license.
                configs=await self.approved_sources(conn,who) if selected is None else None
                fastest = selected is None and source_preference == "fastest"
                plan = await self.fastest_plan(conn, who, items, configs, session, instrument) if fastest else None
                revision = None if selected is None and source_preference in ("auto", "fastest") else await self.source(conn,who,items,selected,source_preference,instrument,session,configs=configs)
                rows=await (await conn.execute("SELECT DISTINCT s.query->>'market' AS market,s.query->>'code' AS code FROM market_demands d JOIN market_streams s ON s.owner_id=d.owner_id AND s.id=d.stream_id WHERE d.owner_id=%s AND d.origin='client' AND d.revoked_at IS NULL AND d.expires_at>clock_timestamp() AND s.query->>'kind'='latest'",(who.id,))).fetchall()
                if len({(row["market"],row["code"]) for row in rows}|{(row["market"],row["code"]) for row in items})>256:raise HTTPException(409,"最多保留 256 个行情订阅")
                principal=str(getattr(who,"grant_id",None) or "web:"+who.token_hash)
                batch_cooldowns = None
                if revision is None and source_preference == "auto" and len(items) > 1:
                    from .market_source_failures import cooldowns_for_demands
                    wanted = [(item["market"], item["code"], self.query(item, instrument, session).instrument) for item in items]
                    failed = await cooldowns_for_demands(conn, who.id, [key for key, _ in configs], wanted)
                    batch_cooldowns = {}
                    for market, code, failed_revision, failed_session in failed:
                        batch_cooldowns.setdefault((market, code), set()).add((failed_revision, failed_session))
                targets = []
                for item in items:
                    if fastest:
                        revisions = plan[item["market"], item["code"]]
                    else:
                        try:
                            revisions = [revision or await self.source(
                                conn, who, [item], None, source_preference, instrument, session,
                                configs=configs, batch_cooldowns=batch_cooldowns,
                            )]
                        except HTTPException as failure:
                            if not (skip_unavailable and failure.status_code == 503):
                                raise
                            continue
                    targets.extend((item, selected_revision) for selected_revision in revisions)
                if skip_unavailable and not targets:
                    raise HTTPException(503, "本人指数行情来源尚未配置或未获当前许可")
                registered = None
                if observe and len(targets) > 1:
                    from .market_observation_batch import observe_batch
                    policies = dict(configs or ())
                    for _, r in targets:
                        if r not in policies:
                            _, policies[r] = await self.authority.config(conn,who.id,r)
                    desired = [(r,self.query(item,instrument,session,policies[r])) for item,r in targets]
                    registered = await observe_batch(conn,self.authority,who,request_id,desired,session)
                if registered is not None:
                    streams.update(registered)
                else:
                    for item,item_revision in targets:
                        _, selected_policy = await self.authority.config(conn,who.id,item_revision)
                        desired = self.query(item,instrument,session,selected_policy)
                        rows = await (await conn.execute(
                            """SELECT s.query,d.revision AS demand_revision
                               FROM market_streams s LEFT JOIN market_demands d
                                 ON d.owner_id=s.owner_id AND d.stream_id=s.id AND d.principal=%s
                               WHERE s.owner_id=%s AND s.source_revision=%s AND s.query->>'kind'='latest'
                                 AND s.query->>'market'=%s AND s.query->>'code'=%s
                                 AND s.query->>'instrument'=%s AND (%s::text IS NULL OR s.query->>'session'=%s)
                               FOR UPDATE OF s""",
                            (principal, who.id, item_revision, item["market"], item["code"], desired.instrument,
                             desired.session if session is not None else None, desired.session),
                        )).fetchall()
                        if len(rows)>1:raise HTTPException(409,"该证券存在多个采集口径，请先明确需求范围")
                        query = query_from(rows[0]["query"]) if rows else desired
                        expected_revision = (rows[0]["demand_revision"] or 0) if rows else 0
                        child=uuid5(request_id,"subscription:"+str(item_revision)+":"+canonical(asdict(query)))
                        result=await bound.demand(who,child,item_revision,asdict(query),expected_revision,observed=observe)
                        streams.add(UUID(result["streamId"]))
                if fastest and not streams:
                    raise HTTPException(503, "本人行情来源尚未配置或未获当前许可")
            else:
                # Old subscriptions are owner-wide intent. Remove client leases from
                # all devices, never the independent price-alert/background demand.
                if selected is not None and not await (await conn.execute("SELECT 1 FROM market_source_configs WHERE owner_id=%s AND revision=%s",(who.id,selected))).fetchone():raise HTTPException(404,"本人来源配置不存在")
                rows=await (await conn.execute("SELECT d.stream_id,s.query FROM market_demands d JOIN market_streams s ON s.owner_id=d.owner_id AND s.id=d.stream_id WHERE d.owner_id=%s AND d.origin='client' AND d.revoked_at IS NULL AND s.query->>'kind'='latest' AND ((%s::text IS NULL AND COALESCE(s.query->>'instrument','equity')!='index') OR s.query->>'instrument'=%s) AND (%s::uuid IS NULL OR s.source_revision=%s) FOR UPDATE OF d",(who.id,instrument,instrument,selected,selected))).fetchall()
                stream_queries={row["stream_id"]:row["query"] for row in rows}
                wanted={(row["market"],row["code"]) for row in items} if items is not None else None
                streams={row["stream_id"] for row in rows if wanted is None or (row["query"]["market"],row["query"]["code"]) in wanted}
                if streams:
                    await conn.execute("UPDATE market_demands SET revoked_at=clock_timestamp(),revision=revision+1 WHERE owner_id=%s AND origin='client' AND revoked_at IS NULL AND stream_id=ANY(%s)",(who.id,list(streams)))
                    await conn.execute("UPDATE market_streams SET demand_generation=demand_generation+1 WHERE owner_id=%s AND id=ANY(%s)",(who.id,list(streams)))
                    for stream_id in streams:
                        if not await active_demands(conn,{"owner_id":who.id,"id":stream_id,"query":stream_queries[stream_id]}):
                            changed=await (await conn.execute("UPDATE tasks t SET status=CASE WHEN t.status='running' THEN 'cancel_requested' ELSE 'cancelled' END,finished_at=CASE WHEN t.status='queued' THEN clock_timestamp() ELSE t.finished_at END FROM market_data_jobs j WHERE j.task_id=t.id AND j.owner_id=%s AND j.stream_id=%s AND t.status IN ('queued','running') RETURNING t.id,t.status",(who.id,stream_id))).fetchall()
                            for task in changed:await conn.execute("INSERT INTO task_events(task_id,phase) VALUES(%s,%s)",(task["id"],task["status"]))
            result={"requestId":str(request_id),"status":"accepted","revoked":remove,"affectedStreams":len(streams),"collection":"worker_pending" if not remove else "client_demands_revoked","subscriptions":None,"observation":observe,"legacyClientIdempotency":not legacy_generated,"receiptId":str(request_id)}
            if not observe:
                # Automatic quote/index observation needs its own accepted
                # receipt, not an unrelated legacy equity-list projection.
                # Explicit subscription commands keep their strict old DTO.
                try:result.update(await PoolReads(bound).on_connection(conn,who,strict_sources=True))
                except HTTPException as exc:
                    if not remove:raise
                    # A source/other lease's unavailable read must not roll back a
                    # completed owner cancellation. Retain the exact accepted receipt.
                    result["projectionError"]={"status":exc.status_code,"message":str(exc.detail)}
            return await self.authority.save_receipt(conn,who.id,request_id,operation,result),False
        return previous,True
