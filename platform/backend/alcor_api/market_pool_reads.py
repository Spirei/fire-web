"""Read-only legacy views of the single PG latest-demand / Worker authority."""

from fastapi import HTTPException

from .market_authority import active_demands
from .market_contract import MARKETS
from .security import lock_read_identity


def milliseconds(value):
    return int(value.timestamp()*1000)


class PoolReads:
    def __init__(self, authority):
        self.authority, self.db = authority, authority.db

    async def read(self, who, *, market=None, strict_sources=False):
        if market is not None and market not in MARKETS:
            raise HTTPException(400, "不支持的市场")
        async with self.db.connection() as conn, conn.transaction():
            await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            return await self.on_connection(conn,who,market=market,strict_sources=strict_sources)

    async def on_connection(self,conn,who,*,market=None,strict_sources=False):
        # Reuse the existing credential authority. Locks do not initialize data,
        # and legacy Web reads must not be reinterpreted as new-Web sessions.
        await lock_read_identity(conn,who,require_admin=False)
        user=await (await conn.execute("SELECT role FROM users WHERE id=%s",(who.id,))).fetchone()
        if not user or user["role"]!=who.role:
            raise HTTPException(403,"读取权限已变化")
        now=(await (await conn.execute("SELECT clock_timestamp() AS at")).fetchone())["at"]
        rows=await (await conn.execute(
            "SELECT d.*,s.source_revision,s.query,s.current_task_id,t.status AS task_status,t.lease_until "
            "FROM market_demands d JOIN market_streams s ON s.owner_id=d.owner_id AND s.id=d.stream_id "
            "LEFT JOIN tasks t ON t.id=s.current_task_id WHERE d.owner_id=%s "
            "AND d.origin='client' AND d.revoked_at IS NULL AND (d.expires_at IS NULL OR d.expires_at>clock_timestamp()) "
            "AND s.query->>'kind'='latest' AND COALESCE(s.query->>'instrument','equity')!='index' AND (%s::text IS NULL OR s.query->>'market'=%s) "
            "ORDER BY d.owner_id,d.stream_id,d.principal LIMIT 4097",(who.id,market,market)
        )).fetchall()
        if len(rows)>4096:
            raise HTTPException(409,"行情需求超过本次完整读取范围")
        stamps={}
        if rows:
            accepted=await (await conn.execute(
                "SELECT owner_id,result->>'streamId' AS stream_id,max(created_at) AS at FROM market_data_operations "
                "WHERE owner_id=ANY(%s) AND result->>'streamId'=ANY(%s) AND result->>'revoked'='false' "
                "GROUP BY owner_id,result->>'streamId'",
                (list({row["owner_id"] for row in rows}),list({str(row["stream_id"]) for row in rows}))
            )).fetchall()
            stamps={(row["owner_id"],row["stream_id"]):row["at"] for row in accepted}
        source_checked={};source_errors={};stream_active={};entries={}
        for row in rows:
            source=(row["owner_id"],row["source_revision"])
            if source not in source_checked:
                try:
                    await self.authority.config(conn,*source)
                    source_checked[source]=True
                except HTTPException as exc:
                    source_checked[source]=False
                    source_errors[source]=exc
            stream_key=(row["owner_id"],row["stream_id"])
            if stream_key not in stream_active:
                stream_active[stream_key]={d["principal"] for d in await active_demands(conn,{"owner_id":row["owner_id"],"id":row["stream_id"],"query":row["query"]})}
            if row["principal"] not in stream_active[stream_key]:
                continue
            if strict_sources and not source_checked[source]:
                # Finite legacy entries have no typed unavailable-source DTO.
                raise source_errors[source]
            if row["expires_at"] is None:
                raise HTTPException(409,"订阅期限未知，不能伪造有效期限")
            # Real accepted user request time from its immutable PG receipt;
            # never derive it from expiry/hot TTL, the current time, or holdings.
            stamp=stamps.get((row["owner_id"],str(row["stream_id"])))
            if stamp is None:
                raise HTTPException(409,"订阅原请求时间未知，不能伪造最近请求")
            query=row["query"];symbol=(query["market"],query["code"])
            requested=milliseconds(stamp);expires=milliseconds(row["expires_at"])
            hot=now<row["hot_until"]
            source_available=source_checked[source]
            current={"market":symbol[0],"code":symbol[1],"lastRequestedAt":requested,"expiresAt":expires,
                "state":("hot" if hot else "dormant") if source_available else "dormant",
                "sourcePermission":"current" if source_available else "unavailable"}
            old=entries.get(symbol)
            if old:
                current["lastRequestedAt"]=max(old["lastRequestedAt"],requested)
                current["expiresAt"]=max(old["expiresAt"],expires)
                states={old["state"],current["state"]}
                current["state"]="hot" if "hot" in states else "dormant" if "dormant" in states else "candidate"
            entries[symbol]=current
        values=list(entries.values())
        values.sort(key=lambda item:(item["market"],item["code"]))
        return {"subscriptions":values}
