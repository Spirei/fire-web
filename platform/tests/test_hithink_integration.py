"""Isolated PG + HTTP regression tests for Hithink integration and OpenAPI 3.1 conventions."""

import json
from uuid import uuid4

import httpx
import pytest
from alcor_api.market_contract import Query
from alcor_api.market_hithink import (
    HithinkError,
    decode_envelope,
    installed,
    map_financials_to_panel,
    parse,
    thscode,
)
from test_legacy_site_settings import legacy  # noqa: F401


def test_hithink_thscode_and_query_capabilities():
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

    assert installed(Query("latest", "CN", "600519"))
    assert installed(Query("bars", "CN", "600519", frame="day", adjust="qfq", start="2026-01-01", through="2026-02-01"))
    assert installed(Query("bars", "CN", "600519", frame="week", adjust="hfq", start="2026-01-01", through="2026-02-01"))
    assert installed(Query("bars", "CN", "600519", frame="month", adjust="none", start="2026-01-01", through="2026-02-01"))
    assert not installed(Query("bars", "CN", "600519", frame="minute", adjust="none", start="2026-01-01", through="2026-01-02"))
    assert not installed(Query("latest", "US", "AAPL"))


def test_hithink_parse_snapshot_bars_and_error_envelopes():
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
    assert facts[0]["currency"] == "CNY"

    q_bars = Query("bars", "CN", "600519", frame="day", adjust="qfq", start="2025-12-29", through="2025-12-31")
    # 2025-12-30 00:00:00 Asia/Shanghai = 2025-12-29T16:00:00Z = 1767024000000 ms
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
    bar_facts, bar_issues, bar_cursor = parse(bars_raw, q_bars)
    assert not bar_issues and bar_cursor is None and len(bar_facts) == 1
    assert bar_facts[0]["o"] == "1500.0" and bar_facts[0]["c"] == "1520.5" and bar_facts[0]["v"] == "1234567"

    with pytest.raises(HithinkError) as exc_rate:
        decode_envelope(json.dumps({"code": 4001, "message": "daily_limited", "request_id": "r1", "data": None}).encode())
    assert exc_rate.value.code == 4001 and exc_rate.value.http_status == 429 and exc_rate.value.rate_limit_kind == "daily_limited"

    with pytest.raises(HithinkError) as exc_auth:
        decode_envelope(json.dumps({"code": 2003, "message": "Invalid API key", "request_id": "r2", "data": None}).encode())
    assert exc_auth.value.code == 2003 and exc_auth.value.http_status == 403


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
    assert mapped["company"] == "贵州茅台"
    assert mapped["currency"] == "CNY"
    assert len(mapped["metrics"]["revenue"]) == 1
    assert mapped["metrics"]["grossProfit"] == []  # operating_costs is None -> never fabricated
    assert mapped["metrics"]["cash"] == []  # cash is None -> never zero-filled
    assert mapped["valuation"]["peTtm"] == 21.35
    assert mapped["valuation"]["pbMrq"] is None


@pytest.mark.asyncio
async def test_hithink_config_test_financials_and_openapi_end_to_end(legacy, app, monkeypatch):  # noqa: F811
    async def fake_resolve(host, port):
        return ["8.8.8.8"]

    monkeypatch.setattr("alcor_api.hithink_api.resolve", fake_resolve)
    # 1. OpenAPI 3.1 & llms.txt contracts
    oa = await legacy.get("/api/docs/openapi.json")
    assert oa.status_code == 200
    spec = oa.json()
    assert spec["openapi"] == "3.1.0"
    assert "/api/hithink/config" in spec["paths"]
    assert "/api/financials" in spec["paths"]

    oa_v2 = await legacy.get("/api/v2/openapi.json")
    assert oa_v2.status_code == 200 and oa_v2.headers.get("x-alcor-api-version") == "2"

    llms = await legacy.get("/api/docs/llms.txt")
    assert llms.status_code == 200 and "Alcor" in llms.text and "/api/hithink/config" in llms.text

    # 2. Unauthenticated client cannot read or modify Hithink config
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as anon:
        denied = await anon.get("/api/hithink/config")
        assert denied.status_code == 401
        denied_body = denied.json()
        assert denied_body["code"] == 2001 and denied_body["data"] is None and denied_body["request_id"]

    # 3. Initial CN financials before API key configured returns helpful disabled payload
    before_fin = await legacy.get("/api/financials?market=CN&code=600519")
    assert before_fin.status_code == 200
    assert before_fin.json()["supported"] is False
    assert "同花顺金融数据" in before_fin.json()["error"]

    # 4. Admin reads initial Hithink config
    cfg_resp = await legacy.get("/api/hithink/config")
    assert cfg_resp.status_code == 200
    assert cfg_resp.headers.get("x-request-id") == cfg_resp.json()["request_id"]
    cfg = cfg_resp.json()["data"]
    assert cfg["apiKeyConfigured"] is False and cfg["enabled"] is False
    revision = cfg["revision"]

    # 5. Admin saves encrypted API Key + enables capabilities
    secret_key = "ht_live_secret_test_key_998877"
    save_rid = str(uuid4())
    saved_resp = await legacy.put(
        "/api/hithink/config",
        json={
            "requestId": save_rid,
            "expectedRevision": revision,
            "enabled": True,
            "enableFinancials": True,
            "enableQuotes": True,
            "apiKeyAction": "set",
            "apiKey": secret_key,
        },
    )
    assert saved_resp.status_code == 200, saved_resp.text
    assert secret_key not in saved_resp.text  # Never echoes plaintext key!
    saved = saved_resp.json()["data"]
    assert saved["apiKeyConfigured"] is True
    assert saved["enabled"] is True
    assert saved["quoteSourceConfigured"] is True
    assert saved["capabilities"]["aShareFinancials"] is True
    assert saved["capabilities"]["aShareQuotes"] is True

    # Stale revision rejected with 409 / code 1004
    stale = await legacy.put(
        "/api/hithink/config",
        json={
            "requestId": str(uuid4()),
            "expectedRevision": revision,
            "enabled": True,
            "enableFinancials": True,
            "enableQuotes": True,
            "apiKeyAction": "keep",
        },
    )
    assert stale.status_code == 409 and stale.json()["code"] == 1004 and stale.json()["data"] is None

    # 6. Inject controlled Fuyao mock transport and test connection + financials + snapshot + history + search
    seen_calls = []

    async def fake_fuyao(path, params, headers):
        seen_calls.append((path, params, headers.get("X-api-key")))
        if headers.get("X-api-key") != secret_key:
            return json.dumps({"code": 2003, "message": "Invalid API key", "request_id": "up-bad", "data": None}).encode()
        if path == "/api/a-share/prices/snapshot":
            return json.dumps({
                "code": 0,
                "message": "success",
                "request_id": "up-snap-1",
                "data": {
                    "timestamp": 1767164400000,
                    "total": 1,
                    "item": [{
                        "thscode": "600519.SH",
                        "ticker": "600519",
                        "last_price": 1528.88,
                        "price_change": 18.88,
                        "price_change_ratio_pct": 1.25,
                        "open_price": 1512.0,
                        "high_price": 1532.0,
                        "low_price": 1509.0,
                        "prev_price": 1510.0,
                        "volume": 2500000,
                        "turnover": 3810000000.0,
                    }],
                },
            }).encode()
        if path == "/api/a-share/financials/income-statements":
            return json.dumps({
                "code": 0,
                "message": "success",
                "request_id": "up-inc-1",
                "data": {
                    "timestamp": 1735574400000,
                    "item": [{
                        "thscode": "600519.SH",
                        "ticker": "600519",
                        "period": "quarterly",
                        "fiscal_year": 2024,
                        "fiscal_period": "Q4",
                        "period_end_ms": 1735574400000,
                        "currency": "CNY",
                        "operating_income": 174144000000,
                        "operating_costs": 13800000000,
                        "operating_profit": 119000000000,
                        "parent_holder_net_profit": 86228000000,
                        "basic_eps": 68.64,
                    }],
                },
            }).encode()
        if path == "/api/a-share/financials/balance-sheets":
            return json.dumps({
                "code": 0,
                "message": "success",
                "request_id": "up-bal-1",
                "data": {
                    "timestamp": 1735574400000,
                    "item": [{
                        "thscode": "600519.SH",
                        "ticker": "600519",
                        "period": "quarterly",
                        "fiscal_year": 2024,
                        "fiscal_period": "Q4",
                        "period_end_ms": 1735574400000,
                        "currency": "CNY",
                        "assets_total": 298945000000,
                        "total_debt": 56000000000,
                        "cash": 155000000000,
                    }],
                },
            }).encode()
        if path == "/api/a-share/financials/cash-flow-statements":
            return json.dumps({
                "code": 0,
                "message": "success",
                "request_id": "up-cf-1",
                "data": {
                    "timestamp": 1735574400000,
                    "item": [{
                        "thscode": "600519.SH",
                        "ticker": "600519",
                        "period": "quarterly",
                        "fiscal_year": 2024,
                        "fiscal_period": "Q4",
                        "period_end_ms": 1735574400000,
                        "currency": "CNY",
                        "act_cash_flow_net": 92464000000,
                        "pay_fixed_assets_etc_cash": 4200000000,
                    }],
                },
            }).encode()
        if path == "/api/a-share/valuations/snapshot":
            return json.dumps({
                "code": 0,
                "message": "success",
                "request_id": "up-val-1",
                "data": {
                    "timestamp": 1767164400000,
                    "total": 1,
                    "item": [{
                        "thscode": "600519.SH",
                        "ticker": "600519",
                        "name": "贵州茅台",
                        "pe_ttm": 22.1,
                        "pe_mrq": 21.5,
                        "pb_mrq": 7.2,
                        "ps_ttm": 10.8,
                        "pcf_ttm": 20.1,
                    }],
                },
            }).encode()
        if path == "/api/a-share/financials/indicators":
            return json.dumps({
                "code": 0,
                "message": "success",
                "request_id": "up-ind-1",
                "data": {
                    "thscode": "600519.SH",
                    "report": "2024-4",
                    "abilities": [{"ability": "profitability", "indicators": [{"index_id": "sale_gross_margin", "value": "92.07"}]}],
                },
            }).encode()
        if path == "/api/a-share/prices/historical":
            return json.dumps({
                "code": 0,
                "message": "success",
                "request_id": "up-hist-1",
                "data": {
                    "timestamp": 1767024000000,
                    "item": [{
                        "date_ms": 1767024000000,
                        "open_price": 1500.0,
                        "high_price": 1530.0,
                        "low_price": 1495.0,
                        "close_price": 1528.88,
                        "volume": 2500000,
                        "turnover": 3810000000.0,
                    }],
                },
            }).encode()
        if path == "/api/meta/tickers/search":
            return json.dumps({
                "code": 0,
                "message": "success",
                "request_id": "up-search-1",
                "data": {"item": [{"thscode": "600519.SH", "name": "贵州茅台", "asset_type": "a-share"}]},
            }).encode()
        raise AssertionError(f"unexpected path: {path}")

    app.state.hithink_service.transport_override = fake_fuyao

    # Test connection using saved key
    probe = await legacy.post("/api/hithink/test", json={})
    assert probe.status_code == 200
    probe_data = probe.json()["data"]
    assert probe_data["ok"] is True and probe_data["price"] == 1528.88 and probe_data["upstreamRequestId"] == "up-snap-1"

    # Test connection with invalid preview key does not overwrite saved key
    bad_probe = await legacy.post("/api/hithink/test", json={"apiKey": "wrong_key"})
    assert bad_probe.status_code == 200 and bad_probe.json()["data"]["ok"] is False and bad_probe.json()["data"]["code"] == 2003

    # StockDetail /api/financials?market=CN&code=600519 now works!
    cn_fin = await legacy.get("/api/financials?market=CN&code=600519")
    assert cn_fin.status_code == 200, cn_fin.text
    fin_body = cn_fin.json()
    assert fin_body["supported"] is True
    assert fin_body["company"] == "贵州茅台"
    assert fin_body["currency"] == "CNY"
    assert fin_body["source"] == "同花顺金融数据"
    assert fin_body["metrics"]["revenue"][0]["value"] == 174144000000.0
    assert fin_body["metrics"]["grossProfit"][0]["value"] == 160344000000.0
    assert fin_body["valuation"]["peTtm"] == 22.1
    assert fin_body["indicators"]["report"] == "2024-4"

    # Cached second read hits zero upstream calls
    calls_before = len(seen_calls)
    cn_fin_2 = await legacy.get("/api/hithink/a-share/financials?code=600519")
    assert cn_fin_2.status_code == 200 and cn_fin_2.json()["code"] == 0
    assert len(seen_calls) == calls_before

    # Snapshot, history, and search endpoints return canonical envelope
    snap = await legacy.get("/api/hithink/a-share/snapshot?codes=600519")
    assert snap.status_code == 200 and snap.json()["code"] == 0 and snap.json()["data"]["items"][0]["lastPrice"] == 1528.88

    hist = await legacy.get("/api/hithink/a-share/history?code=600519&interval=1d&adjust=qfq&start=2025-12-01&end=2025-12-31")
    assert hist.status_code == 200 and hist.json()["code"] == 0 and hist.json()["data"]["items"][0]["close"] == 1528.88

    searched = await legacy.get("/api/hithink/tickers/search?q=茅台")
    assert searched.status_code == 200 and searched.json()["code"] == 0 and searched.json()["data"]["items"][0]["thscode"] == "600519.SH"

    # 7. Clearing API Key disables Hithink cleanly
    current_cfg = (await legacy.get("/api/hithink/config")).json()["data"]
    cleared = await legacy.put(
        "/api/hithink/config",
        json={
            "requestId": str(uuid4()),
            "expectedRevision": current_cfg["revision"],
            "enabled": False,
            "enableFinancials": True,
            "enableQuotes": True,
            "apiKeyAction": "clear",
        },
    )
    assert cleared.status_code == 200 and cleared.json()["data"]["apiKeyConfigured"] is False
    after_clear = await legacy.get("/api/financials?market=CN&code=600519")
    assert after_clear.status_code == 200 and after_clear.json()["supported"] is False
