"""Immutable latest facts, ranked against the database snapshot for every read."""
import json


async def latest_facts_for(conn, owner, streams, cache):
    if not streams:
        return {}
    # Keep the specific immutable values supplied to SQL. Another coroutine
    # may update/evict a cache entry while this query is awaiting PostgreSQL.
    keys = [(owner, s["id"], s["source_revision"]) for s in streams]
    saved = {key[1]: cache[key] for key in keys if key in cache}
    ids = [key[1] for key in keys]
    witnesses = [saved.get(stream_id) for stream_id in ids]
    rows = await (await conn.execute("""
        WITH requested AS MATERIALIZED (
            SELECT v.id,v.revision,v.cached AND (v.source_time,v.sequence) IS NOT DISTINCT FROM
                   (head.source_time,head.sequence) AS reuse
            FROM unnest(%s::uuid[],%s::uuid[],%s::boolean[],%s::timestamptz[],%s::bigint[])
                 v(id,revision,cached,source_time,sequence)
            LEFT JOIN LATERAL (
                SELECT source_time,sequence FROM market_facts
                WHERE v.cached AND owner_id=%s AND stream_id=v.id AND source_revision=v.revision
                ORDER BY source_time DESC,sequence DESC LIMIT 1
            ) head ON true
        )
        SELECT requested.id AS requested_id,requested.reuse,(COALESCE(trade.fact,latest.fact)).*
        FROM requested
        LEFT JOIN LATERAL (
            SELECT f AS fact FROM market_facts f
            WHERE NOT requested.reuse AND owner_id=%s AND stream_id=requested.id
              AND source_revision=requested.revision
            ORDER BY source_time DESC,sequence DESC LIMIT 1
        ) latest ON true
        LEFT JOIN LATERAL (
            SELECT f AS fact FROM market_facts f
            WHERE f.owner_id=(latest.fact).owner_id AND f.stream_id=requested.id
              AND f.source_revision=requested.revision
              AND (latest.fact).contents->>'sourceTimestampAuthority'='provider_real_time_minute_clock'
              AND f.contents->>'sourceTimestampAuthority'='provider_individual_trade_clock'
              AND f.source_time >= (latest.fact).source_time-interval '8 hours'
              AND (
                  f.source_time AT TIME ZONE 'America/New_York' +
                  CASE WHEN f.contents->>'requestedSession'='OVERNIGHT' THEN interval '4 hours' ELSE interval '0' END
              )::date = (
                  (latest.fact).source_time AT TIME ZONE 'America/New_York' +
                  CASE WHEN (latest.fact).contents->>'requestedSession'='OVERNIGHT' THEN interval '4 hours' ELSE interval '0' END
              )::date
            ORDER BY f.source_time DESC,f.sequence DESC LIMIT 1
        ) trade ON true
        """, (ids, [key[2] for key in keys], [i in saved for i in ids],
              [f["source_time"] if f else None for f in witnesses],
              [f["sequence"] if f else None for f in witnesses], owner, owner))).fetchall()
    facts = {}
    revisions = {key[1]: key[2] for key in keys}
    for row in rows:
        stream_id = row.pop("requested_id")
        key = owner, stream_id, revisions[stream_id]
        if row.pop("reuse"):
            fact = saved[stream_id]
            if key in cache:
                cache.move_to_end(key)
        else:
            fact = row if row["id"] is not None else None
            # A backfilled individual trade can supersede a minute proxy
            # even when PostgreSQL still ranks the same minute row first.
            if fact is None or (
                isinstance(fact["contents"], dict)
                and fact["contents"].get("sourceTimestampAuthority") != "provider_real_time_minute_clock"
                and len(json.dumps(fact["contents"])) <= 8192
            ):
                cache[key] = fact
                cache.move_to_end(key)
        if fact is not None:
            facts[stream_id] = fact
    while len(cache) > 1024:
        cache.popitem(last=False)
    return facts
