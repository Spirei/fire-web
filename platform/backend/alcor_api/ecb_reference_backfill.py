"""Import dated ECB evidence for settled valuations without changing live FX."""
import argparse
import asyncio
import hashlib
import json
from datetime import UTC, date, datetime
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
from xml.etree import ElementTree

from psycopg.types.json import Jsonb

from .config import Settings
from .db import Database, locked_read_snapshot

SOURCE = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
PROVIDER = uuid5(NAMESPACE_URL, SOURCE + "#settled-valuation")
CURRENCIES = {"CNY", "HKD"}
CUBE = "{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}Cube"
GESMES = "{http://www.gesmes.org/xml/2002-08-01}"


def parse_reference(raw, *, first, last, today):
    if not 0 <= (last - first).days <= 31 or last >= today:
        raise ValueError("仅支持不超过 32 天的已结束估值期间")
    if not 1 <= len(raw) <= 131072 or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("ECB 原件格式或大小不符合要求")
    root = ElementTree.fromstring(raw)
    if (root.tag != GESMES + "Envelope"
            or root.findtext(f"{GESMES}Sender/{GESMES}name") != "European Central Bank"):
        raise ValueError("ECB 原件来源标识不正确")
    results = {}
    for group in root.findall(f"{CUBE}/{CUBE}"):
        day = date.fromisoformat(group.attrib["time"])
        if not first <= day <= last:
            continue
        if day in results or day.weekday() >= 5:
            raise ValueError("ECB 参考汇率日期重复或无效")
        rates = {}
        for cell in group.findall(CUBE):
            code = cell.attrib["currency"]
            if code not in CURRENCIES | {"USD"}:
                continue
            amount = Decimal(cell.attrib["rate"])
            if code in rates or not amount.is_finite() or not 0 < amount <= 1000000:
                raise ValueError("ECB 参考汇率币种或金额无效")
            rates[code] = Fraction(amount)
        if set(rates) != CURRENCIES | {"USD"}:
            raise ValueError("ECB 日期缺少指定币种")
        results[day] = {code: rates[code] / rates["USD"] for code in sorted(CURRENCIES)}
    if not results:
        raise ValueError("ECB 原件未覆盖指定期间")
    return results


async def import_reference(db, raw, *, expected_sha, owner, first, last, apply=False, now=None):
    now = now or datetime.now(UTC)
    raw_sha = hashlib.sha256(raw).hexdigest()
    if raw_sha != expected_sha:
        raise ValueError("ECB 原件 SHA-256 不匹配")
    rates = parse_reference(raw, first=first, last=last, today=now.astimezone(UTC).date())
    async with db.connection() as conn, (conn.transaction() if apply else locked_read_snapshot(conn)):
        if apply:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (SOURCE,))
        else:
            await conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        owned = await (await conn.execute("""
            SELECT 1 FROM users u JOIN native_ledger_heads h ON h.owner_id=u.id
            WHERE u.id=%s AND u.active
        """, (owner,))).fetchone()
        if not owned:
            raise ValueError("本实例未找到已接管的真实账本")
        dates = await (await conn.execute("""
            SELECT DISTINCT d.valuation_day AS day FROM portfolio_daily_results d
            WHERE d.owner_id=%s AND d.account_kind='real' AND d.valuation_day BETWEEN %s AND %s
        """, (owner, first, last))).fetchall()
        days = {row["day"] for row in dates}
        if not days:
            raise ValueError("该账本在指定日期内没有已保存的日终记录")
        coverage = await (await conn.execute("""
            SELECT DISTINCT COALESCE(o.observation_date,(o.source_instant AT TIME ZONE 'UTC')::date) AS day,v.currency
            FROM fx_observations o JOIN fx_values v ON v.observation_id=o.id
            WHERE o.base_currency='USD' AND v.currency=ANY(%s)
              AND COALESCE(o.observation_date,(o.source_instant AT TIME ZONE 'UTC')::date) BETWEEN %s AND %s
        """, (sorted(CURRENCIES), first, last))).fetchall()
        existing = {(item["day"], item["currency"]) for item in coverage}
        missing = {day: {code: rate for code, rate in values.items() if (day, code) not in existing}
                   for day, values in rates.items()}
        missing = {day: values for day, values in missing.items() if values}
        if apply and missing:
            config = {"url": SOURCE, "declared_base": "EUR", "time_precision": "date",
                      "use": "settled_valuation_reference_only"}
            await conn.execute("""
                INSERT INTO fx_provider_revisions(id,config,credential_instance)
                VALUES(%s,%s,%s) ON CONFLICT(id) DO NOTHING
            """, (PROVIDER, Jsonb(config), db.settings.instance_id))
            for day, values in sorted(missing.items()):
                identifier = uuid5(PROVIDER, day.isoformat())
                normalized = json.dumps({c: [v.numerator, v.denominator] for c, v in values.items()}, sort_keys=True)
                await conn.execute("""
                    INSERT INTO fx_observations(id,provider,source_uri,base_currency,observation_date,
                        received_at,original_bytes,raw_sha256,normalized_sha256,provider_revision,source_precision)
                    VALUES(%s,'custom',%s,'USD',%s,%s,%s,%s,%s,%s,'date')
                """, (identifier, SOURCE, day, now, raw, raw_sha,
                      hashlib.sha256(normalized.encode()).hexdigest(), PROVIDER))
                with localcontext() as precision:
                    precision.prec = 50
                    rows = [(identifier, code, Decimal(rate.numerator) / Decimal(rate.denominator),
                             rate.numerator, rate.denominator) for code, rate in values.items()]
                async with conn.cursor() as cursor:
                    await cursor.executemany("""
                        INSERT INTO fx_values(observation_id,currency,rate,numerator,denominator) VALUES(%s,%s,%s,%s,%s)
                    """, rows)
            await conn.execute("""
                INSERT INTO portfolio_daily_checks(owner_id,account_kind,valuation_day,checked_at)
                SELECT %s,'real',day,%s::timestamptz-interval '8 days' FROM unnest(%s::date[]) AS days(day)
                ON CONFLICT(owner_id,account_kind,valuation_day) DO UPDATE
                SET checked_at=LEAST(portfolio_daily_checks.checked_at,EXCLUDED.checked_at)
            """, (owner, now, sorted(days)))
            await conn.execute("""
                INSERT INTO audit_events(action,target_id,request_id)
                VALUES('reference.fx.ecb_backfill',%s,%s)
            """, (owner, uuid5(PROVIDER, f"{owner}:{first}:{last}:{raw_sha}")))
    return {"state": "applied" if apply else "preview", "sha256": raw_sha,
            "source": SOURCE, "existingSnapshotDays": len(days), "addedObservationDays": len(missing),
            "addedCurrencyRates": sum(map(len, missing.values()))}


async def run(args):
    settings = Settings()
    if str(settings.instance_id) != args.instance:
        raise ValueError("配置的数据库实例与批准目标不一致")
    with args.file.open("rb") as source:
        raw = source.read(131073)
    db = Database(settings)
    await db.open()
    try:
        return await import_reference(db, raw, expected_sha=args.sha256, owner=args.owner,
                                      first=args.first, last=args.last, apply=args.apply)
    finally:
        await db.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--instance", required=True)
    parser.add_argument("--first", required=True, type=date.fromisoformat)
    parser.add_argument("--last", required=True, type=date.fromisoformat)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args)), ensure_ascii=False))


if __name__ == "__main__":
    main()
