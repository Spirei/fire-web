"""Latest-source cooldown survives scheduling the next attempt; newer success clears it."""

_FAILURE_PREDICATE = (
    "(j.last_source_error IN ('source_outcome_unknown','source_pagination_unclosed') "
    "OR t.error_code='retry_budget_exhausted')"
)


async def recent_failed_sources(conn, owner, revisions, market, code, instrument):
    """Write-side cooldown (60s) so demand registration switches away, then re-probes."""
    rows = await cooldowns_for_demands(conn, owner, revisions, [(market, code, instrument)])
    return {(revision, session) for _, _, revision, session in rows}


async def cooldowns_for_demands(conn, owner, revisions, requests):
    """Find recent write-side cooldowns for one owner and a whole demand batch."""
    if not revisions or not requests:
        return set()
    markets, codes, instruments = zip(*requests)
    rows = await (await conn.execute(f"""WITH failed_tasks AS MATERIALIZED (
        SELECT id,owner_id,error_code,finished_at FROM tasks
        WHERE owner_id=%s AND kind='market.latest' AND status='failed'
          AND finished_at>statement_timestamp()-interval '60 seconds'
    )
    SELECT DISTINCT wanted.market,wanted.code,s.source_revision,s.query->>'session' AS session
        FROM failed_tasks t JOIN market_data_jobs j ON j.task_id=t.id AND j.owner_id=t.owner_id
        JOIN market_streams s ON s.owner_id=j.owner_id AND s.id=j.stream_id
        JOIN unnest(%s::text[],%s::text[],%s::text[]) wanted(market,code,instrument)
          ON s.query->>'market'=wanted.market AND s.query->>'code'=wanted.code
          AND s.query->>'instrument'=wanted.instrument
        WHERE s.source_revision=ANY(%s) AND s.query->>'kind'='latest'
        AND {_FAILURE_PREDICATE}
        AND NOT EXISTS(SELECT 1 FROM market_data_jobs recovered
            WHERE recovered.owner_id=s.owner_id AND recovered.stream_id=s.id
            AND recovered.state='observed' AND
            (SELECT p.observed_at FROM market_source_pages p WHERE p.task_id=recovered.task_id
                AND p.page_number<=recovered.page_count ORDER BY p.page_number DESC LIMIT 1)>=t.finished_at)""",
        (owner, list(markets), list(codes), list(instruments), list(revisions)))).fetchall()
    return {(r['market'], r['code'], r['source_revision'], r['session']) for r in rows}


async def recent_failed_quote_streams(conn, owner, stream_ids):
    """Look up unrecovered failures for the streams already authorized for this read."""
    if not stream_ids:
        return set()
    rows = await (await conn.execute(f"""WITH recent_tasks AS MATERIALIZED (
        SELECT id,error_code,finished_at FROM tasks
        WHERE owner_id=%s AND kind='market.latest' AND status='failed'
          AND finished_at>statement_timestamp()-interval '24 hours'
    ), failed AS (
        SELECT j.stream_id,max(t.finished_at) AS last_failure
        FROM recent_tasks t JOIN market_data_jobs j ON j.task_id=t.id
        WHERE j.owner_id=%s AND j.stream_id=ANY(%s) AND {_FAILURE_PREDICATE}
        GROUP BY j.stream_id
    )
    SELECT f.stream_id FROM failed f
    WHERE NOT EXISTS (
        SELECT 1 FROM market_data_jobs r
        CROSS JOIN LATERAL (SELECT p.observed_at FROM market_source_pages p WHERE p.task_id=r.task_id
            AND p.page_number<=r.page_count ORDER BY p.page_number DESC LIMIT 1) last_page
        WHERE r.owner_id=%s AND r.stream_id=f.stream_id AND r.state='observed'
          AND last_page.observed_at>=f.last_failure
    )""", (owner, owner, list(stream_ids), owner))).fetchall()
    return {row["stream_id"] for row in rows}
