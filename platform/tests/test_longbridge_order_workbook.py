import asyncio
import hashlib
import json
import os
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alcor_api.legacy_order_export import time_text, workbook
from alcor_api.legacy_order_import import OrderImport, at, longbridge_execution, verified_longbridge_archive
from alcor_api.legacy_order_workbooks import LONGBRIDGE_HEADERS, LONGBRIDGE_LOG, build_xlsx, read_sheet
from test_legacy_trade_corrections import draft, native_headers


def order_values(status="已撤销"):
    return [
        status, "US", "TEST", "Synthetic", "卖", "限价单", "120", "45", None, "USD",
        "2026-08-21 07:59:00 ET", None, "45", "80", "3600", "0", "40", "当日有效",
        "盘中+盘前盘后", None, "1171109569108168704", None,
    ]


def broker_book(events, order_no="1171109569108168704"):
    values = order_values()
    values[LONGBRIDGE_HEADERS.index("订单号")] = order_no
    return build_xlsx([("Orders", [LONGBRIDGE_HEADERS, values]),
                       ("Trade Log", [LONGBRIDGE_LOG, *[[order_no, *item[1:]] for item in events]])])


def event(stamp, quantity, price="45", status="部分成交"):
    return ["1171109569108168704", "US", "TEST", "Synthetic", "卖", stamp, status, price, quantity, ""]


def test_archive_accepts_cross_day_verified_fills_and_rejects_summary_only():
    assert len(verified_longbridge_archive(broker_book([
        event("2026-08-21 09:31:01 ET", "20"),
        event("2026-08-24 09:31:01 ET", "60"),
    ]))) == 1
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as rejected:
        verified_longbridge_archive(broker_book([]))
    assert rejected.value.status_code == 422


async def test_archive_persists_once_without_posting_any_trade(client, admin, db):
    fixture = os.environ.get("ALCOR_PRIVATE_LONGBRIDGE_QA_FILE")
    raw = Path(fixture).read_bytes() if fixture else broker_book([event("2026-08-21 09:31:01 ET", "80")])
    digest = hashlib.sha256(raw).hexdigest()
    path = "/api/trading/history/import/longbridge-archive/" + digest
    headers = await native_headers(db, admin)
    assert (await client.get(path, headers=headers)).json() == {"saved": False}
    wrong = await client.put(path, content=raw+b"x", headers=headers)
    assert wrong.status_code == 422
    read_only = await native_headers(db, admin, scope="portfolio.read orders.read")
    assert (await client.put(path, content=raw, headers=read_only)).status_code in (401, 403)
    results = await asyncio.gather(*(client.put(path, content=raw, headers=headers) for _ in range(2)))
    assert [reply.status_code for reply in results] == [200, 200], [reply.text for reply in results]
    receipt = results[0].json()
    assert receipt == results[1].json() == (await client.get(path, headers=read_only)).json()
    assert receipt["saved"] and receipt["sha256"] == digest and receipt["orderCount"] == (433 if fixture else 1)
    original = await client.get("/api/trading/history/import/sources/"+receipt["sourceId"]+"/original", headers=headers)
    assert original.status_code == 200 and original.content == raw
    current = await client.get("/api/trading/history/import/longbridge-archive-current", headers=read_only)
    assert current.status_code == 200 and current.content == raw
    assert current.headers["x-content-sha256"] == digest
    async with db.connection() as conn:
        for table in ("trade_ledger", "legacy_order_import_links", "cash_ledger_entries"):
            row = await (await conn.execute("SELECT count(*) n FROM " + table + " WHERE owner_id=%s", (admin,))).fetchone()
            assert row["n"] == 0


async def test_reviewed_income_is_owner_private_and_rejects_a_stale_update(client, admin, db, settings):
    from alcor_api.cli import create_user

    other = await create_user(settings, "ArchiveOther", "Synthetic9Pass", email="archive-other@example.invalid")
    writer = await native_headers(db, admin)
    reader = await native_headers(db, admin, scope="portfolio.read orders.read")
    outsider = await native_headers(db, other, scope="portfolio.read orders.read")
    prefix = "/api/trading/history/import/reviewed-income-archive"

    owner_digest = hashlib.sha256(f"{settings.public_origin}|{admin}".encode()).hexdigest()

    async def save(symbol, headers, base="none", owner=owner_digest):
        raw = json.dumps({"schema": 1, "owner": owner, "positions": [
            {"market": "HK", "code": symbol, "events": [{"id": "fixture"}]},
        ]}).encode()
        digest = hashlib.sha256(raw).hexdigest()
        result = await client.put(prefix + "/" + digest, content=raw,
                                  headers={**headers, "X-Fire-Archive-Base": base})
        return result, raw, digest

    assert (await client.get(prefix + "-current", headers=reader)).status_code == 204
    forbidden, _, _ = await save("00111", reader)
    assert forbidden.status_code in (401, 403)
    malformed, _, _ = await save("00111", writer, owner="a" * 64)
    assert malformed.status_code == 422
    first, first_bytes, first_hash = await save("00111", writer)
    assert first.status_code == 200, first.text
    assert first.json() == {"saved": True, "sha256": first_hash}
    repeat, _, _ = await save("00111", writer)
    assert repeat.status_code == 200
    assert (await client.get(prefix + "-current", headers=outsider)).status_code == 204
    latest = await client.get(prefix + "-current", headers=reader)
    assert latest.content == first_bytes and latest.headers["x-content-sha256"] == first_hash

    one, two = await asyncio.gather(save("00222", writer, first_hash), save("00333", writer, first_hash))
    assert sorted((one[0].status_code, two[0].status_code)) == [200, 409]
    _, expected, next_hash = one if one[0].status_code == 200 else two
    latest = await client.get(prefix + "-current", headers=reader)
    assert latest.content == expected and latest.headers["x-content-sha256"] == next_hash
    stale, _, _ = await save("00111", writer, next_hash)
    assert stale.status_code == 409

    fixture = os.environ.get("ALCOR_PRIVATE_REVIEWED_INCOME_QA_FILE")
    if fixture:
        positions = json.loads(Path(fixture).read_bytes())["positions"]
    else:
        symbols = ([("CN", str(600100 + i)) for i in range(3)]
                   + [("HK", f"{100 + i:05d}") for i in range(7)]
                   + [("US", f"QA{i:02d}") for i in range(23)])
        positions = [
            {"market": market, "code": symbol, "events": [
                {"id": f"{market}:{symbol}:{index}", "kind": ("buy", "sell", "dividend", "dividend-tax")[index % 4],
                 "date": "2026-01-02", "amount": "10.55", "fee": "0.23"}
                for index in range(20 if number < 20 else 19)
            ]}
            for number, (market, symbol) in enumerate(symbols)
        ]
    raw = json.dumps({"schema": 1, "owner": owner_digest, "positions": positions}, ensure_ascii=False).encode()
    digest = hashlib.sha256(raw).hexdigest()
    bulk = await client.put(prefix + "/" + digest, content=raw,
                            headers={**writer, "X-Fire-Archive-Base": next_hash})
    assert bulk.status_code == 200, bulk.text
    roundtrip = await client.get(prefix + "-current", headers=reader)
    assert roundtrip.status_code == 200
    assert roundtrip.headers["x-content-sha256"] == digest and roundtrip.content == raw
    assert (await client.get(prefix + "-current", headers=outsider)).status_code == 204
    async with db.connection() as conn:
        for table in ("trade_ledger", "legacy_order_import_links", "cash_ledger_entries"):
            row = await (await conn.execute("SELECT count(*) n FROM " + table + " WHERE owner_id=%s", (admin,))).fetchone()
            assert row["n"] == 0


async def test_reviewed_income_reaches_order_query_without_creating_trades(client, admin, db, settings):
    from alcor_api.cli import create_user
    from test_trading import setup

    _, record = await setup(client, name="Reviewed statement test")
    hk_broker, hk = await setup(client, name="Reviewed allotment broker", market="HK", code="00456", currency="HKD")
    writer = await native_headers(db, admin)
    other = await create_user(settings, "OrdersOther", "Synthetic9Pass", email="orders-other@example.invalid")
    other_headers = await native_headers(db, other, scope="portfolio.read orders.read")
    owner = hashlib.sha256(f"{settings.public_origin}|{admin}".encode()).hexdigest()
    events = [
        {"id": "buy", "kind": "buy", "date": "2025-09-03T09:45:00", "quantity": "10", "price": "20", "amount": "201.10", "fee": "1.10"},
        {"id": "dividend", "kind": "dividend", "date": "2025-09-04", "amount": "0.95"},
        {"id": "tax", "kind": "dividend-tax", "date": "2025-09-04", "amount": "0.12345678"},
        {"id": "fee", "kind": "corporate-action-fee", "date": "2025-09-04", "amount": "0.02"},
        {"id": "sell", "kind": "sell", "date": "2025-09-05", "quantity": "10", "price": "21", "amount": "210"},
    ]
    allotment = [
        {"id": "award", "kind": "buy", "date": "2025-08-27", "cashDate": "2025-08-25",
         "quantity": "100", "price": "8", "amount": "800", "fee": "0"},
        {"id": "sell", "kind": "sell", "date": "2025-08-28", "quantity": "100", "price": "9", "amount": "898", "fee": "2"},
    ]
    raw = json.dumps({"schema": 1, "owner": owner, "positions": [
        {"market": record["market"], "code": record["code"], "recordID": record["id"],
         "replacedRecords": [record["id"]], "endingQuantity": "0", "events": events},
        {"market": "HK", "code": hk["code"], "recordID": hk["id"], "allocationBrokerID": hk_broker,
         "replacedRecords": [hk["id"]], "endingQuantity": "0", "settlementCurrency": "HKD", "events": allotment,
         "allocationSale": {"side": "sell", "date": "2025-08-28", "quantity": "100", "price": "9"}},
    ]}).encode()
    original = "/api/trading/history/import/reviewed-income-archive"
    digest = hashlib.sha256(raw).hexdigest()
    signals_before = (await client.get("/api/account/changes")).json()
    assert signals_before["orderHistoryChange"] is None
    saved = await client.put(f"{original}/{digest}", content=raw, headers={**writer, "X-Fire-Archive-Base": "none"})
    assert saved.status_code == 200, saved.text
    signals_after = (await client.get("/api/account/changes")).json()
    assert signals_after["orderHistoryChange"]["stamp"]
    assert signals_after["revisions"]["portfolio"] == signals_before["revisions"]["portfolio"]
    retry = await client.put(f"{original}/{digest}", content=raw, headers={**writer, "X-Fire-Archive-Base": "none"})
    assert retry.status_code == 200, retry.text
    assert (await client.get("/api/account/changes")).json()["orderHistoryChange"] == signals_after["orderHistoryChange"]
    workbook_bytes = broker_book([event("2025-08-21 09:31:01 ET", "80")])
    workbook_digest = hashlib.sha256(workbook_bytes).hexdigest()
    work = await client.put("/api/trading/history/import/longbridge-archive/" + workbook_digest, content=workbook_bytes, headers=writer)
    assert work.status_code == 200, work.text
    assert (await client.get("/api/account/changes")).json()["orderHistoryChange"] != signals_after["orderHistoryChange"]
    path = "/api/v1/orders?scope=history&includeAppOrders=1&includeOrderHistory=1"
    ordinary = await client.get(path, headers=writer)
    assert ordinary.status_code == 200, ordinary.text
    assert ordinary.json()["data"]["orders"] == []
    managed = await client.get(path + "&includeReviewedHistory=1", headers=writer)
    assert managed.status_code == 200, managed.text
    data = managed.json()["data"]
    assert data["reviewedHistory"]["unresolvedPositions"] == 0
    assert data["reviewedHistory"]["fills"] == 4
    cash_events = data["reviewedHistory"]["cashEvents"]
    assert {row["kind"]: (row["amount"], row["currency"], row["direction"]) for row in cash_events} == {
        "dividend": ("0.95", "USD", "credit"),
        "dividend-tax": ("0.12345678", "USD", "debit"),
        "corporate-action-fee": ("0.02", "USD", "debit"),
    }
    assert all(row["recordId"] == record["id"] and row["dateOnly"] for row in cash_events)
    assert data["longbridgeWorkbook"]["orderCount"] == 1
    assert data["longbridgeWorkbook"]["executionCount"] == 1
    workbook_order = next(row for row in data["orders"] if row["code"] == "TEST")
    assert (workbook_order["orderNo"], workbook_order["qty"], workbook_order["fees"]) == ("1171109569108168704", 80, None)
    sell, buy = [row for row in data["orders"] if row["recordId"] == record["id"]]
    assert (sell["side"], sell["reviewedExecution"]["dateOnly"], sell["actualFeeKnown"], sell["fees"]) == ("sell", True, False, None)
    assert (buy["side"], buy["fees"], buy["amount"], buy["settlementAmount"]) == ("buy", 1.10, 200, 201.10)
    assert buy["orderNo"] == "" and buy["historyLocked"]
    assert buy["recordId"] == record["id"] and buy["createdAt"] is None
    hk_sell, hk_buy = [row for row in data["orders"] if row["recordId"] == hk["id"]]
    assert hk_buy["reviewedExecution"]["cashDate"] == "2025-08-25"
    assert hk_buy["brokerAccountId"] == hk_broker and hk_buy["accountMarket"] == "HK"
    assert (hk_sell["settlementCurrency"], hk_sell["settlementAmount"], hk_sell["fees"]) == ("HKD", 898, 2)
    download = await client.get(path + "&includeReviewedHistory=1&download=json", headers=writer)
    assert download.status_code == 200, download.text
    assert download.headers["content-disposition"] == 'attachment; filename="fire-orders.json"'
    current_file = download.json()
    assert {row["id"] for row in current_file["orders"]} == {row["id"] for row in data["orders"]}
    assert current_file["reviewedHistory"]["positions"][0]["events"] == events
    assert current_file["reviewedHistory"]["cashEvents"] == cash_events
    next_workbook = broker_book([event("2025-08-20 10:10:00 ET", "80")], "1171109569108168705")
    next_digest = hashlib.sha256(next_workbook).hexdigest()
    work = await client.put("/api/trading/history/import/longbridge-archive/" + next_digest, content=next_workbook, headers=writer)
    assert work.status_code == 200, work.text
    native = await native_headers(db, admin, scope="portfolio.read portfolio.write")
    synced = {"tradeId": str(uuid4()), "recordId": "native-record", "market": "US", "code": "NVDA", "name": "App order",
              "side": "buy", "quantity": "2", "price": "12.25", "orderPrice": "12.25", "fees": "1", "priceCurrency": "USD",
              "status": "filled", "execution": "recorded", "orderType": "limit",
              "createdAt": "2025-08-20T13:31:00Z", "filledAt": "2025-08-20T13:31:00Z"}
    mirror = await client.post("/api/v2/account-assets/native-orders", json=synced, headers=native)
    assert mirror.status_code == 200, mirror.text
    next_download = await client.get(path + "&includeReviewedHistory=1&download=json", headers=writer)
    assert next_download.status_code == 200, next_download.text
    combined = next_download.json()
    assert combined["longbridgeWorkbook"]["orderCount"] == 2
    assert {row["orderNo"] for row in combined["orders"] if row["code"] == "TEST"} == {"1171109569108168704", "1171109569108168705"}
    assert sum(row["id"] == synced["tradeId"] for row in combined["orders"]) == 1
    assert len(combined["longbridgeWorkbook"]["orders"]) == 2
    assert combined["appOrders"][0]["order"]["quantity"] == "2"
    outside = await client.get(path + "&includeReviewedHistory=1", headers=other_headers)
    assert "reviewedHistory" not in outside.json().get("data", {})
    assert (await client.get(original + "-current", headers=writer)).content == raw
    async with db.connection() as conn:
        for table in ("trade_ledger", "legacy_order_import_links"):
            row = await (await conn.execute("SELECT count(*) AS n FROM " + table + " WHERE owner_id=%s", (admin,))).fetchone()
            assert row["n"] == 0


def test_cancelled_order_keeps_real_partial_executions_and_exact_original_id():
    row, = read_sheet(broker_book([
        event("2026-08-21 09:30:15 ET", "20"),
        event("2026-08-21 09:31:01 ET", "60"),
        event("2026-08-21 09:32:00 ET", "40", status="已撤销"),
    ]))
    assert row["订单号"] == "1171109569108168704"
    assert row["_hasExecution"] == "true"
    assert "费用" not in row
    assert longbridge_execution(row, "US", "TEST", "sell", "80", Decimal(3600)) == ("2026-08-21T13:31:01+00:00", "45", 2)


def test_conflicting_or_cross_day_log_requires_separate_review():
    row, = read_sheet(broker_book([event("2026-08-21 09:31:01 ET", "79")]))
    with pytest.raises(ValueError, match="股数或总额"):
        longbridge_execution(row, "US", "TEST", "sell", "80", Decimal(3600))
    row, = read_sheet(broker_book([
        event("2026-08-21 09:30:15 ET", "20"),
        event("2026-08-24 09:31:01 ET", "60"),
    ]))
    with pytest.raises(ValueError, match="跨交易日"):
        longbridge_execution(row, "US", "TEST", "sell", "80", Decimal(3600))


def test_compatible_export_preserves_available_facts_and_real_fee_for_reimport():
    order = {
        "id": "fire_1", "market": "US", "code": "TEST", "name": "Synthetic", "side": "sell", "status": "filled",
        "qty": Decimal(80), "price": Decimal(45), "amount": Decimal(3600), "fees": Decimal("1.83"),
        "filledQty": None, "executedPrice": None, "orderNo": "22460001", "originalOrderNo": "1171109569108168704",
        "tradedAt": "2026-08-21T13:31:01+00:00",
    }
    row, = read_sheet(workbook([order], False, include_fees=True, longbridge_layout=True))
    assert row["_sourceFormat"] == "fire-order-export"
    assert row["成交时间"] == order["tradedAt"] and row["委托时间"] == "—"
    assert row["费用"] == "1.83"
    assert row["原券商订单号"] == order["originalOrderNo"]
    assert row["成交金额"] == "3600"
    assert row["成交数量"] == "80" and row["成交均价"] == "45"


@pytest.mark.asyncio
async def test_preview_distinguishes_existing_time_correction_from_a_new_order_without_paid_fees():
    class Rows:
        async def execute(self, query, args):
            assert args == ("owner",)
            self.result = [{
                "id": "security", "market": "US", "code": "TEST",
                "broker_account_id": "account", "account_kind": "real",
            }] if "portfolio_records" in query else []
            return self

        async def fetchall(self):
            return self.result

    rows = read_sheet(broker_book([event("2026-08-21 09:31:01 ET", "80")]))
    existing = {
        "id": "registered-trade", "recordId": "security", "market": "US", "code": "TEST", "side": "sell",
        "status": "filled", "qty": 80, "price": 45, "amount": 3600, "tradedAt": "2026-08-21T11:59:00+00:00",
        "brokerAccountId": "account",
    }
    plan = await OrderImport(None).plan(Rows(), SimpleNamespace(id="owner"), rows, {}, {"orders": [existing]})
    row, = plan["rows"]
    assert row["state"] == "blocked" and row["requiresCorrection"]
    assert row["existingOrderId"] == "registered-trade" and row["matchBasis"] == "matching_original_terms"
    assert row["tradedAt"] == "2026-08-21T13:31:01+00:00"
    existing["tradedAt"] = row["tradedAt"]
    plan = await OrderImport(None).plan(Rows(), SimpleNamespace(id="owner"), rows, {}, {"orders": [existing]})
    assert plan["rows"][0]["state"] == "duplicate"
    existing["originalOrderNo"] = "1171109569108168705"
    plan = await OrderImport(None).plan(Rows(), SimpleNamespace(id="owner"), rows, {}, {"orders": [existing]})
    assert plan["rows"][0]["state"] == "blocked" and "实付费用" in plan["rows"][0]["reason"]
    assert "existingOrderId" not in plan["rows"][0]
    plan = await OrderImport(None).plan(Rows(), SimpleNamespace(id="owner"), rows, {}, {"orders": []})
    assert plan["rows"][0]["state"] == "blocked" and "实付费用" in plan["rows"][0]["reason"]
    assert plan["rows"][0]["amount"] == "3600" and not plan["rows"][0]["feesKnown"]


async def preview_book(client, headers, raw, name="fixture.xlsx", mappings=None):
    response = await client.post("/api/trading/history/import/preview", headers=headers,
                                 files={"file": (name, raw)}, data={"mappings": json.dumps(mappings or {})})
    assert response.status_code == 200, response.text
    return response.json()


async def submit_book(client, headers, preview):
    command = {"requestId": str(uuid4()), "previewId": preview["previewId"], "confirm": True}
    response = await client.post("/api/trading/history/import/submissions", headers=headers, json=command)
    assert response.status_code == 200, response.text
    return response.json()


async def test_distinct_broker_numbers_preserve_simultaneous_fills_and_replay(client, admin, db):
    from test_trading import setup

    await setup(client, code="TEST", amount="20000")
    headers = await native_headers(db, admin)

    def fills(*numbers):
        orders, events = [LONGBRIDGE_HEADERS + ["费用"]], [LONGBRIDGE_LOG]
        for number in numbers:
            order = order_values() + ["1.83"]
            trade = event("2026-08-21 09:31:01 ET", "80")
            order[LONGBRIDGE_HEADERS.index("订单号")] = trade[0] = number
            order[4] = trade[4] = "买"
            orders.append(order)
            events.append(trade)
        return build_xlsx([("Orders", orders), ("Trade Log", events)])

    numbers = ["1171109569108168704", "1171109569108168705", "1171109569108168706"]
    pair = await preview_book(client, headers, fills(*numbers[:2]))
    assert [r["state"] for r in pair["rows"]] == ["ready", "ready"]
    first = await submit_book(client, headers, pair)
    assert first["imported"] == 2 and not first["partial"], first
    combined = await preview_book(client, headers, fills(*numbers))
    assert [r["state"] for r in combined["rows"]] == ["duplicate", "duplicate", "ready"]
    second = await submit_book(client, headers, combined)
    assert second["imported"] == 1 and not second["partial"], second
    repeat = await preview_book(client, headers, fills(*numbers))
    assert repeat["duplicated"] == 3
    snapshot = (await client.get("/api/v2/account-assets/trading", headers=headers)).json()["data"]
    assert sorted(o["originalOrderNo"] for o in snapshot["orders"]) == numbers
    assert snapshot["positions"][0]["qty"] == 240


@pytest.mark.parametrize("longbridge_layout", [False, True])
async def test_fire_export_preserves_broker_identity_and_original_number(client, admin, db, longbridge_layout):
    from test_trading import setup

    account, record = await setup(client, code="TEST")
    headers = await native_headers(db, admin)

    def book(broker, original="1171109569108168704", stamp="2026-08-21T13:31:01+00:00"):
        order = {"id": "fire_1", "market": "US", "code": "TEST", "name": "Synthetic", "side": "buy", "status": "filled",
                 "qty": 5, "price": 45, "amount": 225, "fees": "1.83", "orderNo": "22460001", "originalOrderNo": original,
                 "brokerAccountId": broker, "tradedAt": stamp}
        orders = [order]
        if broker == account and original is None:
            orders.append({**order, "id": "fire_2", "orderNo": "22460002", "originalOrderNo": "1234"})
        return workbook(orders, False, include_fees=True, longbridge_layout=longbridge_layout)

    for mapping in ({}, {"1": {"recordId": record["id"]}}):
        wrong = await preview_book(client, headers, book("other-account"), mappings=mapping)
        assert wrong["rows"][0]["state"] == "blocked"
    await setup(client, code="TEST", name="Other brokerage")
    missing = await preview_book(client, headers, book(account, None))
    assert not missing["rows"][0]["originalOrderNo"]
    assert [r["state"] for r in missing["rows"]] == ["blocked", "blocked"]
    right = await preview_book(client, headers, book(account))
    assert right["rows"][0]["originalOrderNo"] == "1171109569108168704"
    assert (await submit_book(client, headers, right))["imported"] == 1
    snapshot = (await client.get("/api/v2/account-assets/trading", headers=headers)).json()["data"]
    order, = snapshot["orders"]
    assert (order["brokerAccountId"], order["originalOrderNo"]) == (account, "1171109569108168704")
    assert (await preview_book(client, headers, book(account)))["duplicated"] == 1
    conflicting = await preview_book(client, headers, book(account, stamp="2026-08-21T13:31:02+00:00"))
    assert conflicting["rows"][0]["state"] == "blocked"


async def test_broker_receipt_conflict_is_scoped_to_the_account(client, admin, db):
    from test_trading import setup

    account, first = await setup(client, code="TEST", amount="20000")
    other, record = await setup(client, code="TEST", amount="20000", name="Other brokerage")
    headers = await native_headers(db, admin)

    def book(direction, stamp):
        order = order_values() + ["1.83"]
        trade = event(stamp, "80")
        order[LONGBRIDGE_HEADERS.index("方向")] = trade[LONGBRIDGE_LOG.index("方向")] = direction
        return build_xlsx([("Orders", [LONGBRIDGE_HEADERS + ["费用"], order]),
                           ("Trade Log", [LONGBRIDGE_LOG, trade])])

    buy = book("买", "2026-08-21 09:31:01 ET")
    original = await preview_book(client, headers, buy, mappings={"1": {"recordId": first["id"]}})
    assert (await submit_book(client, headers, original))["imported"] == 1
    reverse = await preview_book(client, headers, book("卖", "2026-08-21 09:31:02 ET"))
    assert reverse["rows"][0]["state"] == "blocked" and "原订单号" in reverse["rows"][0]["reason"]
    assert (await submit_book(client, headers, reverse))["imported"] == 0
    snapshot = (await client.get("/api/v2/account-assets/trading", headers=headers)).json()["data"]
    assert sum(p["qty"] for p in snapshot["positions"]) == 80 and len(snapshot["orders"]) == 1
    assert snapshot["cash"]["nativeBalancesByCurrency"]["USD"] == 36398.17

    second = await preview_book(client, headers, buy, mappings={"1": {"recordId": record["id"]}})
    assert second["rows"][0]["state"] == "ready" and "existingOrderId" not in second["rows"][0]
    assert (await submit_book(client, headers, second))["imported"] == 1
    snapshot = (await client.get("/api/v2/account-assets/trading", headers=headers)).json()["data"]
    assert {o["brokerAccountId"] for o in snapshot["orders"]} == {account, other}
    assert len({o["originalOrderNo"] for o in snapshot["orders"]}) == 1


@pytest.mark.parametrize("longbridge_layout", [False, True])
async def test_identical_numbers_with_different_decimal_scales(client, admin, db, longbridge_layout):
    from test_trading import setup

    account, _ = await setup(client, code="TEST", amount="20000")
    headers = await native_headers(db, admin)
    first = {"id": "fire_1", "market": "US", "code": "TEST", "name": "Synthetic", "side": "buy", "status": "filled",
             "qty": "5", "price": "45", "amount": "225", "fees": "1.83", "orderNo": "22460001", "originalOrderNo": None,
             "brokerAccountId": account, "tradedAt": "2026-08-21T13:31:01+00:00"}
    second = {**first, "id": "fire_2", "orderNo": "22460002", "qty": "5.0", "price": "45.00", "fees": "1.830"}

    async def preview(*rows):
        return await preview_book(client, headers, workbook(rows, False, include_fees=True, longbridge_layout=longbridge_layout))

    numbered = {**second, "originalOrderNo": "1234"}
    for pair in ((first, numbered), (numbered, first), (first, {**second, "fees": "1.84"})):
        plan = await preview(*pair)
        assert [row["state"] for row in plan["rows"]] == ["blocked", "blocked"]
        assert (await submit_book(client, headers, plan))["imported"] == 0
    for pair in (({**first, "originalOrderNo": "1234"}, numbered), (first, second)):
        plan = await preview(*pair)
        assert [row["state"] for row in plan["rows"]] == ["ready", "duplicate"]
    assert (await submit_book(client, headers, plan))["imported"] == 1
    assert (await preview(second))["duplicated"] == 1
    snapshot = (await client.get("/api/v2/account-assets/trading", headers=headers)).json()["data"]
    assert snapshot["positions"][0]["qty"] == 5
    assert snapshot["cash"]["nativeBalancesByCurrency"]["USD"] == 19773.17


async def test_history_export_round_trips_subsecond_fills(client, admin, db):
    from test_trading import setup

    _, record = await setup(client, code="TEST")
    headers = await native_headers(db, admin)
    trading = "/api/v2/account-assets/trading"
    initial = (await client.get(trading, headers=headers)).json()["data"]
    command = draft(admin, record, initial, tradedAt="2026-09-01T12:00:00.123Z")
    checked = await client.post(trading + "/preview", headers=headers, json=command)
    assert checked.status_code == 200, checked.text
    posted = await client.post(trading + "/submissions", headers=headers, json={**command, "requestId": str(uuid4())})
    assert posted.status_code == 200, posted.text
    for query in ("", "?format=longbridge"):
        exported = await client.get("/api/trading/history/export" + query, headers=headers)
        assert exported.status_code == 200
        row, = read_sheet(exported.content)
        assert at(row["成交时间"]) == at(command["tradedAt"])
        plan = await preview_book(client, headers, exported.content)
        assert plan["duplicated"] == 1
        assert (await submit_book(client, headers, plan))["imported"] == 0


@pytest.mark.parametrize("stamp", [
    "2026-09-01T12:00:00.123456Z", "2026-11-01T05:30:00.1Z", "2026-11-01T06:30:00.1Z",
])
def test_local_export_time_preserves_microseconds_and_dst_offset(stamp):
    assert at(time_text(stamp, "US")) == at(stamp)


async def test_archive_operation_ids_distinguish_read_and_write(app):
    path = app.openapi()["paths"]["/api/trading/history/import/longbridge-archive/{digest}"]
    assert path["get"]["operationId"] != path["put"]["operationId"]


async def test_preview_name_is_not_archive_identity(client, admin, db):
    headers = await native_headers(db, admin)
    prefix = "/api/trading/history/import/"
    path = prefix + "longbridge-archive"
    raw = broker_book([event("2026-08-21 09:31:01 ET", "80")])
    digest = hashlib.sha256(raw).hexdigest()
    saved = await client.put(path + "/" + digest, content=raw, headers=headers)
    assert saved.status_code == 200, saved.text
    signal = (await client.get("/api/account/changes")).json()["orderHistoryChange"]
    workbook_preview = broker_book([event("2026-08-21 09:31:01 ET", "80")], "1171109569108168705")
    for name in ("longbridge-verified.xlsx", "broker-income-v1.json"):
        preview = await preview_book(client, headers, workbook_preview, name)
        original = await client.get(prefix + "sources/" + preview["sourceId"] + "/original", headers=headers)
        assert original.status_code == 200 and original.content == workbook_preview
    current = await client.get(path + "-current", headers=headers)
    assert current.status_code == 200 and current.content == raw
    assert (await client.get(prefix + "reviewed-income-archive-current", headers=headers)).status_code == 204

    assert (await client.get("/api/account/changes")).json()["orderHistoryChange"] == signal
    history = await client.get("/api/v1/orders?scope=history&includeAppOrders=1&includeOrderHistory=1&includeReviewedHistory=1",
                               headers=headers)
    assert history.status_code == 200, history.text
    assert history.json()["data"]["longbridgeWorkbook"]["orderCount"] == 1

    owner = hashlib.sha256(f"{db.settings.public_origin.rstrip('/')}|{admin}".encode()).hexdigest()
    income = json.dumps({"schema": 1, "owner": owner, "positions": [
        {"market": "HK", "code": "00111", "events": [{"id": "fixture"}]},
    ]}).encode()
    digest = hashlib.sha256(income).hexdigest()
    saved = await client.put(prefix + "reviewed-income-archive/" + digest, content=income,
                             headers={**headers, "X-Fire-Archive-Base": "none"})
    assert saved.status_code == 200, saved.text
    assert (await client.get(prefix + "reviewed-income-archive-current", headers=headers)).content == income


def test_numbered_orders_are_not_candidates_for_other_workbook_receipts():
    from alcor_api.longbridge_order_history import covered_orders

    order = {"id": "trade", "brokerAccountId": "account", "market": "US", "code": "TEST", "side": "buy",
             "status": "filled", "qty": 5, "price": 45, "tradedAt": "2026-08-21T13:31:01+00:00"}
    numbered, by_terms = covered_orders([{**order, "originalOrderNo": "1234"}], "account")
    assert numbered == {("US", "TEST", "buy", "1234"): ["trade"]} and not by_terms
    numbered, by_terms = covered_orders([order], "account")
    assert not numbered and list(by_terms.values()) == [["trade"]]
