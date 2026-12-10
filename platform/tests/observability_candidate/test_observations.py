import httpx
import pytest
from alcor_api.request_observability import Observations, rollup
from alcor_api.request_observability_api import snapshot


def test_legacy_snapshot_timing_is_opt_in():
    from alcor_api.request_observability_api import legacy_snapshot

    row = {"id": 1, "at": 1, "path": "/api/x", "method": "GET",
           "source": "other", "status": 200, "duration": 5, "timing": "backend_ttfb;dur=5"}
    value = {"revision": 0, "today": "2026-01-01", "summary": {}, "chart": [], "chartUnit": "day",
             "endpoints": [], "logs": [row], "pagination": {}, "heatmap": {}, "detailFrom": 0}
    assert "timing" not in legacy_snapshot(value)["logs"][0]
    assert legacy_snapshot(value, include_timing=True)["logs"][0]["timing"] == row["timing"]


async def test_real_http_route_template_privacy_pg_restart_and_worker(client, admin, app, db):
    probe = "NEVER_PERSIST_opaque_token_and_filename"
    await client.get(
        "/api/no-such/" + probe + "?password=" + probe,
        headers={"User-Agent": "Mozilla/" + probe, "Authorization": "Bearer " + probe},
    )
    oversized = await client.post("/api/session/login", content=b"x" * 70000)
    assert oversized.status_code == 413
    denied = await client.post("/api/session/login", json={"login": "Synthetic", "password": "Synthetic9Pass"}, headers={"Origin": "https://unapproved.example.invalid"})
    assert denied.status_code == 403
    observations = app.state.request_observations
    await observations.flush()
    async with db.connection() as conn:
        rows = await (await conn.execute("SELECT * FROM request_observations")).fetchall()
        assert rows
        assert any(r["timing"] and "backend_ttfb" in r["timing"] for r in rows)
        assert any(
            r["path"] == "/api/[unmatched]" and r["status"] == 404 and r["source"] == "web" for r in rows
        )
        assert any(r["path"] == "/api/session/login" and r["status"] == 413 for r in rows)
        assert any(r["path"] == "/api/session/login" and r["status"] == 403 for r in rows)
        assert probe not in str(rows)
        before = await snapshot(conn, {})
        assert before["rollupPending"]
    await rollup(db)
    await rollup(db)
    async with db.connection() as conn:
        result = await snapshot(conn, {})
        assert result["summary"]["total"] == len(rows)
        assert result["summary"]["errors"] >= 1
        assert result["aggregateRevision"] == result["revision"]
        assert result["observedOnly"] and not result["crashLossKnown"]
        assert result["legacyImport"] == {
            "detailRows": 0,
            "dailyCells": 0,
            "hourCells": 0,
            "historicalCoverageKnown": False,
            "hourDurationKnown": False,
        }
        assert result["summary"]["sources"]["web"] >= 1
        assert len(result["chart"]) >= 1
    # Queue/runtime reconstruction does not erase persisted details or aggregate watermark.
    replacement = Observations(db)
    await replacement.flush()
    read = await client.get("/api/request-logs")
    assert read.status_code == 200, read.text
    assert read.json()["data"]["summary"] == result["summary"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as anonymous:
        assert (await anonymous.get("/api/request-logs")).status_code == 401
        assert (await anonymous.get("/api/request-logs/events")).status_code == 401
    assert (
        await client.get("/api/request-logs", headers={"Authorization": "Bearer secret"})
    ).status_code == 403


async def test_retention_preserves_rollups_explicit_anchor_gap_and_filters(client, admin, app, db):
    obs = app.state.request_observations
    await obs.flush()
    async with db.connection() as conn, conn.transaction():
        await conn.execute("TRUNCATE request_observations,request_rollups RESTART IDENTITY")
        await conn.execute("UPDATE request_rollup_state SET revision=0,aggregate_revision=0,detail_floor=0")
    obs.record("/api/records/{record_id}", "GET", "ios", 499, 12)
    obs.record("/api/records/{record_id}", "POST", "app", 503, 24)
    obs.record("/api/account/state", "GET", "web", 200, 6)
    await obs.flush()
    await rollup(db)
    async with db.connection() as conn:
        value = await snapshot(conn, {"rStatus": "cancelled", "rSource": "ios", "rQ": "records"})
        assert value["summary"]["total"] == 1 and value["summary"]["errors"] == 1
        assert value["logs"][0]["status"] == 499
        value = await snapshot(conn, {"rStatus": "4xx"})
        assert value["summary"]["total"] == 0
        value = await snapshot(conn, {"rStatus": "5xx"})
        assert value["summary"]["total"] == 1
        assert value["summary"]["averageMs"] == 24
        old = await snapshot(conn, {"rAnchor": "1"})
        assert len(old["logs"]) == 1 and old["pagination"]["anchor"] == 1
        await conn.execute(
            "UPDATE request_observations SET at=clock_timestamp()-interval '8 days' WHERE id=1"
        )
    await rollup(db)
    async with db.connection() as conn:
        value = await snapshot(conn, {"rAnchor": "1"})
        assert value["detailGap"]
        assert value["summary"]["total"] == 3
        assert len(value["logs"]) == 0
        assert value["heatmap"]


async def test_queue_overflow_and_flush_rollback_no_business_result_changes(app, db, monkeypatch):
    obs = app.state.request_observations
    for i in range(2050):
        obs.record("/api/sample/{id}", "GET", "other", 200, i)
    assert len(obs.queue) == 2048 and obs.lost == 2
    original = obs.db.connection
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def broken():
        obs.record("/api/later/{id}", "GET", "other", 200, 1)
        raise RuntimeError("synthetic storage outage")
        yield

    monkeypatch.setattr(obs.db, "connection", broken)
    with pytest.raises(RuntimeError):
        await obs.flush()
    assert len(obs.queue) == 2048 and obs.lost == 3
    monkeypatch.setattr(obs.db, "connection", original)
    await obs.flush()
    async with db.connection() as conn:
        state = await (await conn.execute("SELECT * FROM request_rollup_state")).fetchone()
        assert state["lost"] == 3 and state["revision"] == 512
    assert len(obs.queue) == 1536 and obs.lost == 3 and obs.flushed_lost == 3


async def test_admin_snapshot_get_does_not_flush_queue_or_rollup_prune_or_write_business(
    client, admin, app, db
):
    from alcor_api.backups import tables_and_hashes

    obs = app.state.request_observations
    await obs.flush()
    # Hold the collector serialization row so its independent timer cannot make
    # an unrelated operational write during this read-only HTTP proof.
    async with db.connection() as conn, conn.transaction():
        await conn.execute("SELECT singleton FROM request_rollup_state WHERE singleton FOR UPDATE")
        obs.record("/api/still-buffered/{id}", "GET", "other", 200, 1)
        pending = obs.status()["buffered"]
        before = await tables_and_hashes(conn)
        result = await client.get("/api/request-logs")
        assert result.status_code == 200, result.text
        assert obs.status()["buffered"] == pending
        assert await tables_and_hashes(conn) == before
        assert result.json()["data"]["localCollector"]["buffered"] == pending


async def test_request_log_sort_by_status_and_duration_keeps_default_time_order(db):
    async with db.connection() as conn:
        await conn.execute("TRUNCATE request_observations RESTART IDENTITY")
        for status, duration in ((200, 5), (503, 900), (404, 50)):
            await conn.execute(
                "INSERT INTO request_observations(path,method,source,status,duration) "
                "VALUES('/api/sorted','GET','web',%s,%s)", (status, duration),
            )
        await conn.execute(
            "UPDATE request_rollup_state SET revision=(SELECT max(id) FROM request_observations) WHERE singleton"
        )
    async with db.connection() as conn:
        slowest = await snapshot(conn, {"rSort": "duration", "rDir": "desc"})
        assert [row["duration"] for row in slowest["logs"]] == [900.0, 50.0, 5.0]
        fastest = await snapshot(conn, {"rSort": "duration", "rDir": "asc"})
        assert [row["duration"] for row in fastest["logs"]] == [5.0, 50.0, 900.0]
        statuses = await snapshot(conn, {"rSort": "status", "rDir": "asc"})
        assert [row["status"] for row in statuses["logs"]] == [200, 404, 503]
        default = await snapshot(conn, {})
        assert [row["id"] for row in default["logs"]] == sorted(
            [row["id"] for row in default["logs"]], reverse=True
        )


async def test_ios_entry_paths_in_logs_rankings_and_filters(client, admin, app, db):
    from collections import Counter
    from alcor_api.config import ROOT

    headers = {"user-agent": "Alcor CFNetwork Darwin"}
    paths = [
        "/api/app/auth/config", "/api/app/auth/config", "/api/v2/auth/config", "/api/v1/auth/config",
        "/api/app/account-assets/trading-cycle", "/api/v2/account-assets/trading-cycle",
        "/api/app/records/private-record-id", "/api/v2/records/private-record-id",
        "/api/app/market/sources", "/api/app/unknown-private-record-id",
    ]
    # Model both already-aggregated and pending pre-upgrade rows on the same day.
    obs = app.state.request_observations
    obs.record("/api/v2/account-assets/trading-cycle", "GET", "ios", 200, 2)
    await obs.flush()
    await rollup(db)
    obs.record("/api/v2/account-assets/trading-cycle", "GET", "ios", 200, 3)
    await obs.flush()
    migration = ROOT / "migrations/0183_request_entry_paths.sql"
    async with db.connection() as conn, conn.transaction():
        await conn.execute(migration.read_text())
    for path in paths:
        await client.get(path + "?probe=private-value", headers=headers)
    await obs.flush()
    await rollup(db)
    for query, expected in (
        ("/api/app/", {"/api/app/auth/config": 2, "/api/app/account-assets/trading-cycle": 1,
                       "/api/app/records/{record_id}": 1, "/api/app/market/sources": 1,
                       "/api/app/[unmatched]": 1}),
        ("/api/v2/", {"/api/v2/auth/config": 1, "/api/v2/account-assets/trading-cycle": 1,
                      "/api/v2/records/{record_id}": 1, "入口未知/v2/account-assets/trading-cycle": 2}),
        ("/api/v1/", {"/api/v1/auth/config": 1}),
        ("入口未知", {"入口未知/v2/account-assets/trading-cycle": 2}),
    ):
        response = await client.get("/api/request-logs", params={"rSource": "ios", "rQ": query})
        assert response.status_code == 200
        data = response.json()["data"]
        assert Counter(row["path"] for row in data["logs"]) == expected
        assert {r["path"]: r["count"] for r in data["endpoints"]} == expected
        assert data["summary"]["total"] == data["summary"]["sources"]["ios"] == sum(expected.values())
        assert "private-record-id" not in response.text and "private-value" not in response.text
        assert sum(data["heatmap"].values()) == sum(expected.values())
        compact = await client.get("/api/request-logs", params={"rSource": "ios", "rQ": query, "heatmap": "0"})
        assert compact.status_code == 200
        assert compact.json()["data"]["heatmap"] == {}
        assert compact.json()["data"]["summary"] == data["summary"]


    historical = await client.get("/api/request-logs", params={
        "rSource": "ios", "rEntry": "historical", "rQ": "/api/v2/account-assets/trading-cycle",
    })
    assert historical.status_code == 200
    historical_data = historical.json()["data"]
    assert historical_data["summary"]["total"] == 2
    assert {row["path"] for row in historical_data["logs"]} == {"入口未知/v2/account-assets/trading-cycle"}

    for entry, count in (("app", 2), ("v2", 1)):
        filtered = await client.get("/api/request-logs", params={"rSource": "ios", "rEntry": entry, "rQ": "auth/config"})
        data = filtered.json()["data"]
        assert data["summary"]["total"] == count
        assert {row["path"] for row in data["logs"]} == {f"/api/{entry}/auth/config"}
        assert [row["count"] for row in data["endpoints"]] == [count]


async def test_admin_snapshot_recovers_from_concurrent_session_update(client, admin, app, db, monkeypatch):
    from alcor_api import request_observability_api as api

    lock = api.lock_mutation_identity
    attempts = 0

    async def concurrent_update(conn, who, **options):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            # Establish the old snapshot before another connection renews this session.
            await conn.execute("SELECT 1 FROM sessions WHERE token_hash=%s", (who.token_hash,))
            async with db.connection() as writer:
                await writer.execute("UPDATE sessions SET expires_at=expires_at + interval '1 second' WHERE token_hash=%s", (who.token_hash,))
        return await lock(conn, who, **options)

    monkeypatch.setattr(api, "lock_mutation_identity", concurrent_update)
    response = await client.get("/api/request-logs")
    assert response.status_code == 200, response.text
    assert response.json()["code"] == 0 and attempts == 2
