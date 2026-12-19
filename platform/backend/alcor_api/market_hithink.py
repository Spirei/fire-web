"""Hithink (Fuyao / 同花顺金融数据) read-only protocol adapter and bounded transport.

All network calls target the fixed official HTTPS origin https://fuyao.aicubes.cn
with public DNS verification (rejecting private/loopback/link-local addresses),
no redirects, no automatic retries, bounded response bodies, and explicit X-api-key header.
Never logs or echoes the API key in errors or receipts.
"""

import asyncio
import json
import math
import re
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpcore

from .dividend_source_transport import ResponseFailure
from .fx_provider_parser import unique
from .fx_provider_transport import resolve
from .market_contract import CURRENCIES, ZONES, number
from .market_public_dns import public_addresses

SOURCE = "hithink"
VERSION = "hithink-fuyao-v1"
HOST = "fuyao.aicubes.cn"
BASE_URL = "https://fuyao.aicubes.cn"
SHANGHAI = ZoneInfo("Asia/Shanghai")
MAX_RESPONSE_BYTES = 512 * 1024
MAX_HISTORY_SPAN_DAYS = 3650

ALLOWED_PATHS = frozenset({
    "/api/meta/tickers/search",
    "/api/meta/tickers/list",
    "/api/a-share/prices/snapshot",
    "/api/a-share/prices/historical",
    "/api/a-share/prices/historical-batch",
    "/api/a-share/financials/income-statements",
    "/api/a-share/financials/balance-sheets",
    "/api/a-share/financials/cash-flow-statements",
    "/api/a-share/financials/indicators",
    "/api/a-share/valuations/snapshot",
    "/api/a-share/corporate-actions/adjustment-factors",
    "/api/a-share/calendar/trading-days",
})

ADJUST_TO_FUYAO = {"none": "none", "qfq": "forward", "hfq": "backward"}
FRAME_TO_INTERVAL = {"day": "1d", "week": "1w", "month": "1mo"}


class HithinkError(Exception):
    """Sanitized upstream error carrying business code and optional request_id."""

    def __init__(
        self,
        code: int,
        message: str,
        *,
        http_status: int = 502,
        upstream_request_id: str | None = None,
        retry_after: int | None = None,
        rate_limit_kind: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.upstream_request_id = upstream_request_id
        self.retry_after = retry_after
        self.rate_limit_kind = rate_limit_kind


def thscode(market: str, raw_code: str) -> str:
    """Normalize a CN A-share code into canonical 6-digit thscode (e.g. 600519.SH)."""
    if not isinstance(market, str) or market.strip().upper() != "CN":
        raise ValueError("hithink_cn_market_only")
    if not isinstance(raw_code, str):
        raise ValueError("hithink_code_invalid")  # noqa: TRY004 -- Unified ValueError contract for callers.
    text = raw_code.strip().upper()
    matched = re.fullmatch(r"(\d{6})(?:\.(SH|SZ|BJ))?", text)
    if not matched:
        raise ValueError("hithink_code_invalid")
    digits, suffix = matched.group(1), matched.group(2)
    if suffix:
        return f"{digits}.{suffix}"
    if digits.startswith(("4", "8", "920")):
        return f"{digits}.BJ"
    if digits.startswith(("6", "9")):
        return f"{digits}.SH"
    if digits.startswith(("0", "1", "2", "3")):
        return f"{digits}.SZ"
    raise ValueError("hithink_code_invalid")


def installed(query) -> bool:
    """Declare which canonical Alcor market queries this adapter supports."""
    if query.instrument != "equity" or query.market != "CN":
        return False
    try:
        thscode(query.market, query.code)
    except ValueError:
        return False
    if query.kind == "latest":
        return (query.frame, query.adjust, query.session) == ("latest", "none", "REGULAR")
    if query.kind == "bars":
        return (
            query.frame in FRAME_TO_INTERVAL
            and query.adjust in ADJUST_TO_FUYAO
            and query.session == "REGULAR"
        )
    return False


def page_window(query, cursor: str | None):
    begin = date.fromisoformat(query.start)
    through = date.fromisoformat(query.through)
    start = date.fromisoformat(cursor) if cursor is not None else begin
    if not begin <= start <= through:
        raise ValueError("hithink_history_cursor_outside_window")
    end = min(through, start + timedelta(days=MAX_HISTORY_SPAN_DAYS))
    next_cursor = (end + timedelta(days=1)).isoformat() if end < through else None
    return start, end, next_cursor


def _date_to_ms(day: date, *, end_of_day: bool = False) -> int:
    dt = datetime.combine(day, time(23, 59, 59, 999000) if end_of_day else time.min, SHANGHAI)
    return int(dt.timestamp() * 1000)


def _ms_to_utc_iso(ms) -> str:
    if type(ms) is not int or ms <= 0:
        raise ValueError("hithink_timestamp_invalid")
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat()


def _ms_to_shanghai_date(ms) -> date:
    if type(ms) is not int or ms <= 0:
        raise ValueError("hithink_timestamp_invalid")
    return datetime.fromtimestamp(ms / 1000, UTC).astimezone(SHANGHAI).date()


async def fetch_raw(
    path: str,
    params: dict[str, object],
    api_key: str,
    *,
    timeout: float = 15.0,
    transport_override=None,
) -> bytes:
    """Fetch bounded UTF-8 bytes from the fixed Fuyao HTTPS origin with X-api-key."""
    if path not in ALLOWED_PATHS:
        raise HithinkError(1002, "不支持的同花顺接口路径", http_status=400)
    if not isinstance(api_key, str) or not api_key.strip() or any(c in api_key for c in "\r\n"):
        raise HithinkError(2001, "同花顺 API Key 尚未配置或格式无效", http_status=503)
    clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
    query_string = urlencode(clean_params)
    url = f"{BASE_URL}{path}?{query_string}" if query_string else f"{BASE_URL}{path}"
    headers = {
        "X-api-key": api_key.strip(),
        "Accept": "application/json",
        "User-Agent": "Alcor-Platform/1.0",
    }
    if transport_override is not None:
        return await transport_override(path, clean_params, headers)

    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != HOST or (parsed.port or 443) != 443:
        raise HithinkError(1002, "同花顺目标地址不合法", http_status=400)

    try:
        async with asyncio.timeout(timeout):
            resolved = await resolve(HOST, 443)
            pins = public_addresses(resolved)
            from .market_quote_proxy import quote_backend

            backend = await quote_backend(url, pins, resolver=resolve)
            async with (
                httpcore.AsyncConnectionPool(network_backend=backend, retries=0, max_connections=1) as pool,
                pool.stream(
                    "GET",
                    url,
                    headers=headers,
                    extensions={"timeout": {"connect": 5, "read": 10, "write": 5, "pool": 5}},
                ) as response,
            ):
                raw = bytearray()
                async for chunk in response.aiter_stream():
                    raw.extend(chunk)
                    if len(raw) > MAX_RESPONSE_BYTES:
                        raise ResponseFailure(bytes(raw[:MAX_RESPONSE_BYTES]), response.status, False)
                if response.status == 429:
                    _raise_envelope_or_http_error(bytes(raw), 429)
                if response.status in (401, 403):
                    _raise_envelope_or_http_error(bytes(raw), response.status)
                if response.status != 200:
                    raise ResponseFailure(bytes(raw), response.status)
                return bytes(raw)
    except HithinkError:
        raise
    except ResponseFailure as exc:
        _raise_envelope_or_http_error(exc.raw, exc.status)
    except (TimeoutError, httpcore.TimeoutException) as exc:
        raise HithinkError(5002, "同花顺数据接口响应超时", http_status=504) from exc
    except httpcore.NetworkError as exc:
        raise HithinkError(5003, "同花顺数据接口网络连接失败", http_status=503) from exc
    except ValueError as exc:
        if str(exc) == "address_not_approved":
            raise HithinkError(5003, "同花顺目标公网地址校验未通过", http_status=503) from exc
        raise HithinkError(5003, "同花顺数据接口访问受限", http_status=503) from exc


def _raise_envelope_or_http_error(raw: bytes, status: int):
    upstream_rid = None
    upstream_code = None
    upstream_msg = ""
    try:
        body = json.loads(raw)
        if isinstance(body, dict):
            upstream_rid = body.get("request_id") if isinstance(body.get("request_id"), str) else None
            if type(body.get("code")) is int:
                upstream_code = body["code"]
            if isinstance(body.get("message"), str):
                upstream_msg = body["message"]
    except (ValueError, UnicodeDecodeError):
        pass
    if status == 429 or upstream_code == 4001:
        is_daily = "daily" in upstream_msg.lower()
        raise HithinkError(
            4001,
            "同花顺今日调用额度已达上限，请明日再试" if is_daily else "同花顺请求过于频繁，请稍后再试",
            http_status=429,
            upstream_request_id=upstream_rid,
            retry_after=3600 if is_daily else 10,
            rate_limit_kind="daily_limited" if is_daily else "rate_limited",
        )
    if status in (401, 403) or upstream_code in (2001, 2003, 2004):
        if upstream_code == 2004:
            raise HithinkError(
                2004,
                "当前同花顺 API Key 未获该接口能力授权",
                http_status=403,
                upstream_request_id=upstream_rid,
            )
        raise HithinkError(
            2003,
            "同花顺 API Key 无效或已失效，请检查配置",
            http_status=403,
            upstream_request_id=upstream_rid,
        )
    raise HithinkError(
        5003,
        f"同花顺接口返回异常状态（HTTP {status}）",
        http_status=502,
        upstream_request_id=upstream_rid,
    )


def decode_envelope(raw: bytes) -> tuple[dict, str | None]:
    """Decode and validate Fuyao's standard {code, message, request_id, data} envelope."""
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_RESPONSE_BYTES:
        raise HithinkError(5001, "同花顺响应大小无效", http_status=502)
    try:
        payload = json.loads(
            raw,
            parse_float=Decimal,
            object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non_finite")),
        )
    except (ValueError, UnicodeDecodeError) as exc:
        raise HithinkError(5001, "同花顺返回非有效 JSON", http_status=502) from exc
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise HithinkError(5001, "同花顺响应信封格式无效", http_status=502)
    rid = payload.get("request_id") if isinstance(payload.get("request_id"), str) else None
    code = payload["code"]
    msg = payload.get("message") if isinstance(payload.get("message"), str) else ""
    if code == 0:
        data = payload.get("data")
        if data is None:
            raise HithinkError(3002, "同花顺数据尚未准备", http_status=503, upstream_request_id=rid)
        return data, rid
    if code == 4001:
        _raise_envelope_or_http_error(raw, 429)
    if code in (2001, 2003, 2004):
        _raise_envelope_or_http_error(raw, 403)
    if code in (1001, 1002, 1003, 1004):
        raise HithinkError(code, f"同花顺请求参数错误（code={code}）", http_status=400, upstream_request_id=rid)
    if code == 3001:
        raise HithinkError(3001, "未找到对应的 A 股标的", http_status=404, upstream_request_id=rid)
    if code == 3002:
        raise HithinkError(3002, "同花顺数据暂未就绪，请稍后再查", http_status=503, upstream_request_id=rid)
    if code == 3004:
        raise HithinkError(3004, "该标的类型不支持当前同花顺接口", http_status=400, upstream_request_id=rid)
    raise HithinkError(
        5002 if code == 5002 else 5003,
        f"同花顺上游暂不可用（{msg or f'code={code}'}）",
        http_status=502,
        upstream_request_id=rid,
    )


async def fetch_json(
    path: str,
    params: dict[str, object],
    api_key: str,
    *,
    timeout: float = 15.0,
    transport_override=None,
) -> tuple[dict, str | None]:
    raw = await fetch_raw(path, params, api_key, timeout=timeout, transport_override=transport_override)
    return decode_envelope(raw)


async def fetch(target, query, cursor, api_key: str, *, transport_override=None):
    """Market transport entrypoint for licensed hithink latest & bars queries."""
    if (
        not installed(query)
        or target.source != SOURCE
        or target.host != HOST
        or target.scheme != "https"
        or target.port != 443
        or target.fixture
    ):
        raise ValueError("hithink_fixed_target_required")
    symbol = thscode(query.market, query.code)
    try:
        if query.kind == "latest":
            if cursor is not None:
                raise ValueError("hithink_latest_no_cursor")
            raw = await fetch_raw(
                "/api/a-share/prices/snapshot",
                {"thscodes": symbol},
                api_key,
                transport_override=transport_override,
            )
            return raw, "http_response_body"
        start, end, _ = page_window(query, cursor)
        interval = FRAME_TO_INTERVAL[query.frame]
        adjust = ADJUST_TO_FUYAO[query.adjust]
        if query.frame == "day":
            raw = await fetch_raw(
                "/api/a-share/prices/historical",
                {
                    "thscode": symbol,
                    "interval": interval,
                    "start": _date_to_ms(start, end_of_day=False),
                    "end": _date_to_ms(end, end_of_day=True),
                    "adjust": adjust,
                },
                api_key,
                transport_override=transport_override,
            )
        else:
            raw = await fetch_raw(
                "/api/a-share/prices/historical-batch",
                {
                    "thscodes": symbol,
                    "interval": interval,
                    "start": _date_to_ms(start, end_of_day=False),
                    "end": _date_to_ms(end, end_of_day=True),
                    "adjust": adjust,
                },
                api_key,
                transport_override=transport_override,
            )
        return raw, "http_response_body"
    except HithinkError as exc:
        if exc.http_status in (401, 403, 429, 502, 503, 504):
            raise ResponseFailure(
                json.dumps({"code": exc.code, "message": exc.message}, ensure_ascii=False).encode(),
                exc.http_status,
            ) from exc
        raise ValueError("hithink_fetch_failed") from exc


def parse(raw: bytes, query, *, cursor_in: str | None = None):
    """Parse Fuyao snapshot or historical bar bytes into canonical Alcor facts."""
    if not installed(query):
        raise ValueError("hithink_query_not_installed")
    try:
        data, _ = decode_envelope(raw)
    except HithinkError as exc:
        raise ValueError(f"hithink_envelope_error:{exc.code}") from exc
    expected_symbol = thscode(query.market, query.code)
    if query.kind == "latest":
        if cursor_in is not None:
            raise ValueError("hithink_latest_no_cursor")
        items = data.get("item") if isinstance(data, dict) else None
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise ValueError("hithink_single_snapshot_required")
        row = items[0]
        if str(row.get("thscode") or "").upper() != expected_symbol:
            raise ValueError("hithink_security_mismatch")
        at = _ms_to_utc_iso(data.get("timestamp"))
        price = number(row.get("last_price"), positive=True)
        fact = {
            "at": at,
            "currency": CURRENCIES["CN"],
            "marketTimezone": ZONES["CN"],
            "source": SOURCE,
            "sourceVersion": VERSION,
            "sourceSymbol": expected_symbol,
            "price": str(price),
            "name": row.get("name") if isinstance(row.get("name"), str) and row.get("name") else query.code,
            "instrument": "equity",
            "session": "REGULAR",
            "requestedSession": "REGULAR",
            "cached": None,
            "providerCacheState": "unknown",
            "priceNumberAuthority": "provider_fuyao_decimal",
            "sourceTimestampAuthority": "provider_snapshot_timestamp_ms",
            "priceBasis": "provider_regular_market_quote",
        }
        for src_key, dst_key, signed, positive in (
            ("price_change", "change", True, False),
            ("price_change_ratio_pct", "changePct", True, False),
            ("open_price", "open", False, True),
            ("high_price", "high", False, True),
            ("low_price", "low", False, True),
            ("prev_price", "prevClose", False, True),
            ("volume", "volume", False, False),
            ("turnover", "amount", False, False),
        ):
            if row.get(src_key) is not None:
                try:
                    fact[dst_key] = str(number(row[src_key], signed=signed, positive=positive))
                except (TypeError, ValueError):
                    pass
        return [fact], [], None

    # Historical bars (day / week / month)
    start, end, next_cursor = page_window(query, cursor_in)
    if query.frame == "day":
        bars = data.get("item") if isinstance(data, dict) else None
    else:
        groups = data.get("item") if isinstance(data, dict) else None
        if not isinstance(groups, list):
            raise ValueError("hithink_batch_bars_invalid")
        matched = [g for g in groups if isinstance(g, dict) and str(g.get("thscode") or "").upper() == expected_symbol]
        bars = matched[0].get("item") if len(matched) == 1 else []
    if not isinstance(bars, list):
        raise ValueError("hithink_bars_invalid")  # noqa: TRY004 -- External protocol failure.

    facts, issues = [], []
    for index, row in enumerate(bars):
        if not isinstance(row, dict):
            issues.append({"position": index, "reason": "bar_not_object"})
            continue
        try:
            local_day = _ms_to_shanghai_date(row.get("date_ms"))
            if not start <= local_day <= end:
                issues.append({"position": index, "reason": "bar_outside_window"})
                continue
            o = number(row.get("open_price"), positive=True)
            h = number(row.get("high_price"), positive=True)
            l = number(row.get("low_price"), positive=True)
            c = number(row.get("close_price"), positive=True)
            if h < max(o, h, l, c) or l > min(o, h, l, c):
                raise ValueError("invalid_ohlc")
            fact = {
                "at": _ms_to_utc_iso(row["date_ms"]),
                "currency": CURRENCIES["CN"],
                "marketTimezone": ZONES["CN"],
                "source": SOURCE,
                "sourceVersion": VERSION,
                "sourceSymbol": expected_symbol,
                "session": "REGULAR",
                "adjust": query.adjust,
                "o": str(o),
                "h": str(h),
                "l": str(l),
                "c": str(c),
            }
            if row.get("volume") is not None:
                try:
                    fact["v"] = str(number(row["volume"]))
                except (TypeError, ValueError):
                    pass
            if row.get("turnover") is not None:
                try:
                    fact["amount"] = str(number(row["turnover"]))
                except (TypeError, ValueError):
                    pass
            facts.append(fact)
        except (KeyError, TypeError, ValueError):
            issues.append({"position": index, "reason": "bar_invalid"})
    facts.sort(key=lambda item: item["at"])
    return facts, issues, next_cursor


def _to_finite_float(raw) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        dec = Decimal(str(raw))
        if not dec.is_finite():
            return None
        val = float(dec)
        return val if math.isfinite(val) else None
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return None


def _statement_point(row: dict, value) -> dict | None:
    numeric = _to_finite_float(value)
    if numeric is None:
        return None
    period_ms = row.get("period_end_ms")
    if type(period_ms) is not int or period_ms <= 0:
        return None
    point = {
        "period": _ms_to_shanghai_date(period_ms).isoformat(),
        "value": numeric,
    }
    if type(row.get("fiscal_year")) is int:
        point["fiscalYear"] = row["fiscal_year"]
    if isinstance(row.get("fiscal_period"), str) and row["fiscal_period"]:
        point["fiscalPeriod"] = row["fiscal_period"]
    return point


def _report_param(row: dict) -> str | None:
    fy = row.get("fiscal_year")
    fp = row.get("fiscal_period")
    if type(fy) is not int or not isinstance(fp, str):
        return None
    mapping = {"Q1": "1", "Q2": "2", "Q3": "3", "Q4": "4", "FY": "4"}
    quarter = mapping.get(fp.upper())
    return f"{fy}-{quarter}" if quarter else None


def map_financials_to_panel(
    raw_code: str,
    symbol: str,
    income_rows: list[dict],
    balance_rows: list[dict],
    cashflow_rows: list[dict],
    *,
    valuation: dict | None = None,
    indicators: dict | None = None,
    period: str = "quarterly",
    upstream_request_ids: dict[str, str | None] | None = None,
) -> dict:
    """Project Fuyao A-share statements into Alcor FinancialPanel's metric structure.

    Strictly preserves undisclosed/null values; never substitutes zero for missing fields.
    """
    metric_keys = (
        "revenue",
        "grossProfit",
        "operatingIncome",
        "netIncome",
        "eps",
        "assets",
        "liabilities",
        "cash",
        "operatingCashFlow",
        "capex",
        "dividendsPerShare",
        "productRevenue",
        "serviceRevenue",
        "costOfRevenue",
        "rdExpense",
        "sgaExpense",
        "incomeTax",
    )
    metrics: dict[str, list[dict]] = {key: [] for key in metric_keys}

    def add(key: str, row: dict, raw_value):
        point = _statement_point(row, raw_value)
        if point is not None:
            metrics[key].append(point)

    for row in sorted(income_rows, key=lambda r: r.get("period_end_ms") or 0):
        add("revenue", row, row.get("operating_income"))
        add("costOfRevenue", row, row.get("operating_costs"))
        inc = _to_finite_float(row.get("operating_income"))
        cost = _to_finite_float(row.get("operating_costs"))
        if inc is not None and cost is not None:
            add("grossProfit", row, Decimal(str(row["operating_income"])) - Decimal(str(row["operating_costs"])))
        add("operatingIncome", row, row.get("operating_profit"))
        net_raw = row.get("parent_holder_net_profit")
        if net_raw is None:
            net_raw = row.get("net_profit")
        add("netIncome", row, net_raw)
        add("eps", row, row.get("basic_eps"))
        add("rdExpense", row, row.get("research_and_development_expenses"))
        add("incomeTax", row, row.get("income_tax_expense"))
        sales = row.get("sales_fee")
        manage = row.get("manage_fee")
        if sales is not None or manage is not None:
            total_sga = Decimal(0)
            valid_sga = True
            for part in (sales, manage):
                if part is not None:
                    try:
                        total_sga += Decimal(str(part))
                    except (InvalidOperation, ValueError):
                        valid_sga = False
            if valid_sga:
                add("sgaExpense", row, total_sga)

    for row in sorted(balance_rows, key=lambda r: r.get("period_end_ms") or 0):
        add("assets", row, row.get("assets_total"))
        add("liabilities", row, row.get("total_debt"))
        add("cash", row, row.get("cash"))

    for row in sorted(cashflow_rows, key=lambda r: r.get("period_end_ms") or 0):
        add("operatingCashFlow", row, row.get("act_cash_flow_net"))
        add("capex", row, row.get("pay_fixed_assets_etc_cash"))

    company = None
    valuation_out = None
    if isinstance(valuation, dict):
        if isinstance(valuation.get("name"), str) and valuation["name"].strip():
            company = valuation["name"].strip()
        valuation_out = {
            "peTtm": _to_finite_float(valuation.get("pe_ttm")),
            "peMrq": _to_finite_float(valuation.get("pe_mrq")),
            "pbMrq": _to_finite_float(valuation.get("pb_mrq")),
            "psTtm": _to_finite_float(valuation.get("ps_ttm")),
            "pcfTtm": _to_finite_float(valuation.get("pcf_ttm")),
        }

    indicators_out = None
    if isinstance(indicators, dict) and isinstance(indicators.get("abilities"), list):
        indicators_out = {
            "report": indicators.get("report"),
            "abilities": [
                {
                    "ability": block.get("ability"),
                    "indicators": [
                        {
                            "id": item.get("index_id"),
                            "value": item.get("value"),
                        }
                        for item in (block.get("indicators") or [])
                        if isinstance(item, dict) and isinstance(item.get("index_id"), str)
                    ],
                }
                for block in indicators["abilities"]
                if isinstance(block, dict) and isinstance(block.get("ability"), str)
            ],
        }

    has_any = any(bool(series) for series in metrics.values())
    return {
        "supported": has_any,
        "market": "CN",
        "code": raw_code.strip().upper(),
        "thscode": symbol,
        "company": company or symbol,
        "currency": "CNY",
        "period": period,
        "source": "同花顺金融数据",
        "sourceId": SOURCE,
        "metrics": metrics if has_any else None,
        "valuation": valuation_out,
        "indicators": indicators_out,
        "upstreamRequestIds": {k: v for k, v in (upstream_request_ids or {}).items() if v},
        **({} if has_any else {"error": "同花顺暂未返回该标的财务报表记录"}),
    }


async def fetch_a_share_financials(
    raw_code: str,
    api_key: str,
    *,
    period: str = "quarterly",
    limit: int = 8,
    transport_override=None,
) -> dict:
    """Fetch income, balance, cashflow, valuation and latest indicators concurrently."""
    symbol = thscode("CN", raw_code)
    if period not in ("quarterly", "annual"):
        raise HithinkError(1002, "period 仅支持 quarterly 或 annual", http_status=400)
    if type(limit) is not int or not 1 <= limit <= 20:
        raise HithinkError(1003, "limit 须在 1 到 20 之间", http_status=400)

    async def safe_fetch(path, params):
        try:
            return await fetch_json(path, params, api_key, transport_override=transport_override)
        except HithinkError as exc:
            if exc.code in (3001, 3002):
                return {"item": []}, exc.upstream_request_id
            raise

    params = {"thscode": symbol, "period": period, "limit": limit}
    income_res, balance_res, cash_res, val_res = await asyncio.gather(
        safe_fetch("/api/a-share/financials/income-statements", params),
        safe_fetch("/api/a-share/financials/balance-sheets", params),
        safe_fetch("/api/a-share/financials/cash-flow-statements", params),
        safe_fetch("/api/a-share/valuations/snapshot", {"thscodes": symbol}),
    )
    income_data, income_rid = income_res
    balance_data, balance_rid = balance_res
    cash_data, cash_rid = cash_res
    val_data, val_rid = val_res

    income_rows = income_data.get("item") if isinstance(income_data.get("item"), list) else []
    balance_rows = balance_data.get("item") if isinstance(balance_data.get("item"), list) else []
    cash_rows = cash_data.get("item") if isinstance(cash_data.get("item"), list) else []
    used_period = period

    # Fallback to annual statements if quarterly returned no records.
    if period == "quarterly" and not (income_rows or balance_rows or cash_rows):
        annual_params = {"thscode": symbol, "period": "annual", "limit": limit}
        income_res, balance_res, cash_res = await asyncio.gather(
            safe_fetch("/api/a-share/financials/income-statements", annual_params),
            safe_fetch("/api/a-share/financials/balance-sheets", annual_params),
            safe_fetch("/api/a-share/financials/cash-flow-statements", annual_params),
        )
        income_data, income_rid = income_res
        balance_data, balance_rid = balance_res
        cash_data, cash_rid = cash_res
        income_rows = income_data.get("item") if isinstance(income_data.get("item"), list) else []
        balance_rows = balance_data.get("item") if isinstance(balance_data.get("item"), list) else []
        cash_rows = cash_data.get("item") if isinstance(cash_data.get("item"), list) else []
        used_period = "annual"

    val_items = val_data.get("item") if isinstance(val_data.get("item"), list) else []
    valuation = val_items[0] if val_items and isinstance(val_items[0], dict) else None

    indicators = None
    ind_rid = None
    latest_row = max(
        [*income_rows, *balance_rows, *cash_rows],
        key=lambda r: r.get("period_end_ms") or 0,
        default=None,
    )
    report_key = _report_param(latest_row) if isinstance(latest_row, dict) else None
    if report_key:
        try:
            ind_data, ind_rid = await fetch_json(
                "/api/a-share/financials/indicators",
                {"thscode": symbol, "report": report_key},
                api_key,
                transport_override=transport_override,
            )
            indicators = ind_data
        except HithinkError:
            indicators = None

    return map_financials_to_panel(
        raw_code,
        symbol,
        income_rows,
        balance_rows,
        cash_rows,
        valuation=valuation,
        indicators=indicators,
        period=used_period,
        upstream_request_ids={
            "income": income_rid,
            "balance": balance_rid,
            "cashflow": cash_rid,
            "valuation": val_rid,
            "indicators": ind_rid,
        },
    )
