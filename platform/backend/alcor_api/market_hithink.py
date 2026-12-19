"""Hithink (Fuyao / 同花顺金融数据) read-only protocol adapter, circuit breaker, and bounded transport.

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
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_HISTORY_SPAN_DAYS = 3650

# Complete allowlist of public stock, index, news, hk-ipo, and meta endpoints from Fuyao OpenAPI 3.1.
ALLOWED_PATHS = frozenset({
    # Meta
    "/api/meta/tickers/search",
    "/api/meta/tickers/list",
    # A-share core prices, calendar, corporate actions, IPO, valuations
    "/api/a-share/prices/snapshot",
    "/api/a-share/prices/historical",
    "/api/a-share/prices/historical-batch",
    "/api/a-share/calendar/trading-days",
    "/api/a-share/corporate-actions/adjustment-factors",
    "/api/a-share/ipo/calendar-list",
    "/api/a-share/valuations/snapshot",
    # A-share financials (single + batch + indicators)
    "/api/a-share/financials/income-statements",
    "/api/a-share/financials/income-statements-batch",
    "/api/a-share/financials/balance-sheets",
    "/api/a-share/financials/balance-sheets-batch",
    "/api/a-share/financials/cash-flow-statements",
    "/api/a-share/financials/cash-flow-statements-batch",
    "/api/a-share/financials/indicators",
    # A-share auction & special data
    "/api/a-share/auction/snapshot",
    "/api/a-share/auction/short-term-benchmark",
    "/api/a-share/special-data/abnormal-monitor-list",
    "/api/a-share/special-data/anomaly-analysis-list",
    "/api/a-share/special-data/anomaly-analysis-stock",
    "/api/a-share/special-data/auction-opportunity-dates",
    "/api/a-share/special-data/auction-stock-opportunities",
    "/api/a-share/special-data/dragon-tiger-department-classic-record",
    "/api/a-share/special-data/dragon-tiger-department-history",
    "/api/a-share/special-data/dragon-tiger-list",
    "/api/a-share/special-data/dragon-tiger-stock-institution",
    "/api/a-share/special-data/hot-stock-list",
    "/api/a-share/special-data/hot-stock-list-history",
    "/api/a-share/special-data/hot-stock-rank-trend",
    "/api/a-share/special-data/limit-break-pool",
    "/api/a-share/special-data/limit-down-pool",
    "/api/a-share/special-data/limit-up-ladder",
    "/api/a-share/special-data/limit-up-pool",
    "/api/a-share/special-data/limit-up-statistics",
    "/api/a-share/special-data/skyrocket-list",
    # A-share indices & sectors
    "/api/a-share-index/catalog/ths-index-list",
    "/api/a-share-index/constituents/ths-index-list-by-stock",
    "/api/a-share-index/constituents/ths-stock-list",
    "/api/a-share-index/prices/snapshot",
    "/api/a-share-index/prices/historical",
    "/api/a-share-index/prices/historical-batch",
    # HK IPO
    "/api/hk-share/ipo/application-list",
    "/api/hk-share/ipo/calendar-list",
    "/api/hk-share/ipo/issue-detail",
    # Public news, flashes, notices, topics, anomalies
    "/api/news/anomaly/analysis",
    "/api/news/article/detail",
    "/api/news/flash/list",
    "/api/news/flash/refresh",
    "/api/news/notice/detail",
    "/api/news/notice/list",
    "/api/news/stock/timeline-list",
    "/api/news/topic/hot-list",
})

ADJUST_TO_FUYAO = {
    "none": "none",
    "qfq": "forward",
    "hfq": "backward",
    "forward": "forward",
    "backward": "backward",
}
ADJUST_CANONICAL = {
    "none": "none",
    "qfq": "qfq",
    "forward": "qfq",
    "hfq": "hfq",
    "backward": "hfq",
}
FRAME_TO_INTERVAL = {"day": "1d", "week": "1w", "month": "1mo"}


class HithinkError(Exception):
    """Sanitized upstream error carrying business code, reason, and optional request_id."""

    def __init__(
        self,
        code: int,
        message: str,
        *,
        http_status: int = 502,
        upstream_request_id: str | None = None,
        retry_after: int | None = None,
        rate_limit_kind: str | None = None,
        reason: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.upstream_request_id = upstream_request_id
        self.retry_after = retry_after
        self.rate_limit_kind = rate_limit_kind
        self.reason = reason or rate_limit_kind


class CircuitBreaker:
    """Protects upstream quota and triggers automatic fallback when API key fails or hits limits.

    States:
    - healthy: normal upstream calls allowed.
    - key_invalid: triggered by 2001/2003; cools down 30 minutes (or reset on config save / test pass).
    - daily_limited: triggered by 4001 daily_limited; cools down until next Asia/Shanghai midnight.
    - rate_limited: triggered by 4001 rate_limited; 30s backoff.
    - upstream_unavailable: triggered by 3 consecutive 5002/5003 errors; 60s cooldown.
    """

    def __init__(self, *, clock=None):
        self._clock = clock or (lambda: datetime.now(UTC))
        self.state: str = "healthy"
        self.reason: str | None = None
        self.message: str | None = None
        self.cooldown_until: datetime | None = None
        self.consecutive_failures: int = 0
        self.last_error_at: datetime | None = None
        self.last_success_at: datetime | None = None

    def _now(self) -> datetime:
        return self._clock()

    def reset(self):
        self.state = "healthy"
        self.reason = None
        self.message = None
        self.cooldown_until = None
        self.consecutive_failures = 0

    def record_success(self):
        self.reset()
        self.last_success_at = self._now()

    def record_error(self, exc: HithinkError):
        now = self._now()
        self.last_error_at = now
        if exc.code in (2001, 2003):
            self.state = "key_invalid"
            self.reason = "key_invalid"
            self.message = "同花顺 API Key 已失效或被撤销，A 股行情已自动回退备用源，请前往设置页更新 Key"
            self.cooldown_until = now + timedelta(minutes=30)
            self.consecutive_failures += 1
            return
        if exc.code == 4001:
            if exc.rate_limit_kind == "daily_limited":
                sh_now = now.astimezone(SHANGHAI)
                next_midnight = datetime.combine(sh_now.date() + timedelta(days=1), time.min, SHANGHAI).astimezone(UTC)
                self.state = "daily_limited"
                self.reason = "daily_limited"
                self.message = "同花顺今日调用额度已用尽，已停止自动重试并回退备用源，次日 00:00 自动恢复"
                self.cooldown_until = next_midnight
            else:
                self.state = "rate_limited"
                self.reason = "rate_limited"
                self.message = "同花顺触发秒级限流，短暂退避 30 秒，期间优先使用缓存与备用源"
                self.cooldown_until = now + timedelta(seconds=30)
            self.consecutive_failures += 1
            return
        if exc.code in (5002, 5003):
            self.consecutive_failures += 1
            if self.consecutive_failures >= 3:
                self.state = "upstream_unavailable"
                self.reason = "upstream_unavailable"
                self.message = "同花顺上游连续异常，熔断冷却 60 秒并自动切换备用行情源"
                self.cooldown_until = now + timedelta(seconds=60)

    def is_open(self) -> bool:
        if self.state == "healthy":
            return False
        if self.cooldown_until is not None and self._now() >= self.cooldown_until:
            self.reset()
            return False
        return True

    def check_or_raise(self):
        if not self.is_open():
            return
        now = self._now()
        remaining = max(1, int((self.cooldown_until - now).total_seconds())) if self.cooldown_until else 60
        if self.state == "key_invalid":
            raise HithinkError(
                2003,
                self.message or "同花顺 API Key 已失效，请前往设置页更新",
                http_status=403,
                reason="key_invalid",
            )
        if self.state in ("daily_limited", "rate_limited"):
            raise HithinkError(
                4001,
                self.message or "同花顺处于限流冷却期，请稍后再试",
                http_status=429,
                retry_after=remaining,
                rate_limit_kind=self.state,
                reason=self.state,
            )
        raise HithinkError(
            5003,
            self.message or "同花顺上游熔断冷却中，请稍后再试",
            http_status=503,
            retry_after=remaining,
            reason="upstream_unavailable",
        )

    def snapshot(self) -> dict:
        degraded = self.is_open()
        return {
            "state": self.state if degraded else "healthy",
            "degraded": degraded,
            "reason": self.reason if degraded else None,
            "message": self.message if degraded else "运行正常",
            "cooldownUntil": self.cooldown_until.isoformat() if degraded and self.cooldown_until else None,
            "consecutiveFailures": self.consecutive_failures if degraded else 0,
            "lastErrorAt": self.last_error_at.isoformat() if self.last_error_at else None,
            "lastSuccessAt": self.last_success_at.isoformat() if self.last_success_at else None,
            "fallbackPolicy": {
                "quotesAndHistory": "自动回退至富途、腾讯、东方财富、Yahoo 等已授权备用行情源",
                "financials": "优先展示最近 7 天内已核实的本地缓存财报并标注降级状态，绝不造数或补零",
            },
        }


def normalize_adjust(raw: str | None) -> tuple[str, str]:
    """Return (canonical_alcor_adjust, fuyao_adjust) for qfq/hfq/none."""
    key = (raw or "qfq").strip().lower()
    if key not in ADJUST_TO_FUYAO:
        raise ValueError("hithink_adjust_invalid")
    return ADJUST_CANONICAL[key], ADJUST_TO_FUYAO[key]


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
            and query.adjust in ("none", "qfq", "hfq")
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
        raise HithinkError(1002, "不支持的同花顺接口路径", http_status=400, reason="unsupported_path")
    if not isinstance(api_key, str) or not api_key.strip() or any(c in api_key for c in "\r\n"):
        raise HithinkError(2001, "同花顺 API Key 尚未配置或格式无效", http_status=503, reason="api_key_missing")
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
        raise HithinkError(5002, "同花顺数据接口响应超时", http_status=504, reason="upstream_timeout") from exc
    except httpcore.NetworkError as exc:
        raise HithinkError(5003, "同花顺数据接口网络连接失败", http_status=503, reason="upstream_network_error") from exc
    except ValueError as exc:
        if str(exc) == "address_not_approved":
            raise HithinkError(5003, "同花顺目标公网地址校验未通过", http_status=503, reason="address_not_approved") from exc
        raise HithinkError(5003, "同花顺数据接口访问受限", http_status=503, reason="upstream_unavailable") from exc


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
        kind = "daily_limited" if is_daily else "rate_limited"
        raise HithinkError(
            4001,
            "同花顺今日调用额度已达上限，请明日再试" if is_daily else "同花顺请求过于频繁，请稍后再试",
            http_status=429,
            upstream_request_id=upstream_rid,
            retry_after=3600 if is_daily else 10,
            rate_limit_kind=kind,
            reason=kind,
        )
    if status in (401, 403) or upstream_code in (2001, 2003, 2004):
        if upstream_code == 2004:
            raise HithinkError(
                2004,
                "当前同花顺 API Key 未获该接口能力授权",
                http_status=403,
                upstream_request_id=upstream_rid,
                reason="capability_unauthorized",
            )
        raise HithinkError(
            2003,
            "同花顺 API Key 无效或已失效，请检查配置",
            http_status=403,
            upstream_request_id=upstream_rid,
            reason="key_invalid",
        )
    raise HithinkError(
        5003,
        f"同花顺接口返回异常状态（HTTP {status}）",
        http_status=502,
        upstream_request_id=upstream_rid,
        reason="upstream_http_error",
    )


def decode_envelope(raw: bytes) -> tuple[object, str | None]:
    """Decode and validate Fuyao's standard {code, message, request_id, data} envelope."""
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_RESPONSE_BYTES:
        raise HithinkError(5001, "同花顺响应大小无效", http_status=502, reason="response_size_invalid")
    try:
        payload = json.loads(
            raw,
            parse_float=Decimal,
            object_pairs_hook=unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non_finite")),
        )
    except (ValueError, UnicodeDecodeError) as exc:
        raise HithinkError(5001, "同花顺返回非有效 JSON", http_status=502, reason="invalid_json") from exc
    if not isinstance(payload, dict) or type(payload.get("code")) is not int:
        raise HithinkError(5001, "同花顺响应信封格式无效", http_status=502, reason="invalid_envelope")
    rid = payload.get("request_id") if isinstance(payload.get("request_id"), str) else None
    code = payload["code"]
    msg = payload.get("message") if isinstance(payload.get("message"), str) else ""
    if code == 0:
        data = payload.get("data")
        if data is None:
            raise HithinkError(3002, "同花顺数据尚未准备", http_status=503, upstream_request_id=rid, reason="data_not_ready")
        return data, rid
    if code == 4001:
        _raise_envelope_or_http_error(raw, 429)
    if code in (2001, 2003, 2004):
        _raise_envelope_or_http_error(raw, 403)
    if code in (1001, 1002, 1003, 1004):
        raise HithinkError(code, f"同花顺请求参数错误（code={code}）", http_status=400, upstream_request_id=rid, reason="upstream_param_error")
    if code == 3001:
        raise HithinkError(3001, "未找到对应的 A 股标的", http_status=404, upstream_request_id=rid, reason="symbol_not_found")
    if code == 3002:
        raise HithinkError(3002, "同花顺数据暂未就绪，请稍后再查", http_status=503, upstream_request_id=rid, reason="data_not_ready")
    if code == 3004:
        raise HithinkError(3004, "该标的类型不支持当前同花顺接口", http_status=400, upstream_request_id=rid, reason="unsupported_asset_type")
    raise HithinkError(
        5002 if code == 5002 else 5003,
        f"同花顺上游暂不可用（{msg or f'code={code}'}）",
        http_status=502,
        upstream_request_id=rid,
        reason="upstream_unavailable",
    )


async def fetch_json(
    path: str,
    params: dict[str, object],
    api_key: str,
    *,
    timeout: float = 15.0,
    transport_override=None,
    breaker: CircuitBreaker | None = None,
) -> tuple[object, str | None]:
    if breaker is not None:
        breaker.check_or_raise()
    try:
        raw = await fetch_raw(path, params, api_key, timeout=timeout, transport_override=transport_override)
        result = decode_envelope(raw)
        if breaker is not None:
            breaker.record_success()
        return result
    except HithinkError as exc:
        if breaker is not None:
            breaker.record_error(exc)
        raise


def to_json_safe(value):
    """Convert Decimal values from strict JSON decode into finite floats/primitives without losing nulls."""
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        if value == value.to_integral_value():
            return int(value)
        val = float(value)
        return val if math.isfinite(val) else None
    if isinstance(value, dict):
        return {k: to_json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_json_safe(v) for v in value]
    return value


async def fetch(target, query, cursor, api_key: str, *, transport_override=None, breaker: CircuitBreaker | None = None):
    """Market transport entrypoint for licensed hithink latest & bars queries (none/qfq/hfq)."""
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
        if breaker is not None:
            breaker.check_or_raise()
        if query.kind == "latest":
            if cursor is not None:
                raise ValueError("hithink_latest_no_cursor")
            raw = await fetch_raw(
                "/api/a-share/prices/snapshot",
                {"thscodes": symbol},
                api_key,
                transport_override=transport_override,
            )
            decode_envelope(raw)
            if breaker is not None:
                breaker.record_success()
            return raw, "http_response_body"
        start, end, _ = page_window(query, cursor)
        interval = FRAME_TO_INTERVAL[query.frame]
        _, fuyao_adjust = normalize_adjust(query.adjust)
        if query.frame == "day":
            raw = await fetch_raw(
                "/api/a-share/prices/historical",
                {
                    "thscode": symbol,
                    "interval": interval,
                    "start": _date_to_ms(start, end_of_day=False),
                    "end": _date_to_ms(end, end_of_day=True),
                    "adjust": fuyao_adjust,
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
                    "adjust": fuyao_adjust,
                },
                api_key,
                transport_override=transport_override,
            )
        decode_envelope(raw)
        if breaker is not None:
            breaker.record_success()
        return raw, "http_response_body"
    except HithinkError as exc:
        if breaker is not None:
            breaker.record_error(exc)
        if exc.http_status in (401, 403, 429, 502, 503, 504):
            raise ResponseFailure(
                json.dumps({"code": exc.code, "message": exc.message, "reason": exc.reason}, ensure_ascii=False).encode(),
                exc.http_status,
            ) from exc
        raise ValueError("hithink_fetch_failed") from exc


def parse(raw: bytes, query, *, cursor_in: str | None = None):
    """Parse Fuyao snapshot or historical bar bytes (none/qfq/hfq) into canonical Alcor facts."""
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

    # Historical bars (day / week / month, none / qfq / hfq)
    start, end, next_cursor = page_window(query, cursor_in)
    canonical_adjust, provider_adjust = normalize_adjust(query.adjust)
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
                "adjust": canonical_adjust,
                "providerAdjust": provider_adjust,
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
        "stale": False,
        "degraded": False,
        "cachedAt": datetime.now(UTC).isoformat(),
        "metrics": metrics if has_any else None,
        "valuation": valuation_out,
        "indicators": indicators_out,
        "upstreamRequestIds": {k: v for k, v in (upstream_request_ids or {}).items() if v},
        **({} if has_any else {"error": "同花顺暂未返回该标的财务报表记录"}),
    }


def build_financial_window_params(
    *,
    period: str,
    limit: int | None = None,
    start: str | None = None,
    end: str | None = None,
) -> dict[str, object]:
    """Enforce Fuyao's mutually exclusive limit vs [start, end] contract (code=1004 on conflict)."""
    if period not in ("quarterly", "annual"):
        raise HithinkError(1002, "period 仅支持 quarterly 或 annual", http_status=400, reason="invalid_period")
    has_start = bool(start)
    has_end = bool(end)
    if has_start != has_end:
        raise HithinkError(1004, "start 与 end 必须同时传入（不支持半开区间）", http_status=400, reason="parameter_conflict")
    if (has_start or has_end) and limit is not None:
        raise HithinkError(1004, "limit 与 start/end 时间区间模式互斥，请二选一", http_status=400, reason="parameter_conflict")
    if has_start and has_end:
        try:
            start_day = date.fromisoformat(start)  # type: ignore[arg-type]
            end_day = date.fromisoformat(end)  # type: ignore[arg-type]
        except ValueError as exc:
            raise HithinkError(1002, "start/end 日期格式无效（须为 YYYY-MM-DD）", http_status=400, reason="invalid_date") from exc
        if end_day < start_day or (end_day - start_day).days > MAX_HISTORY_SPAN_DAYS:
            raise HithinkError(1003, "起止时间区间无效或超过 10 年上限", http_status=400, reason="out_of_range")
        return {
            "period": period,
            "start": _date_to_ms(start_day, end_of_day=False),
            "end": _date_to_ms(end_day, end_of_day=True),
        }
    effective_limit = 8 if limit is None else limit
    if type(effective_limit) is not int or not 1 <= effective_limit <= 20:
        raise HithinkError(1003, "limit 须在 1 到 20 之间", http_status=400, reason="out_of_range")
    return {"period": period, "limit": effective_limit}


async def fetch_a_share_financials(
    raw_code: str,
    api_key: str,
    *,
    period: str = "quarterly",
    limit: int | None = None,
    start: str | None = None,
    end: str | None = None,
    transport_override=None,
    breaker: CircuitBreaker | None = None,
) -> dict:
    """Fetch income, balance, cashflow, valuation and latest indicators concurrently."""
    symbol = thscode("CN", raw_code)
    window = build_financial_window_params(period=period, limit=limit, start=start, end=end)

    async def safe_fetch(path, params):
        try:
            return await fetch_json(path, params, api_key, transport_override=transport_override, breaker=breaker)
        except HithinkError as exc:
            if exc.code in (3001, 3002):
                return {"item": []}, exc.upstream_request_id
            raise

    params = {"thscode": symbol, **window}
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

    income_rows = income_data.get("item") if isinstance(income_data, dict) and isinstance(income_data.get("item"), list) else []
    balance_rows = balance_data.get("item") if isinstance(balance_data, dict) and isinstance(balance_data.get("item"), list) else []
    cash_rows = cash_data.get("item") if isinstance(cash_data, dict) and isinstance(cash_data.get("item"), list) else []
    used_period = period

    # Fallback to annual statements if quarterly returned no records.
    if period == "quarterly" and not (income_rows or balance_rows or cash_rows):
        annual_params = {"thscode": symbol, **window, "period": "annual"}
        income_res, balance_res, cash_res = await asyncio.gather(
            safe_fetch("/api/a-share/financials/income-statements", annual_params),
            safe_fetch("/api/a-share/financials/balance-sheets", annual_params),
            safe_fetch("/api/a-share/financials/cash-flow-statements", annual_params),
        )
        income_data, income_rid = income_res
        balance_data, balance_rid = balance_res
        cash_data, cash_rid = cash_res
        income_rows = income_data.get("item") if isinstance(income_data, dict) and isinstance(income_data.get("item"), list) else []
        balance_rows = balance_data.get("item") if isinstance(balance_data, dict) and isinstance(balance_data.get("item"), list) else []
        cash_rows = cash_data.get("item") if isinstance(cash_data, dict) and isinstance(cash_data.get("item"), list) else []
        used_period = "annual"

    val_items = val_data.get("item") if isinstance(val_data, dict) and isinstance(val_data.get("item"), list) else []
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
                breaker=breaker,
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
