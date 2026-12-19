"""Isolated PG + HTTP regression tests for full Hithink integration, adjustments, fallback breaker, and OpenAPI 3.1."""

import json
from uuid import uuid4

import httpx
import pytest
from alcor_api.market_contract import Query
from alcor_api.market_hithink import (
    CircuitBreaker,
    HithinkError,
    decode_envelope,
    installed,
    map_financials_to_panel,
    normalize_adjust,
    parse,
    thscode,
)
from test_legacy_site_settings import legacy  # noqa: F401


def test_hithink_thscode_adjustments_and_query_capabilities():
    assert thscode("CN", "600519") == "600519.SH"
    assert thscode("CN", "000001") == "000001.SZ"
    assert thscode("CN", "300033") == "300033.SZ"
    assert thscode("CN", "430047") == "430047.BJ"
    assert thscode("CN", "920001") == "920001.BJ"
    assert thscode("CN", "600519.SH") == "600519.SH"
    with pytest.raises(ValueError):
        thscode("US", "AAPL")
    with pytest.raises(ValueError):
        thscode("CN", "ABC123")

    assert normalize_adjust("none") == ("none", "none")
    assert normalize_adjust("qfq") == ("qfq", "forward")
    assert normalize_adjust("forward") == ("qfq", "forward")
    assert normalize_adjust("hfq") == ("hfq", "backward")
    assert normalize_adjust("backward") == ("hfq", "backward")
    with pytest.raises(ValueError):
        normalize_adjust("invalid")

    assert installed(Query("latest", "CN", "600519"))
    assert installed(Query("bars", "CN", "600519", frame="day", adjust="none", start="2026-01-01", through="2026-02-01"))
    assert installed(Query("bars", "CN", "600519", frame="day", adjust="qfq", start="2026-01-01", through="2026-02-01"))
    assert installed(Query("bars", "CN", "600519", frame="week", adjust="hfq", start="2026-01-01", through="2026-02-01"))
    assert installed(Query("bars", "CN", "600519", frame="month", adjust="none", start="2026-01-01", through="2026-02-01"))
    assert not installed(Query("bars", "CN", "600519", frame="minute", adjust="none", start="2026-01-01", through="2026-01-02"))
    assert not installed(Query("latest", "US", "AAPL"))


def test_hithink_parse_snapshot_all_adjustments_and_circuit_breaker():
    q_latest = Query("latest", "CN", "600519")
    snap_raw = json.dumps({
        "code": 0,
        "message": "success",
        "request_id": "req-snap-1",
        "data": {
            "timestamp": 1767164400000,
            "total": 1,
            "item": [{
                "thscode": "600519.SH",
                "ticker": "600519",
                "last_price": 1520.5,
                "price_change": 12.5,
                "price_change_ratio_pct": 0.83,
                "open_price": 1510.0,
                "high_price": 1525.0,
                "low_price": 1508.0,
                "prev_price": 1508.0,
                "volume": 2000000,
                "turnover": 3040000000.5,
            }],
        },
    }).encode()
    facts, issues, cursor = parse(snap_raw, q_latest)
    assert not issues and cursor is None and len(facts) == 1
    assert facts[0]["price"] == "1520.5"
    assert facts[0]["amount"] == "3040000000.5"
    assert facts[0]["source"] == "hithink"

    # Verify none, qfq (forward), and hfq (backward) bar parsing
    bars_raw = json.dumps({
        "code": 0,
        "message": "success",
        "request_id": "req-bar-1",
        "data": {
            "timestamp": 1767024000000,
            "item": [{
                "date_ms": 1767024000000,
                "open_price": 1500.0,
                "high_price": 1530.0,
                "low_price": 1495.0,
                "close_price": 1520.5,
                "volume": 1234567,
                "turnover": 1876543210.12,
            }],
        },
    }).encode()
    for adj, expected_provider in (("none", "none"), ("qfq", "forward"), ("hfq", "backward")):
        q_bars = Query("bars", "CN", "600519", frame="day", adjust=adj, start="2025-12-29", through="2025-12-31")
        bar_facts, bar_issues, bar_cursor = parse(bars_raw, q_bars)
        assert not bar_issues and bar_cursor is None and len(bar_facts) == 1
        assert bar_facts[0]["adjust"] == adj and bar_facts[0]["providerAdjust"] == expected_provider

    # Verify daily_limited & key_invalid error envelopes and circuit breaker state transitions
    with pytest.raises(HithinkError) as exc_rate:
        decode_envelope(json.dumps({"code": 4001, "message": "daily_limited", "request_id": "r1", "data": None}).encode())
    assert exc_rate.value.code == 4001 and exc_rate.value.rate_limit_kind == "daily_limited"

    breaker = CircuitBreaker()
    breaker.record_error(exc_rate.value)
    assert breaker.is_open() and breaker.snapshot()["state"] == "daily_limited"
    with pytest.raises(HithinkError) as open_exc:
        breaker.check_or_raise()
    assert open_exc.value.code == 4001 and open_exc.value.rate_limit_kind == "daily_limited"

    breaker.reset()
    assert not breaker.is_open()
    breaker.record_error(HithinkError(2003, "Invalid API key", http_status=403, reason="key_invalid"))
    assert breaker.is_open() and breaker.snapshot()["state"] == "key_invalid"


def test_map_financials_preserves_null_without_zero_filling():
    mapped = map_financials_to_panel(
        "600519",
        "600519.SH",
        income_rows=[{
            "period_end_ms": 1735574400000,
            "fiscal_year": 2024,
            "fiscal_period": "Q4",
            "operating_income": 170000000000,
            "operating_costs": None,
            "operating_profit": 115000000000,
            "parent_holder_net_profit": 86000000000,
            "basic_eps": 68.5,
        }],
        balance_rows=[{
            "period_end_ms": 1735574400000,
            "fiscal_year": 2024,
            "fiscal_period": "Q4",
            "assets_total": 280000000000,
            "total_debt": 50000000000,
            "cash": None,
        }],
        cashflow_rows=[],
        valuation={"name": "贵州茅台", "pe_ttm": 21.35, "pb_mrq": None},
    )
    assert mapped["supported"] is True
    assert mapped["metrics"]["grossProfit"] == []
    assert mapped["metrics"]["cash"] == []
    assert mapped["valuation"]["pbMrq"] is None


@pytest.mark.asyncio
async def test_hithink_full_surface_strict_validation_fallback_and_openapi(legacy, app, monkeypatch):  # noqa: F811
    async def fake_resolve(host, port):
        return ["8.8.8.8"]

    monkeypatch.setattr("alcor_api.hithink_api.resolve", fake_resolve)

    # 1. Complete OpenAPI 3.1 (dynamic routes + servers) and llms.txt / llms-full.txt
    oa = await legacy.get("/api/docs/openapi.json")
    assert oa.status_code == 200
    spec = oa.json()
    assert spec["openapi"] == "3.1.0"
    assert spec["servers"][0]["url"] == "http://testserver"
    assert len(spec["paths"]) > 100
    for expected_path in (
        "/api/hithink/config",
        "/api/hithink/config/operations/{request_id}",
        "/api/hithink/a-share/financials/batch",
        "/api/hithink/a-share/corporate-actions",
        "/api/hithink/a-share/indices/by-stock",
        "/api/hithink/a-share/special/{kind}",
        "/api/hithink/news/{kind}",
        "/api/hithink/hk-share/ipo/{kind}",
    ):
        assert expected_path in spec["paths"]

    llms_full = await legacy.get("/api/docs/llms-full.txt")
    assert llms_full.status_code == 200 and "hot-stock-list" in llms_full.text and "错误码完整字典" in llms_full.text

    # 2. Unauthenticated rejected with canonical envelope
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as anon:
        denied = await anon.get("/api/hithink/config")
        assert denied.status_code == 401 and denied.json()["code"] == 2001 and denied.json()["data"] is None

    # 3. X-Alcor-Expected-Account mismatch rejected with 403 + retire header
    mismatch = await legacy.get("/api/hithink/config", headers={"X-Alcor-Expected-Account": "wrong-account"})
    assert mismatch.status_code == 403 and mismatch.headers.get("x-alcor-retire-context") == "true"

    # 4. Admin saves encrypted API Key and checks receipt
    cfg = (await legacy.get("/api/hithink/config")).json()["data"]
    assert cfg["health"]["state"] == "healthy"
    secret_key = "ht_live_secret_test_key_full_001"
    save_rid = str(uuid4())
    saved_resp = await legacy.put(
        "/api/hithink/config",
        json={
            "requestId": save_rid,
            "expectedRevision": cfg["revision"],
            "enabled": True,
            "enableFinancials": True,
            "enableQuotes": True,
            "apiKeyAction": "set",
            "apiKey": secret_key,
        },
    )
    assert saved_resp.status_code == 200 and secret_key not in saved_resp.text
    receipt = await legacy.get(f"/api/hithink/config/operations/{save_rid}")
    assert receipt.status_code == 200 and receipt.json()["code"] == 0 and receipt.json()["data"]["requestId"] == save_rid

    # 5. Strict query validation (unknown param -> 1002, non-int limit -> 1002, limit+start/end -> 1004)
    bad_param = await legacy.get("/api/hithink/a-share/financials?code=600519&extra=1")
    assert bad_param.status_code == 400 and bad_param.json()["code"] == 1002 and bad_param.json()["data"] is None

    bad_int = await legacy.get("/api/hithink/a-share/financials?code=600519&limit=abc")
    assert bad_int.status_code == 400 and bad_int.json()["code"] == 1002 and bad_int.json()["data"] is None

    conflict = await legacy.get("/api/hithink/a-share/financials?code=600519&limit=4&start=2024-01-01&end=2025-01-01")
    assert conflict.status_code == 400 and conflict.json()["code"] == 1004 and conflict.json()["data"] is None

    half_open = await legacy.get("/api/hithink/a-share/financials?code=600519&start=2024-01-01")
    assert half_open.status_code == 400 and half_open.json()["code"] == 1004

    # 6. Controlled Fuyao transport covering all domains + fallback simulation
    mode = {"fail": None}
    calls = []

    async def fake_fuyao(path, params, headers):
        calls.append((path, dict(params)))
        if mode["fail"] == "key_invalid":
            return json.dumps({"code": 2003, "message": "Invalid or revoked API key", "request_id": "up-revoked", "data": None}).encode()
        if mode["fail"] == "daily_limited":
            return json.dumps({"code": 4001, "message": "daily_limited", "request_id": "up-daily", "data": None}).encode()
        if path == "/api/meta/tickers/list":
            return json.dumps({
                "code": 0, "message": "success", "request_id": "up-tlist",
                "data": {"item": [{"thscode": "600519.SH", "name": "贵州茅台"}, {"thscode": "000001.SZ", "name": "平安银行"}]},
            }).encode()
        if path == "/api/a-share/prices/snapshot":
            return json.dumps({
                "code": 0, "message": "success", "request_id": "up-snap",
                "data": {"timestamp": 1767164400000, "total": 1, "item": [{"thscode": "600519.SH", "ticker": "600519", "last_price": 1530.0}]},
            }).encode()
        if path == "/api/a-share/prices/historical":
            return json.dumps({
                "code": 0, "message": "success", "request_id": "up-hist",
                "data": {"timestamp": 1767024000000, "item": [{"date_ms": 1767024000000, "open_price": 1500, "high_price": 1540, "low_price": 1495, "close_price": 1530, "volume": 1000}]},
            }).encode()
        if path == "/api/a-share/financials/income-statements":
            return json.dumps({
                "code": 0, "message": "success", "request_id": "up-inc",
                "data": {"timestamp": 1735574400000, "item": [{"thscode": "600519.SH", "fiscal_year": 2024, "fiscal_period": "Q4", "period_end_ms": 1735574400000, "operating_income": 174144000000, "operating_costs": 13800000000, "operating_profit": 119000000000, "parent_holder_net_profit": 86228000000, "basic_eps": 68.64}]},
            }).encode()
        if path == "/api/a-share/financials/income-statements-batch":
            return json.dumps({
                "code": 0, "message": "success", "request_id": "up-inc-b",
                "data": {"item": [{"thscode": "600519.SH", "timestamp": 1735574400000, "item": [{"operating_income": 174144000000}]}]},
            }).encode()
        if path in ("/api/a-share/financials/balance-sheets", "/api/a-share/financials/cash-flow-statements"):
            return json.dumps({"code": 0, "message": "success", "request_id": "up-stmt", "data": {"timestamp": 1735574400000, "item": []}}).encode()
        if path == "/api/a-share/valuations/snapshot":
            return json.dumps({
                "code": 0, "message": "success", "request_id": "up-val",
                "data": {"timestamp": 1767164400000, "total": 1, "item": [{"thscode": "600519.SH", "ticker": "600519", "name": "贵州茅台", "pe_ttm": 22.1, "pb_mrq": 7.2}]},
            }).encode()
        if path == "/api/a-share/financials/indicators":
            return json.dumps({
                "code": 0, "message": "success", "request_id": "up-ind",
                "data": {"thscode": "600519.SH", "report": "2024-4", "abilities": [{"ability": "profitability", "indicators": [{"index_id": "sale_gross_margin", "value": "92.07"}]}]},
            }).encode()
        return json.dumps({"code": 0, "message": "success", "request_id": "up-ok", "data": {"path": path, "params": params, "item": []}}).encode()

    app.state.hithink_service.transport_override = fake_fuyao

    # Batch snapshot with 1 valid hit, 1 valid empty group, 1 invalid skipped + Chinese name enrichment!
    snap = await legacy.get("/api/hithink/a-share/snapshot?codes=600519,000001,BADCODE")
    assert snap.status_code == 200
    snap_data = snap.json()["data"]
    assert snap_data["skipped"] == ["BADCODE"] and snap_data["total"] == 2
    assert snap_data["items"][0]["name"] == "贵州茅台" and snap_data["items"][0]["empty"] is False
    assert snap_data["items"][1]["thscode"] == "000001.SZ" and snap_data["items"][1]["empty"] is True and snap_data["items"][1]["lastPrice"] is None

    # History supports qfq, hfq, none explicitly
    for adj, provider_adj in (("qfq", "forward"), ("hfq", "backward"), ("none", "none")):
        h = await legacy.get(f"/api/hithink/a-share/history?code=600519&interval=1d&adjust={adj}&start=2025-12-01&end=2025-12-31")
        assert h.status_code == 200
        assert h.json()["data"]["adjust"] == adj and h.json()["data"]["providerAdjust"] == provider_adj

    # All newly integrated domains work cleanly
    batch_fin = await legacy.get("/api/hithink/a-share/financials/batch?statement=income&codes=600519,000001,INVALID")
    assert batch_fin.status_code == 200 and batch_fin.json()["data"]["skipped"] == ["INVALID"]
    assert batch_fin.json()["data"]["items"][1] == {"thscode": "000001.SZ", "timestamp": None, "item": []}

    assert (await legacy.get("/api/hithink/a-share/valuations?codes=600519,000001")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/financials/indicators?code=600519&report=2024-4")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/corporate-actions?code=600519")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/calendar?start_date=2026-01-01&end_date=2026-01-31")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/ipo?market=all&status=upcoming")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/indices/catalog")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/indices/constituents?thscode=885728.TI")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/indices/by-stock?code=600519")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/indices/snapshot?thscodes=000001.SH")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/indices/history?thscode=000001.SH&start=2025-12-01&end=2025-12-31")).status_code == 200
    assert (await legacy.get("/api/hithink/a-share/special/hot-stock-list?limit=10")).status_code == 200
    assert (await legacy.get("/api/hithink/hk-share/ipo/calendar?status=upcoming")).status_code == 200
    assert (await legacy.get("/api/hithink/news/notices?code=600519")).status_code == 200
    assert (await legacy.get("/api/hithink/tickers/list?asset_type=a-share&limit=50")).status_code == 200

    # 7. Populate fresh financials cache, then simulate API Key revocation -> verify circuit breaker + stale fallback!
    fresh_fin = await legacy.get("/api/financials?market=CN&code=600519")
    assert fresh_fin.status_code == 200 and fresh_fin.json()["supported"] is True and fresh_fin.json()["stale"] is False

    # Expire short TTL cache so next call hits upstream with revoked key
    app.state.hithink_service.cache.clear()
    mode["fail"] = "key_invalid"

    # First call fails upstream -> trips breaker -> seamlessly falls back to verified 7-day stale financials!
    degraded_fin = await legacy.get("/api/financials?market=CN&code=600519")
    assert degraded_fin.status_code == 200
    degraded_body = degraded_fin.json()
    assert degraded_body["supported"] is True
    assert degraded_body["stale"] is True and degraded_body["degraded"] is True
    assert degraded_body["fallbackReason"] == "key_invalid"

    # Breaker is now open; config reports degraded health; uncached symbol short-circuits with 0 upstream calls!
    health_cfg = (await legacy.get("/api/hithink/config")).json()["data"]
    assert health_cfg["health"]["degraded"] is True and health_cfg["health"]["state"] == "key_invalid"
    calls_before = len(calls)
    uncached = await legacy.get("/api/hithink/a-share/snapshot?codes=000858")
    assert uncached.status_code == 403 and uncached.json()["code"] == 2003 and uncached.json()["reason"] == "key_invalid"
    assert len(calls) == calls_before  # Short-circuited without hammering upstream!

    # Admin verifies recovered key via POST /api/hithink/test -> breaker resets to healthy!
    mode["fail"] = None
    recovered = await legacy.post("/api/hithink/test", json={})
    assert recovered.status_code == 200 and recovered.json()["data"]["ok"] is True
    assert (await legacy.get("/api/hithink/config")).json()["data"]["health"]["state"] == "healthy"

    # 8. Simulate daily_limited -> verify 429 + X-RateLimit-Kind: daily_limited + Retry-After
    app.state.hithink_service.cache.clear()
    mode["fail"] = "daily_limited"
    limited = await legacy.get("/api/hithink/a-share/valuations?codes=000858")
    assert limited.status_code == 429
    assert limited.json()["code"] == 4001 and limited.json()["reason"] == "daily_limited"
    assert limited.headers.get("x-ratelimit-kind") == "daily_limited"
    assert int(limited.headers.get("retry-after", "0")) > 0
