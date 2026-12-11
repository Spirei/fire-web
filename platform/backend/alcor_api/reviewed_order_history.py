"""Read-only statement executions for the Data Management order search."""

import hashlib
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP, localcontext
from zoneinfo import ZoneInfo

from .legacy_order_import import (
    REVIEWED_INCOME_ARCHIVE, archive_bytes, latest_archive, reviewed_income_archive,
)

ZONES = {"CN": ZoneInfo("Asia/Shanghai"), "HK": ZoneInfo("Asia/Hong_Kong"), "US": ZoneInfo("America/New_York")}
CURRENCIES = {"CN": "CNY", "HK": "HKD", "US": "USD"}
SIDES = {"buy", "sell"}
OTHER_EVENTS = {"dividend", "dividend-tax", "corporate-action-fee"}


def amount(value):
    if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]{1,22}(?:\.[0-9]{1,12})?", value):
        raise ValueError("invalid statement amount")
    return Decimal(value)


def execution_time(value, zone):
    if not isinstance(value, str):
        raise ValueError("invalid statement date")
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return datetime.combine(date.fromisoformat(value), datetime.min.time(), zone)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}", value):
        raise ValueError("invalid statement timestamp")
    return datetime.fromisoformat(value).replace(tzinfo=zone)


def option_time(value, zone):
    stamp = datetime.fromisoformat(value)
    return stamp.replace(tzinfo=zone) if stamp.tzinfo is None else stamp.astimezone(zone)


def statement_orders(position, record, source_id):
    market, code = position["market"], position["code"]
    currency = CURRENCIES[market]
    settlement = position.get("settlementCurrency") or currency
    if settlement != currency and (market, settlement) != ("HK", "CNY"):
        raise ValueError("invalid settlement currency")
    if market == "HK" and settlement == "CNY" and record["account_market"] != "CN":
        raise ValueError("stock connect identity differs")
    zone = ZONES[market]
    current = Decimal(0)
    events = {}
    for row in position["events"]:
        key = row["id"]
        if not isinstance(key, str) or not 1 <= len(key) <= 128 or key in events:
            raise ValueError("invalid transaction identity")
        events[key] = (row, execution_time(row["date"], zone))

    ordering = []
    for row, stamp in events.values():
        anchor = row.get("after")
        if anchor is not None:
            other, order_time = events[anchor]
            if (len(row["date"]) != 10 or len(other["date"]) != 19 or other.get("after") is not None
                    or row["kind"] not in SIDES or other["kind"] not in SIDES or stamp.date() != order_time.date()):
                raise ValueError("invalid transaction order")
        else:
            order_time = stamp
        ordering.append((order_time, anchor is not None, row["id"], row, stamp))
    ordering.sort()

    result = []
    cash_events = []
    for order_time, _, key, row, stamp in ordering:
        side = row["kind"]
        net = amount(row["amount"])
        if net <= 0 or side not in SIDES | OTHER_EVENTS:
            raise ValueError("invalid transaction type or amount")
        if side in OTHER_EVENTS:
            cash_events.append({
                "id": f"reviewed-cash:{record['id']}:{key}",
                "sourceId": source_id, "eventId": key, "recordId": record["id"],
                "brokerAccountId": record.get("broker_account_id"), "market": market,
                "code": code, "kind": side, "bookedDate": row["date"],
                "dateOnly": len(row["date"]) == 10, "amount": row["amount"],
                "currency": settlement, "direction": "credit" if side == "dividend" else "debit",
                "authority": "reviewed_broker_source",
            })
            continue
        quantity, price = amount(row["quantity"]), amount(row["price"])
        fee = None if row.get("fee") is None else amount(row["fee"])
        with localcontext() as context:
            context.prec = 80
            gross = quantity * price
            if (quantity <= 0 or price <= 0 or (fee is not None and fee < 0)
                    or (settlement != currency and (fee is None or fee >= net))
                    or (settlement == currency and net != gross + (fee or 0) * (1 if side == "buy" else -1))):
                raise ValueError("statement execution total differs")
            current += quantity if side == "buy" else -quantity
        if current < 0:
            raise ValueError("invalid share chain")
        cash_day = row.get("cashDate")
        if cash_day is not None and (not position.get("allocationSale") or side != "buy"
                                     or date.fromisoformat(cash_day) > stamp.date()):
            raise ValueError("invalid allotment debit")
        executed_price = price
        if row.get("statementUnitPrice") is not None:
            executed_price = amount(row["statementUnitPrice"])
            if not cash_day or fee != 0 or executed_price != price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP):
                raise ValueError("allotment unit price differs from the statement")
        fee_known = fee is not None and row.get("estimatedFee") is not True
        result.append({
            "id": f"reviewed-income:{record['id']}:{key}", "recordId": record["id"], "orderNo": "",
            "market": market, "accountMarket": "CN" if market == "HK" and settlement == "CNY" else market,
            "code": code, "name": record["name"], "side": side, "status": "filled",
            "currency": currency, "settlementCurrency": settlement, "settlementAmount": net,
            "qty": quantity, "price": price, "filledQty": quantity, "executedPrice": executed_price, "amount": gross,
            "fees": fee, "actualFeeKnown": fee_known, "feeCurrency": settlement,
            "feeSource": "broker_reported" if fee_known else "reviewed_rate_estimate" if fee is not None else None,
            "orderPrice": None, "realizedPnl": None, "tradedAt": stamp.isoformat(), "createdAt": None,
            "broker": record["broker"], "apiManaged": False, "historyLocked": True,
            "brokerAccountId": record.get("broker_account_id"),
            "reviewedExecution": {
                "sourceId": source_id, "eventId": key, "dateOnly": len(row["date"]) == 10,
                "sortAt": order_time.isoformat(), "cashDate": cash_day,
            },
        })
    if current != amount(position["endingQuantity"]):
        raise ValueError("ending quantity differs")
    if allocation := position.get("allocationSale"):
        if (market != "HK" or settlement != "HKD" or current != 0 or len(result) != 2
                or result[0]["side"] != "buy" or result[1]["side"] != "sell"
                or allocation["side"] != "sell" or allocation["date"][:10] != result[1]["tradedAt"][:10]
                or amount(allocation["quantity"]) != result[1]["qty"] or amount(allocation["price"]) != result[1]["price"]):
            raise ValueError("invalid allotment statement")
    return result, cash_events


def replacement_ids(position, registered, projected):
    """Only the referenced migrated fills can be superseded in the query."""
    if not registered or not projected:
        return set()
    zone = ZONES[position["market"]]
    proofs = position.get("legacyFills")
    allocation = position.get("allocationSale")
    start = min(row["tradedAt"][:10] for row in projected)
    end = max(row["tradedAt"][:10] for row in projected)
    if position.get("before"):
        cutoff = date.fromisoformat(position["before"])
        if cutoff <= date.fromisoformat(end):
            raise ValueError("statement overlaps its cutoff")
    replacements = set()
    for row in registered:
        stamp = option_time(row["tradedAt"], zone)
        proof = allocation if allocation else proofs.get(row["id"]) if isinstance(proofs, dict) else None
        if proof is not None:
            if (proof["side"] == row["side"] and amount(proof["quantity"]) == Decimal(str(row["qty"]))
                    and amount(proof["price"]) == Decimal(str(row["price"]))
                    and (option_time(proof["date"], zone) == stamp
                         or len(proof["date"]) == 10 and proof["date"] == stamp.date().isoformat())):
                replacements.add(row["id"])
            elif proofs is not None:
                raise ValueError("referenced legacy execution differs")
        elif proofs is None and allocation is None and start <= stamp.date().isoformat() <= end:
            replacements.add(row["id"])
    return replacements


def trade_identity(row):
    return (row["recordId"], row["market"], row["code"], row["side"],
            datetime.fromisoformat(row["tradedAt"]),
            Decimal(str(row.get("filledQty") or row["qty"])),
            Decimal(str(row.get("executedPrice") or row["price"])))


async def merge_statement_orders(conn, settings, owner, orders, *, include_evidence=False):
    archive = await latest_archive(conn, settings.instance_id, owner, REVIEWED_INCOME_ARCHIVE)
    if archive is None:
        return orders, None
    raw = archive_bytes(archive, instance=settings.instance_id, owner=owner, kind="reviewed-income-archive")
    owner_digest = hashlib.sha256(f"{settings.public_origin.rstrip('/')}|{owner}".encode()).hexdigest()
    positions = reviewed_income_archive(raw, owner_digest)["positions"]
    ids = {position.get("recordID") for position in positions if isinstance(position.get("recordID"), str)}
    records = await (await conn.execute(
        """SELECT r.id,r.name,r.code,r.market,r.account_market,r.broker_account_id,b.name AS broker
           FROM portfolio_records r LEFT JOIN broker_accounts b ON b.id=r.broker_account_id AND b.owner_id=r.owner_id AND b.deleted_at IS NULL
           WHERE r.owner_id=%s AND r.id=ANY(%s) AND r.deleted_at IS NULL""", (owner, list(ids)),
    )).fetchall()
    by_id = {record["id"]: record for record in records}
    allocation_brokers = {position.get("allocationBrokerID") for position in positions
                          if isinstance(position.get("allocationBrokerID"), str)}
    brokers = await (await conn.execute(
        "SELECT id,name FROM broker_accounts WHERE owner_id=%s AND id=ANY(%s) AND deleted_at IS NULL",
        (owner, list(allocation_brokers)),
    )).fetchall() if allocation_brokers else []
    broker_names = {broker["id"]: broker["name"] for broker in brokers}
    registered = defaultdict(list)
    current = Counter()
    for row in orders:
        if row["status"] != "filled" or row["side"] not in SIDES:
            continue
        if row.get("executionModel") == "source_registered_history":
            registered[row["recordId"]].append(row)
        elif row["recordId"] in ids and row.get("tradedAt") and row.get("qty") and row.get("price"):
            current[trade_identity(row)] += 1
    projected, cash_events, removed, unresolved = [], [], set(), 0
    for position in positions:
        try:
            record = by_id[position["recordID"]]
            aliases = position["replacedRecords"]
            if (not isinstance(aliases, list) or record["id"] not in aliases
                    or not all(isinstance(alias, str) for alias in aliases)
                    or len(set(aliases)) != len(aliases)
                    or (record["market"], record["code"]) != (position["market"], position["code"])):
                raise ValueError("unverified statement identity")
            prior = [row for alias in set(aliases) for row in registered[alias]
                     if row["market"] == record["market"] and row["code"] == record["code"]]
            items, income = statement_orders(position, record, str(archive["id"]))
            replacing = replacement_ids(position, prior, items)
            if position.get("allocationBrokerID"):
                broker_id = position["allocationBrokerID"]
                if (not position.get("allocationSale") or not items[0]["reviewedExecution"]["cashDate"]
                        or broker_id not in broker_names or (prior and (len(replacing) != 1 or not any(
                            row["id"] in replacing and row["brokerAccountId"] == broker_id for row in prior
                        )))):
                    raise ValueError("unverified allotment broker")
                for item in items:
                    item.update(broker=broker_names[broker_id], brokerAccountId=broker_id)
            removed.update(replacing)
            cash_events.extend(income)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            unresolved += 1
            continue
        for item in items:
            key = trade_identity(item)
            if not item["reviewedExecution"]["dateOnly"] and current[key] > 0:
                current[key] -= 1
            else:
                projected.append(item)
    combined = [row for row in orders if row["id"] not in removed] + projected
    combined.sort(key=lambda row: (datetime.fromisoformat(
        (row.get("reviewedExecution") or {}).get("sortAt") or row["tradedAt"]).timestamp(), row["id"]), reverse=True)
    report = {"sourceId": str(archive["id"]), "fills": len(projected), "unresolvedPositions": unresolved,
              "cashEvents": sorted(cash_events, key=lambda event: (event["bookedDate"], event["id"]), reverse=True)}
    if include_evidence:
        report["positions"] = positions
    return combined, report
