"""A recent fact window bounds proof work without changing minute source selection."""
from datetime import timedelta
from time import perf_counter

import pytest
from psycopg import AsyncConnection

from alcor_api import legacy_chart_series as series
from f16_history_candidate.test_history_protocols import seeded
from market_latest_candidate.test_market_authority import market, market_settings  # noqa: F401


@pytest.mark.parametrize("days,advance,full_reads", [(1, 0, 0), (5, 0, 1), (5, 10, 1)])
async def test_recent_chart_keeps_source_and_complete_response(market, monkeypatch, days, advance, full_reads):
    client, _, authority, revision, _, headers = await seeded(market)
    now = authority.clock() + timedelta(days=advance)
    authority.clock = lambda: now
    url = f"/api/v2/chart-series?market=US&code=AAPL&days={days}"
    queries = []
    execute = AsyncConnection.execute

    async def record(conn, query, *args, **kwargs):
        if isinstance(query, str) and "FROM market_facts" in query:
            queries.append(" ".join(query.split()))
        return await execute(conn, query, *args, **kwargs)

    monkeypatch.setattr(AsyncConnection, "execute", record)
    start = perf_counter()
    result = await client.get(url, headers=headers)
    elapsed = perf_counter() - start
    assert result.status_code == 200, result.text
    assert result.headers["x-alcor-market-source"] == revision
    facts = [q for q in queries if "DISTINCT ON(source_time)" in q]
    assert len(facts) == 1 + full_reads
    assert "source_time >=" in facts[0] and "source_time <" in facts[0]
    assert all("source_time >=" not in q for q in facts[1:])
    selection = [q for q in queries if "max(source_time)" in q]
    assert selection and all("source_time >=" not in q for q in selection)

    read = series.read_minute_rows
    async def original(*args, **kwargs):
        if kwargs.pop("fact_window", None):
            raise series.HistoryWindowEmpty(503, "Exercise complete baseline")
        return await read(*args, **kwargs)
    monkeypatch.setattr(series, "read_minute_rows", original)
    start = perf_counter()
    baseline = await client.get(url, headers=headers)
    baseline_elapsed = perf_counter() - start
    assert baseline.status_code == 200, baseline.text
    assert baseline.json() == result.json()
    print(f"days={days} advance={advance} bounded={elapsed:.4f}s full={baseline_elapsed:.4f}s")


@pytest.mark.parametrize("days,expected_sessions", [(1, ["ALL", "ALL"]), (5, ["REGULAR", "REGULAR", "ALL", "ALL"])])
async def test_absent_stream_does_not_repeat_selection(market, monkeypatch, days, expected_sessions):
    client, _, _, _, _, headers = await seeded(market)
    sessions = []
    execute = AsyncConnection.execute

    async def record(conn, query, *args, **kwargs):
        if isinstance(query, str) and "WITH matching AS" in query:
            sessions.append(args[0][7])
        return await execute(conn, query, *args, **kwargs)

    monkeypatch.setattr(AsyncConnection, "execute", record)
    result = await client.get(f"/api/v2/chart-series?market=US&code=ZZZ&days={days}", headers=headers)
    assert result.status_code == 503, result.text
    assert "尚无本人已登记" in result.json()["message"]
    assert sessions == expected_sessions
