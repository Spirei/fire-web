"""Project verified executions from the current Longbridge workbook into order search."""

import re
from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from .legacy_order_import import (
    LONG_BRIDGE_ARCHIVE,
    amount,
    archive_bytes,
    code,
    latest_archive,
    longbridge_events,
)
from .portfolio_records import symbol

ZONES = {"US": "America/New_York", "HK": "Asia/Hong_Kong", "CN": "Asia/Shanghai",
         "SG": "Asia/Singapore", "JP": "Asia/Tokyo", "KR": "Asia/Seoul", "UK": "Europe/London"}


def execution_day(stamp, market):
    local = datetime.fromisoformat(stamp).astimezone(ZoneInfo(ZONES[market]))
    trade_day = local.date() + timedelta(days=int(market == "US" and local.hour >= 20))
    return trade_day.isoformat()


def signature(market, stock, side, stamp, quantity, price):
    return (market, stock, side, execution_day(stamp, market), Decimal(str(quantity)), Decimal(str(price)))


def covered_orders(orders, broker_id):
    by_number, by_signature = defaultdict(list), defaultdict(list)
    for row in orders:
        if (row.get("status") != "filled" or row.get("side") not in ("buy", "sell")
                or row.get("market") not in ZONES or not row.get("tradedAt")):
            continue
        proved_broker = broker_id is not None and row.get("brokerAccountId") == broker_id
        reviewed = row.get("reviewedExecution") is not None
        if broker_id and row.get("brokerAccountId") and not proved_broker:
            continue
        if not (proved_broker or reviewed or row.get("executionModel") == "source_registered_history"):
            continue
        market, stock = row["market"], symbol(code(row["code"]), row["market"])
        number = row.get("originalOrderNo")
        if number:
            if proved_broker:
                by_number[(market, stock, row["side"], str(number))].append(row["id"])
            continue
        quantity = row.get("filledQty") or row.get("qty")
        price = row.get("executedPrice") or row.get("price")
        if quantity and price:
            key = signature(market, stock, row["side"], row["tradedAt"], quantity, price)
            by_signature[key].append(row["id"])
    return by_number, by_signature


async def merge_workbook_orders(conn, settings, owner, orders, *, include_evidence=False):
    latest = await latest_archive(conn, settings.instance_id, owner, LONG_BRIDGE_ARCHIVE)
    if latest is None:
        return orders, None
    archive_bytes(latest, instance=settings.instance_id, owner=owner, kind="longbridge-archive")
    # The App can verify a partial range on a second device. Each immutable
    # workbook remains available, and repeated broker order numbers collapse.
    workbook_orders = await (await conn.execute(
        """SELECT DISTINCT ON (item->>'订单号') source.id,item
           FROM legacy_order_import_sources AS source
           CROSS JOIN LATERAL jsonb_array_elements(source.rows) AS item
           WHERE source.owner_id=%s AND source.origin_instance=%s AND source.filename=%s
             AND NOT EXISTS (SELECT 1 FROM legacy_order_import_previews AS p
                             WHERE p.owner_id=source.owner_id AND p.source_id=source.id)
           ORDER BY item->>'订单号',source.created_at DESC,source.id DESC""",
        (owner, settings.instance_id, LONG_BRIDGE_ARCHIVE),
    )).fetchall()
    brokers = await (await conn.execute(
        """SELECT id,name FROM broker_accounts WHERE owner_id=%s AND account_kind='real'
           AND provider_id='longbridge' AND deleted_at IS NULL ORDER BY id LIMIT 2""", (owner,),
    )).fetchall()
    broker = brokers[0] if len(brokers) == 1 else {"id": None, "name": "长桥"}
    by_number, by_signature = covered_orders(orders, broker["id"])
    matched = set()
    source_numbers = defaultdict(list)

    def match(ids, order_no):
        key = next((identifier for identifier in ids if identifier not in matched), None)
        if key is None:
            return False
        matched.add(key)
        source_numbers[key].append(order_no)
        return True

    appended = []
    checked = 0
    for receipt in workbook_orders:
        row = receipt["item"]
        market, currency, order_no = row["市场"], row["币种"], row["订单号"]
        raw_code = code(row["股票代码"])
        stock = symbol(raw_code, market)
        side = "buy" if row["方向"] == "买" else "sell"
        quantity = amount(row["成交数量"], positive=True)
        gross = Decimal(amount(row["成交金额"], positive=True))
        executions, _ = longbridge_events(row, market, raw_code, side, quantity, gross)
        checked += len(executions)
        order_key = (market, stock, side, order_no)
        if match(by_number[order_key], order_no):
            continue
        multiplier = 100 if market == "US" and re.fullmatch(r"[A-Z.]{1,8}\d{6}[CP]\d{6,9}", raw_code) else 1
        if len(executions) > 1 and len({execution_day(stamp, market) for stamp, _, _ in executions}) == 1:
            with localcontext() as context:
                context.prec = 80
                unit_price = gross / Decimal(quantity) / multiplier
            if match(by_signature[signature(market, stock, side, executions[-1][0], quantity, unit_price)], order_no):
                continue
        for index, (stamp, filled, price) in enumerate(executions):
            if match(by_signature[signature(market, stock, side, stamp, filled, price)], order_no):
                continue
            event = f"{order_no}:{index}"
            appended.append({
                "id": f"longbridge-workbook:{event}", "recordId": "", "orderNo": order_no,
                "market": market, "accountMarket": market, "code": stock, "name": row["股票名称"] or stock,
                "side": side, "status": "filled", "currency": currency,
                "qty": filled, "filledQty": filled, "price": price, "executedPrice": price,
                "amount": filled * price * multiplier, "fees": None, "actualFeeKnown": False,
                "orderPrice": None, "realizedPnl": None, "tradedAt": stamp, "createdAt": None,
                "broker": broker["name"], "brokerAccountId": broker["id"], "historyLocked": True,
                "reviewedExecution": {"sourceId": str(receipt["id"]), "eventId": event, "dateOnly": False,
                                      "sortAt": stamp, "cashDate": None},
            })
    report = {"sourceId": str(latest["id"]), "orderCount": len(workbook_orders),
              "executionCount": checked, "addedExecutions": len(appended)}
    if include_evidence:
        report["orders"] = [{"sourceId": str(receipt["id"]), "order": receipt["item"]} for receipt in workbook_orders]
    existing = []
    for row in orders:
        numbers = source_numbers.get(row["id"])
        if numbers:
            primary = row.get("orderNo") or numbers[0]
            row = {**row, "orderNo": primary, "relatedOrderNos": [number for number in numbers if number != primary]}
        existing.append(row)
    return existing + appended, report
