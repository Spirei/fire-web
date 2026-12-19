"""Hithink (Fuyao / 同花顺金融数据) settings, connection test, circuit-breaker fallback, and full A-share/index/news/HK-IPO APIs.

All endpoints enforce strict query validation and return the canonical
{code, message, request_id, data} envelope (with optional machine-readable reason on errors).
Admin configuration seals the API Key in PostgreSQL via PrivateRuntimeSettings (Fernet)
and never echoes plaintext credentials.
"""

import asyncio
import copy
import json
import re
import time
from dataclasses import asdict
from datetime import UTC, date, datetime
from hashlib import sha256
from ipaddress import ip_address
from uuid import UUID, uuid5

from fastapi import HTTPException, Request

from .api_envelope import (
    ParameterError,
    envelope_error,
    envelope_ok,
    parse_bool_param,
    parse_int_param,
    strict_query_params,
)
from .dividend_sources import Target
from .fx_provider_parser import unique
from .fx_provider_transport import resolve
from .legacy_history_bars import history_member
from .legacy_identity import assert_native_origin
from .market_authority import Authority, Policy
from .market_hithink import (
    BASE_URL,
    HOST,
    SOURCE,
    VERSION,
    CircuitBreaker,
    HithinkError,
    _date_to_ms,
    _ms_to_shanghai_date,
    build_financial_window_params,
    fetch_a_share_financials,
    fetch_json,
    normalize_adjust,
    thscode,
    to_json_safe,
)
from .market_worker import Bound
from .private_runtime_settings import PrivateRuntimeSettings, load_runtime_on_connection
from .profile_http import bounded_body
from .security import lock_mutation_identity, lock_read_identity

STALE_RETENTION_SECONDS = 7 * 24 * 3600

# Allowlisted mappings from Alcor friendly sub-routes to Fuyao official paths & allowed query params.
SPECIAL_DATA_ROUTES: dict[str, tuple[str, frozenset[str], frozenset[str], float]] = {
    "hot-stock-list": ("/api/a-share/special-data/hot-stock-list", frozenset({"period", "limit"}), frozenset(), 60.0),
    "skyrocket-list": ("/api/a-share/special-data/skyrocket-list", frozenset({"period", "limit"}), frozenset(), 60.0),
    "hot-stock-list-history": ("/api/a-share/special-data/hot-stock-list-history", frozenset({"date"}), frozenset({"date"}), 300.0),
    "hot-stock-rank-trend": ("/api/a-share/special-data/hot-stock-rank-trend", frozenset({"thscode", "code", "start_date", "end_date"}), frozenset({"start_date", "end_date"}), 300.0),
    "limit-up-pool": ("/api/a-share/special-data/limit-up-pool", frozenset({"date_ms", "page", "size", "sort_field", "sort_dir"}), frozenset(), 60.0),
    "limit-down-pool": ("/api/a-share/special-data/limit-down-pool", frozenset({"date_ms", "page", "size", "sort_field", "sort_dir"}), frozenset(), 60.0),
    "limit-break-pool": ("/api/a-share/special-data/limit-break-pool", frozenset({"date_ms", "page", "size", "sort_field", "sort_dir"}), frozenset(), 60.0),
    "limit-up-ladder": ("/api/a-share/special-data/limit-up-ladder", frozenset(), frozenset(), 60.0),
    "limit-up-statistics": ("/api/a-share/special-data/limit-up-statistics", frozenset({"date"}), frozenset(), 60.0),
    "dragon-tiger-list": ("/api/a-share/special-data/dragon-tiger-list", frozenset({"board_type", "date"}), frozenset(), 300.0),
    "dragon-tiger-stock-institution": ("/api/a-share/special-data/dragon-tiger-stock-institution", frozenset({"thscode", "code", "date", "range_days"}), frozenset(), 300.0),
    "dragon-tiger-department-classic-record": ("/api/a-share/special-data/dragon-tiger-department-classic-record", frozenset({"department_id"}), frozenset({"department_id"}), 300.0),
    "dragon-tiger-department-history": ("/api/a-share/special-data/dragon-tiger-department-history", frozenset({"department_id", "page", "size", "min_net_buy_amount", "sort_field", "sort_dir"}), frozenset({"department_id"}), 300.0),
    "abnormal-monitor-list": ("/api/a-share/special-data/abnormal-monitor-list", frozenset({"state", "page", "size"}), frozenset(), 120.0),
    "anomaly-analysis-list": ("/api/a-share/special-data/anomaly-analysis-list", frozenset({"tag_codes"}), frozenset(), 60.0),
    "anomaly-analysis-stock": ("/api/a-share/special-data/anomaly-analysis-stock", frozenset({"thscodes", "codes"}), frozenset(), 60.0),
    "auction-snapshot": ("/api/a-share/auction/snapshot", frozenset({"thscodes", "codes", "stage"}), frozenset(), 15.0),
    "auction-short-term-benchmark": ("/api/a-share/auction/short-term-benchmark", frozenset({"date"}), frozenset(), 120.0),
    "auction-opportunity-dates": ("/api/a-share/special-data/auction-opportunity-dates", frozenset(), frozenset(), 300.0),
    "auction-stock-opportunities": ("/api/a-share/special-data/auction-stock-opportunities", frozenset({"date", "warn_types", "market", "exclude_st", "thscodes", "codes", "sort_by", "sort_order", "page", "size"}), frozenset(), 60.0),
}

HK_IPO_ROUTES: dict[str, tuple[str, frozenset[str], frozenset[str], float]] = {
    "applications": ("/api/hk-share/ipo/application-list", frozenset({"page"}), frozenset(), 300.0),
    "calendar": ("/api/hk-share/ipo/calendar-list", frozenset({"status"}), frozenset({"status"}), 300.0),
    "detail": ("/api/hk-share/ipo/issue-detail", frozenset({"issue_code"}), frozenset({"issue_code"}), 300.0),
}

NEWS_ROUTES: dict[str, tuple[str, frozenset[str], frozenset[str], float]] = {
    "flash": ("/api/news/flash/list", frozenset({"tag_id", "seq"}), frozenset({"tag_id", "seq"}), 30.0),
    "flash-refresh": ("/api/news/flash/refresh", frozenset({"tag_id", "seq", "create_time_ms"}), frozenset({"tag_id", "seq", "create_time_ms"}), 15.0),
    "notices": ("/api/news/notice/list", frozenset({"thscode", "code", "ctime", "limit", "classify"}), frozenset(), 120.0),
    "notice-detail": ("/api/news/notice/detail", frozenset({"seq"}), frozenset({"seq"}), 600.0),
    "stock-timeline": ("/api/news/stock/timeline-list", frozenset({"thscode", "code", "offset", "size"}), frozenset({"offset"}), 60.0),
    "anomalies": ("/api/news/anomaly/analysis", frozenset({"begin_date", "end_date", "thscode", "code"}), frozenset({"begin_date", "end_date"}), 120.0),
    "topics": ("/api/news/topic/hot-list", frozenset({"cursor", "limit", "important_only"}), frozenset(), 120.0),
    "article": ("/api/news/article/detail", frozenset({"client_type", "encoded_seq"}), frozenset({"client_type", "encoded_seq"}), 600.0),
}

BATCH_STATEMENT_PATHS = {
    "income": "/api/a-share/financials/income-statements-batch",
    "balance": "/api/a-share/financials/balance-sheets-batch",
    "cashflow": "/api/a-share/financials/cash-flow-statements-batch",
}


class _BoundedTTLCache:
    def __init__(self, *, max_entries: int = 256):
        self._max = max_entries
        self._store: dict[str, tuple[float, object]] = {}

    def get(self, key: str):
        entry = self._store.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if time.monotonic() >= expires_at:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value, ttl_seconds: float):
        now = time.monotonic()
        if len(self._store) >= self._max:
            expired = [k for k, (exp, _) in self._store.items() if now >= exp]
            for k in expired:
                self._store.pop(k, None)
            if len(self._store) >= self._max:
                oldest = min(self._store.items(), key=lambda item: item[1][0])[0]
                self._store.pop(oldest, None)
        self._store[key] = (now + ttl_seconds, value)

    def clear(self):
        self._store.clear()


class HithinkService:
    def __init__(self, db, settings, authority):
        self.db = db
        self.settings = settings
        self.authority = authority
        self.cache = _BoundedTTLCache(max_entries=384)
        self.stale_cache = _BoundedTTLCache(max_entries=256)
        self.breaker = CircuitBreaker()
        object.__setattr__(self.settings, "_hithink_breaker", self.breaker)
        self.last_test: dict[str, dict] = {}
        self._ticker_names: dict[str, str] = {}
        self._ticker_names_expires: float = 0.0
        self.transport_override = None

    def _override(self):
        if self.settings.environment == "test":
            return self.transport_override
        return None

    def _active_api_key(self) -> str:
        secret = getattr(self.settings, "hithink_api_key", None)
        return secret.get_secret_value() if secret is not None else ""

    async def refresh_runtime(self):
        async with self.db.connection() as conn, conn.transaction():
            await load_runtime_on_connection(conn, self.settings)

    def _require_enabled(self, *, require_quotes: bool = False, require_financials: bool = False) -> str:
        api_key = self._active_api_key()
        if not getattr(self.settings, "hithink_enabled", False) or not api_key:
            raise HithinkError(
                2004,
                "同花顺金融数据需在「设置 → 投资与行情 → 同花顺金融数据」配置并启用 API Key",
                http_status=503,
                reason="hithink_disabled",
            )
        if require_financials and not getattr(self.settings, "hithink_enable_financials", True):
            raise HithinkError(2004, "站点尚未开启同花顺 A 股财务数据能力", http_status=503, reason="capability_disabled")
        if require_quotes and not getattr(self.settings, "hithink_enable_quotes", True):
            raise HithinkError(2004, "站点尚未开启同花顺 A 股行情能力", http_status=503, reason="capability_disabled")
        return api_key

    def _policy_id(self, owner_id: str) -> str:
        return "quotes-hithink-" + sha256(owner_id.encode()).hexdigest()[:20]

    async def read_admin_config(self, who) -> dict:
        service = PrivateRuntimeSettings(self.db)
        async with self.db.connection() as conn, conn.transaction():
            await lock_read_identity(conn, who, require_admin=True)
            revision, private = await service.private_on_connection(conn)
            policy_id = self._policy_id(who.id)
            quote_row = await (
                await conn.execute(
                    """SELECT c.revision FROM market_source_configs c
                       WHERE c.owner_id=%s AND c.policy_id=%s AND c.origin_instance=%s
                         AND NOT EXISTS (
                           SELECT 1 FROM market_source_revocations r
                           WHERE r.owner_id=c.owner_id AND r.revision=c.revision
                         )
                       ORDER BY c.created_at DESC LIMIT 1""",
                    (who.id, policy_id, self.settings.instance_id),
                )
            ).fetchone()
        api_key_set = bool(private.get("hithinkApiKey"))
        enabled = bool(private.get("hithinkEnabled", False))
        enable_financials = bool(private.get("hithinkEnableFinancials", True))
        enable_quotes = bool(private.get("hithinkEnableQuotes", True))
        return {
            "provider": SOURCE,
            "providerName": "同花顺金融数据（扶摇 API）",
            "baseUrl": BASE_URL,
            "revision": revision,
            "enabled": enabled,
            "enableFinancials": enable_financials,
            "enableQuotes": enable_quotes,
            "apiKeyConfigured": api_key_set,
            "quoteSourceConfigured": bool(quote_row),
            "health": self.breaker.snapshot(),
            "lastTest": self.last_test.get(who.id),
            "capabilities": {
                "aShareFinancials": enabled and enable_financials and api_key_set,
                "aShareQuotes": enabled and enable_quotes and api_key_set,
                "aShareHistory": enabled and enable_quotes and api_key_set,
                "adjustments": ["none", "qfq", "hfq"],
                "aShareIndices": enabled and api_key_set,
                "aShareSpecialData": enabled and api_key_set,
                "newsAndNotices": enabled and api_key_set,
                "hkShareIpo": enabled and api_key_set,
                "tickerSearch": enabled and api_key_set,
            },
        }

    async def read_config_receipt(self, who, request_id: str) -> dict:
        service = PrivateRuntimeSettings(self.db)
        try:
            receipt = await service.receipt(who, request_id)
        except HTTPException as exc:
            code = 3001 if exc.status_code == 404 else 1002
            raise HithinkError(code, str(exc.detail), http_status=exc.status_code) from exc
        return receipt

    async def _sync_quote_source(self, conn, who, rid: UUID, enabled_quotes: bool) -> tuple[bool, str | None]:
        """Register or keep the owner's CN hithink Target + Policy when quote capability is enabled."""
        if not enabled_quotes:
            return False, None
        try:
            async with asyncio.timeout(3):
                addresses = tuple(await resolve(HOST, 443))
            if not addresses or any(
                not ip_address(a).is_global or ip_address(a).is_multicast for a in addresses
            ):
                return False, "同花顺公网地址暂时无法解析，已保存配置，稍后可重试同步行情源"
        except Exception:  # noqa: BLE001 -- Never block saving API key on transient DNS lookup.
            return False, "同花顺公网地址暂时无法解析，已保存配置，稍后可重试同步行情源"

        policy_id = self._policy_id(who.id)
        target = Target(
            policy_id,
            SOURCE,
            HOST,
            443,
            addresses,
            approved_access=True,
            dns_policy="public_dns",
        )
        policy = Policy(
            policy_id,
            SOURCE,
            VERSION,
            policy_id,
            target.fingerprint,
            who.id,
            "hithink-settings-v1",
            ("latest", "bars.day", "bars.week", "bars.month"),
            ("CN",),
        )
        private_service = PrivateRuntimeSettings(Bound(conn, self.settings))
        revision, private = await private_service.private_on_connection(conn)
        if private.get("_unavailableGroups", {}).get("sources"):
            return False, "原行情配置暂不可用，请先恢复行情源配置"
        targets = [t for t in copy.deepcopy(private.get("dividend_source_targets", [])) if t.get("id") != policy_id]
        targets.append(asdict(target))
        policies = [p for p in copy.deepcopy(private.get("market_data_policies", [])) if p.get("id") != policy_id]
        policies.append(asdict(policy))
        await private_service.save(
            who,
            {
                "requestId": str(uuid5(rid, "hithink-quote-source")),
                "expectedRevision": revision,
                "group": "sources",
                "patch": {
                    "dividend_source_targets": targets,
                    "market_data_policies": policies,
                    "quoteSource": private.get("quoteSource") or "auto",
                    "quoteSourceOrder": private.get("quoteSourceOrder") or ["futu", "tencent", "eastmoney", "yahoo"],
                },
            },
            connection=conn,
        )
        bound = Authority(Bound(conn, self.settings), tuple(Policy(**p) for p in policies))
        current = await (
            await conn.execute(
                """SELECT c.revision FROM market_source_configs c JOIN users u ON u.id=c.owner_id
                   WHERE c.owner_id=%s AND c.policy_id=%s AND c.policy_fingerprint=%s
                     AND c.origin_instance=%s AND c.session_version=u.session_version
                     AND NOT EXISTS (
                       SELECT 1 FROM market_source_revocations r
                       WHERE r.owner_id=c.owner_id AND r.revision=c.revision
                     )
                   ORDER BY c.created_at DESC LIMIT 1""",
                (who.id, policy.id, policy.fingerprint, self.settings.instance_id),
            )
        ).fetchone()
        if not current:
            await bound.configure(who, uuid5(rid, "configure:" + policy.id), policy.id)
        return True, None

    async def save_admin_config(self, who, raw: dict) -> dict:
        allowed_keys = {
            "requestId",
            "expectedRevision",
            "enabled",
            "enableFinancials",
            "enableQuotes",
            "apiKeyAction",
            "apiKey",
        }
        if not isinstance(raw, dict) or set(raw) - allowed_keys:
            raise HithinkError(1002, "配置字段无效", http_status=400, reason="invalid_fields")
        try:
            rid = UUID(str(raw["requestId"]))
        except (ValueError, TypeError, KeyError) as exc:
            raise HithinkError(1001, "缺少或无效的 requestId（须为 UUID）", http_status=400, reason="missing_request_id") from exc
        expected = raw.get("expectedRevision")
        if type(expected) is not int or expected < 0:
            raise HithinkError(1002, "expectedRevision 须为非负整数", http_status=400, reason="invalid_revision")

        enabled = raw.get("enabled")
        enable_financials = raw.get("enableFinancials", True)
        enable_quotes = raw.get("enableQuotes", True)
        if not all(type(v) is bool for v in (enabled, enable_financials, enable_quotes)):
            raise HithinkError(1002, "启用开关须为布尔值", http_status=400, reason="invalid_boolean")

        action = raw.get("apiKeyAction", "keep")
        if action not in ("keep", "set", "clear"):
            raise HithinkError(1002, "apiKeyAction 仅支持 keep、set 或 clear", http_status=400, reason="invalid_action")
        api_key_value = raw.get("apiKey", "")
        if action == "set":
            if not isinstance(api_key_value, str) or not api_key_value.strip():
                raise HithinkError(1001, "请填写同花顺 API Key", http_status=400, reason="missing_api_key")
            api_key_value = api_key_value.strip()
            if len(api_key_value.encode("utf-8")) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in api_key_value):
                raise HithinkError(1002, "API Key 包含非法字符或过长", http_status=400, reason="invalid_api_key")

        secret_actions = (
            {"hithinkApiKey": {"action": "set", "value": api_key_value}}
            if action == "set"
            else {"hithinkApiKey": {"action": "clear"}}
            if action == "clear"
            else {"hithinkApiKey": {"action": "keep"}}
        )

        quote_warning = None
        async with self.db.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("identity-management:" + who.id,))
            await lock_mutation_identity(conn, who, require_admin=True)
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('private-runtime-settings',0))")
            private_service = PrivateRuntimeSettings(Bound(conn, self.settings))
            try:
                saved = await private_service.save(
                    who,
                    {
                        "requestId": str(rid),
                        "expectedRevision": expected,
                        "group": "hithink",
                        "patch": {
                            "hithinkEnabled": enabled,
                            "hithinkEnableFinancials": enable_financials,
                            "hithinkEnableQuotes": enable_quotes,
                        },
                        "secretActions": secret_actions,
                    },
                    connection=conn,
                )
            except HTTPException as exc:
                code = 1004 if exc.status_code == 409 else 1002
                raise HithinkError(
                    code,
                    str(exc.detail),
                    http_status=exc.status_code,
                    reason="revision_conflict" if exc.status_code == 409 else "invalid_config",
                ) from exc

            has_key = saved.get("secretState", {}).get("hithinkApiKey") == "configured"
            if enabled and enable_quotes and has_key:
                _, quote_warning = await self._sync_quote_source(conn, who, rid, True)

        await self.refresh_runtime()
        self.cache.clear()
        if action in ("set", "clear"):
            self.breaker.reset()
        config = await self.read_admin_config(who)
        return {**config, "requestId": str(rid), "warning": quote_warning}

    async def test_connection(self, who, raw_api_key: str | None = None) -> dict:
        await self.refresh_runtime()
        using_preview = bool((raw_api_key or "").strip())
        api_key = (raw_api_key or "").strip() or self._active_api_key()
        if not api_key:
            raise HithinkError(2001, "请先填写或保存同花顺 API Key 再测试连接", http_status=400, reason="api_key_missing")
        started = time.perf_counter()
        tested_at = datetime.now(UTC).isoformat()
        try:
            # Explicit admin probe bypasses open breaker so admin can verify recovery immediately.
            data, upstream_rid = await fetch_json(
                "/api/a-share/prices/snapshot",
                {"thscodes": "600519.SH"},
                api_key,
                timeout=12.0,
                transport_override=self._override(),
            )
            if not using_preview:
                self.breaker.record_success()
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            items = data.get("item") if isinstance(data, dict) else None
            row = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else None
            price = float(row["last_price"]) if row and row.get("last_price") is not None else None
            ts = data.get("timestamp") if isinstance(data, dict) else None
            source_time = datetime.fromtimestamp(ts / 1000, UTC).isoformat() if type(ts) is int and ts > 0 else None
            result = {
                "ok": True,
                "state": "available",
                "thscode": "600519.SH",
                "price": price,
                "sourceTime": source_time,
                "elapsedMs": elapsed_ms,
                "upstreamRequestId": upstream_rid,
                "testedAt": tested_at,
                "message": "连接正常，已获取 600519.SH 行情快照",
            }
        except HithinkError as exc:
            if not using_preview:
                self.breaker.record_error(exc)
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            result = {
                "ok": False,
                "state": exc.rate_limit_kind or ("key_invalid" if exc.code in (2001, 2003) else "unavailable"),
                "code": exc.code,
                "reason": exc.reason,
                "thscode": "600519.SH",
                "price": None,
                "sourceTime": None,
                "elapsedMs": elapsed_ms,
                "upstreamRequestId": exc.upstream_request_id,
                "testedAt": tested_at,
                "message": exc.message,
            }
        if not using_preview:
            self.last_test[who.id] = result
        return result

    async def _ensure_ticker_names(self, api_key: str) -> dict[str, str]:
        """Lazily cache A-share thscode -> Chinese name mapping from /api/meta/tickers/list."""
        now = time.monotonic()
        if self._ticker_names and now < self._ticker_names_expires:
            return self._ticker_names
        if self.breaker.is_open():
            return self._ticker_names
        try:
            data, _ = await fetch_json(
                "/api/meta/tickers/list",
                {"asset_type": "a-share", "limit": 1000, "offset": 0},
                api_key,
                timeout=8.0,
                transport_override=self._override(),
            )
            if isinstance(data, dict) and isinstance(data.get("item"), list):
                names = dict(self._ticker_names)
                for row in data["item"]:
                    if isinstance(row, dict) and isinstance(row.get("thscode"), str):
                        label = row.get("name") or row.get("short_name")
                        if isinstance(label, str) and label.strip():
                            names[row["thscode"].upper()] = label.strip()
                if names:
                    self._ticker_names = names
                    self._ticker_names_expires = now + 12 * 3600
        except HithinkError:
            pass
        return self._ticker_names

    async def get_a_share_financials(
        self,
        raw_code: str,
        *,
        period: str = "quarterly",
        limit: int | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled(require_financials=True)
        try:
            symbol = thscode("CN", raw_code)
        except ValueError as exc:
            raise HithinkError(1002, "A 股代码格式无效（需 6 位数字代码）", http_status=400, reason="invalid_code") from exc

        # Validate mutual exclusion early before cache lookup.
        build_financial_window_params(period=period, limit=limit, start=start, end=end)
        cache_key = f"fin:{symbol}:{period}:{limit}:{start}:{end}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            result = await fetch_a_share_financials(
                raw_code,
                api_key,
                period=period,
                limit=limit,
                start=start,
                end=end,
                transport_override=self._override(),
                breaker=self.breaker,
            )
            self.cache.set(cache_key, result, ttl_seconds=600.0)
            if result.get("supported"):
                self.stale_cache.set(cache_key, result, ttl_seconds=STALE_RETENTION_SECONDS)
            return result
        except HithinkError as exc:
            if exc.code in (2001, 2003, 4001, 5002, 5003):
                stale = self.stale_cache.get(cache_key)
                if isinstance(stale, dict):
                    return {
                        **stale,
                        "stale": True,
                        "degraded": True,
                        "fallbackReason": exc.reason or str(exc.code),
                        "fallbackMessage": exc.message,
                    }
            raise

    async def get_a_share_financials_batch(
        self,
        statement: str,
        raw_codes: str,
        *,
        period: str = "quarterly",
        limit: int | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled(require_financials=True)
        if statement not in BATCH_STATEMENT_PATHS:
            raise HithinkError(1002, "statement 仅支持 income、balance 或 cashflow", http_status=400, reason="invalid_statement")
        window = build_financial_window_params(period=period, limit=limit, start=start, end=end)
        tokens = [t.strip() for t in (raw_codes or "").split(",") if t.strip()]
        if not tokens:
            raise HithinkError(1001, "缺少必填参数 codes", http_status=400, reason="missing_parameter")
        if len(tokens) > 10:
            raise HithinkError(1003, "批量财报单次最多查询 10 只标的", http_status=400, reason="out_of_range")
        normalized, skipped = self._split_cn_codes(tokens)
        if not normalized:
            raise HithinkError(3001, "无有效的 A 股标的代码", http_status=404, reason="symbol_not_found")
        cache_key = f"finbatch:{statement}:{','.join(normalized)}:{period}:{limit}:{start}:{end}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            BATCH_STATEMENT_PATHS[statement],
            {"thscodes": ",".join(normalized), **window},
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        groups = {}
        for entry in (data.get("item") if isinstance(data, dict) and isinstance(data.get("item"), list) else []):
            if isinstance(entry, dict) and isinstance(entry.get("thscode"), str):
                groups[entry["thscode"].upper()] = entry
        ordered_items = []
        for sym in normalized:
            entry = groups.get(sym)
            if entry is not None:
                ordered_items.append({
                    "thscode": sym,
                    "timestamp": entry.get("timestamp"),
                    "item": to_json_safe(entry.get("item") if isinstance(entry.get("item"), list) else []),
                })
            else:
                ordered_items.append({"thscode": sym, "timestamp": None, "item": []})
        payload = {
            "source": SOURCE,
            "statement": statement,
            "period": period,
            "currency": "CNY",
            "timezone": "Asia/Shanghai",
            "total": len(ordered_items),
            "upstreamRequestId": upstream_rid,
            "items": ordered_items,
            "skipped": skipped,
        }
        self.cache.set(cache_key, payload, ttl_seconds=600.0)
        return payload

    async def get_a_share_indicators(self, raw_code: str, report: str) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled(require_financials=True)
        try:
            symbol = thscode("CN", raw_code)
        except ValueError as exc:
            raise HithinkError(1002, "A 股代码格式无效", http_status=400, reason="invalid_code") from exc
        if not re.fullmatch(r"\d{4}-[1-4]", (report or "").strip()):
            raise HithinkError(1002, "report 格式须为 yyyy-1、yyyy-2、yyyy-3 或 yyyy-4", http_status=400, reason="invalid_report")
        clean_report = report.strip()
        cache_key = f"ind:{symbol}:{clean_report}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/a-share/financials/indicators",
            {"thscode": symbol, "report": clean_report},
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        payload = {
            "source": SOURCE,
            "thscode": symbol,
            "report": clean_report,
            "upstreamRequestId": upstream_rid,
            "abilities": to_json_safe(data.get("abilities") if isinstance(data, dict) else []),
        }
        self.cache.set(cache_key, payload, ttl_seconds=600.0)
        return payload

    async def get_a_share_valuations(self, raw_codes: str) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled(require_financials=True)
        tokens = [t.strip() for t in (raw_codes or "").split(",") if t.strip()]
        if not tokens:
            raise HithinkError(1001, "缺少必填参数 codes", http_status=400, reason="missing_parameter")
        if len(tokens) > 50:
            raise HithinkError(1003, "单次最多查询 50 只标的估值", http_status=400, reason="out_of_range")
        normalized, skipped = self._split_cn_codes(tokens)
        if not normalized:
            raise HithinkError(3001, "无有效的 A 股标的代码", http_status=404, reason="symbol_not_found")
        cache_key = "val:" + ",".join(normalized)
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/a-share/valuations/snapshot",
            {"thscodes": ",".join(normalized)},
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        by_sym = {}
        for row in (data.get("item") if isinstance(data, dict) and isinstance(data.get("item"), list) else []):
            if isinstance(row, dict) and isinstance(row.get("thscode"), str):
                by_sym[row["thscode"].upper()] = row
        items = []
        for sym in normalized:
            row = by_sym.get(sym)
            if row:
                items.append({
                    "thscode": sym,
                    "ticker": row.get("ticker") or sym.split(".")[0],
                    "name": row.get("name"),
                    "peTtm": float(row["pe_ttm"]) if row.get("pe_ttm") is not None else None,
                    "peMrq": float(row["pe_mrq"]) if row.get("pe_mrq") is not None else None,
                    "pbMrq": float(row["pb_mrq"]) if row.get("pb_mrq") is not None else None,
                    "psTtm": float(row["ps_ttm"]) if row.get("ps_ttm") is not None else None,
                    "pcfTtm": float(row["pcf_ttm"]) if row.get("pcf_ttm") is not None else None,
                    "empty": False,
                })
            else:
                items.append({
                    "thscode": sym,
                    "ticker": sym.split(".")[0],
                    "name": None,
                    "peTtm": None,
                    "peMrq": None,
                    "pbMrq": None,
                    "psTtm": None,
                    "pcfTtm": None,
                    "empty": True,
                })
        ts = data.get("timestamp") if isinstance(data, dict) else None
        payload = {
            "source": SOURCE,
            "timestampMs": ts if type(ts) is int else None,
            "sourceTime": datetime.fromtimestamp(ts / 1000, UTC).isoformat() if type(ts) is int and ts > 0 else None,
            "timezone": "Asia/Shanghai",
            "total": len(items),
            "upstreamRequestId": upstream_rid,
            "items": items,
            "skipped": skipped,
        }
        self.cache.set(cache_key, payload, ttl_seconds=300.0)
        return payload

    def _split_cn_codes(self, tokens: list[str]) -> tuple[list[str], list[str]]:
        normalized: list[str] = []
        skipped: list[str] = []
        for token in tokens:
            try:
                sym = thscode("CN", token)
                if sym not in normalized:
                    normalized.append(sym)
            except ValueError:
                skipped.append(token)
        return normalized, skipped

    async def get_a_share_snapshot(self, raw_codes: str) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled(require_quotes=True)
        tokens = [t.strip() for t in (raw_codes or "").split(",") if t.strip()]
        if not tokens:
            raise HithinkError(1001, "缺少必填参数 codes", http_status=400, reason="missing_parameter")
        if len(tokens) > 20:
            raise HithinkError(1003, "单次最多查询 20 只 A 股", http_status=400, reason="out_of_range")
        normalized, skipped = self._split_cn_codes(tokens)
        if not normalized:
            raise HithinkError(3001, "无有效的 A 股标的代码", http_status=404, reason="symbol_not_found")
        cache_key = "snap:" + ",".join(normalized)
        cached = self.cache.get(cache_key)
        if cached is not None:
            return {**cached, "skipped": skipped}
        data, upstream_rid = await fetch_json(
            "/api/a-share/prices/snapshot",
            {"thscodes": ",".join(normalized)},
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        names = await self._ensure_ticker_names(api_key)
        ts = data.get("timestamp") if isinstance(data, dict) else None
        by_sym = {}
        for row in (data.get("item") if isinstance(data, dict) and isinstance(data.get("item"), list) else []):
            if isinstance(row, dict) and isinstance(row.get("thscode"), str):
                by_sym[row["thscode"].upper()] = row
        items = []
        for sym in normalized:
            row = by_sym.get(sym)
            if row is None:
                items.append({
                    "thscode": sym,
                    "ticker": sym.split(".")[0],
                    "name": names.get(sym),
                    "currency": "CNY",
                    "lastPrice": None,
                    "priceChange": None,
                    "priceChangePct": None,
                    "open": None,
                    "high": None,
                    "low": None,
                    "prevClose": None,
                    "volume": None,
                    "turnover": None,
                    "empty": True,
                })
                continue
            items.append({
                "thscode": sym,
                "ticker": row.get("ticker") or sym.split(".")[0],
                "name": row.get("name") or names.get(sym),
                "currency": "CNY",
                "lastPrice": float(row["last_price"]) if row.get("last_price") is not None else None,
                "priceChange": float(row["price_change"]) if row.get("price_change") is not None else None,
                "priceChangePct": float(row["price_change_ratio_pct"]) if row.get("price_change_ratio_pct") is not None else None,
                "open": float(row["open_price"]) if row.get("open_price") is not None else None,
                "high": float(row["high_price"]) if row.get("high_price") is not None else None,
                "low": float(row["low_price"]) if row.get("low_price") is not None else None,
                "prevClose": float(row["prev_price"]) if row.get("prev_price") is not None else None,
                "volume": float(row["volume"]) if row.get("volume") is not None else None,
                "turnover": float(row["turnover"]) if row.get("turnover") is not None else None,
                "empty": False,
            })
        payload = {
            "source": SOURCE,
            "timestampMs": ts if type(ts) is int else None,
            "sourceTime": datetime.fromtimestamp(ts / 1000, UTC).isoformat() if type(ts) is int and ts > 0 else None,
            "timezone": "Asia/Shanghai",
            "total": len(items),
            "upstreamRequestId": upstream_rid,
            "items": items,
            "skipped": skipped,
        }
        self.cache.set(cache_key, payload, ttl_seconds=15.0)
        return payload

    async def get_a_share_history(
        self,
        raw_code: str,
        *,
        interval: str = "1d",
        adjust: str = "qfq",
        start: str | None = None,
        end: str | None = None,
    ) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled(require_quotes=True)
        if interval not in ("1d", "1w", "1mo"):
            raise HithinkError(1002, "interval 仅支持 1d、1w 或 1mo", http_status=400, reason="invalid_interval")
        try:
            canonical_adjust, fuyao_adjust = normalize_adjust(adjust)
        except ValueError as exc:
            raise HithinkError(1002, "adjust 仅支持 none（不复权）、qfq（前复权）或 hfq（后复权）", http_status=400, reason="invalid_adjust") from exc
        try:
            symbol = thscode("CN", raw_code)
            end_day = date.fromisoformat(end) if end else datetime.now(UTC).date()
            start_day = date.fromisoformat(start) if start else date(end_day.year - 1, end_day.month, min(end_day.day, 28))
            if start_day > end_day or (end_day - start_day).days > 3650:
                raise HithinkError(1003, "起止日期区间无效或超过 10 年上限", http_status=400, reason="out_of_range")
        except ValueError as exc:
            raise HithinkError(1002, "股票代码或日期格式无效（YYYY-MM-DD）", http_status=400, reason="invalid_param") from exc

        cache_key = f"hist:{symbol}:{interval}:{fuyao_adjust}:{start_day}:{end_day}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached

        start_ms = _date_to_ms(start_day, end_of_day=False)
        end_ms = _date_to_ms(end_day, end_of_day=True)
        if interval == "1d":
            data, upstream_rid = await fetch_json(
                "/api/a-share/prices/historical",
                {"thscode": symbol, "interval": "1d", "start": start_ms, "end": end_ms, "adjust": fuyao_adjust},
                api_key,
                transport_override=self._override(),
                breaker=self.breaker,
            )
            raw_bars = data.get("item") if isinstance(data, dict) and isinstance(data.get("item"), list) else []
        else:
            data, upstream_rid = await fetch_json(
                "/api/a-share/prices/historical-batch",
                {"thscodes": symbol, "interval": interval, "start": start_ms, "end": end_ms, "adjust": fuyao_adjust},
                api_key,
                transport_override=self._override(),
                breaker=self.breaker,
            )
            groups = data.get("item") if isinstance(data, dict) and isinstance(data.get("item"), list) else []
            matched = [g for g in groups if isinstance(g, dict) and str(g.get("thscode") or "").upper() == symbol]
            raw_bars = matched[0].get("item") if matched else []

        bars = []
        for row in raw_bars:
            if not isinstance(row, dict) or type(row.get("date_ms")) is not int:
                continue
            bars.append({
                "date": _ms_to_shanghai_date(row["date_ms"]).isoformat(),
                "dateMs": row["date_ms"],
                "open": float(row["open_price"]) if row.get("open_price") is not None else None,
                "high": float(row["high_price"]) if row.get("high_price") is not None else None,
                "low": float(row["low_price"]) if row.get("low_price") is not None else None,
                "close": float(row["close_price"]) if row.get("close_price") is not None else None,
                "volume": float(row["volume"]) if row.get("volume") is not None else None,
                "turnover": float(row["turnover"]) if row.get("turnover") is not None else None,
            })
        payload = {
            "source": SOURCE,
            "thscode": symbol,
            "currency": "CNY",
            "timezone": "Asia/Shanghai",
            "interval": interval,
            "adjust": canonical_adjust,
            "providerAdjust": fuyao_adjust,
            "upstreamRequestId": upstream_rid,
            "items": bars,
        }
        self.cache.set(cache_key, payload, ttl_seconds=300.0)
        return payload

    async def get_corporate_actions(self, raw_code: str, *, date_from: str | None = None, date_to: str | None = None) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled()
        try:
            symbol = thscode("CN", raw_code)
            params: dict[str, object] = {"thscode": symbol}
            if date_from:
                date.fromisoformat(date_from)
                params["from"] = date_from
            if date_to:
                date.fromisoformat(date_to)
                params["to"] = date_to
            if date_from and date_to and date_from > date_to:
                raise HithinkError(1003, "from 不能晚于 to", http_status=400, reason="out_of_range")
        except ValueError as exc:
            raise HithinkError(1002, "股票代码或日期格式无效（YYYY-MM-DD）", http_status=400, reason="invalid_param") from exc
        cache_key = f"ca:{symbol}:{date_from}:{date_to}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/a-share/corporate-actions/adjustment-factors",
            params,
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        payload = {
            "source": SOURCE,
            "thscode": symbol,
            "timezone": "Asia/Shanghai",
            "upstreamRequestId": upstream_rid,
            "data": to_json_safe(data),
        }
        self.cache.set(cache_key, payload, ttl_seconds=600.0)
        return payload

    async def get_trading_calendar(self, *, start_date: str | None = None, end_date: str | None = None) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled()
        params: dict[str, object] = {}
        try:
            if start_date:
                date.fromisoformat(start_date)
                params["start_date"] = start_date
            if end_date:
                date.fromisoformat(end_date)
                params["end_date"] = end_date
            if start_date and end_date and start_date > end_date:
                raise HithinkError(1003, "start_date 不能晚于 end_date", http_status=400, reason="out_of_range")
        except ValueError as exc:
            raise HithinkError(1002, "日期格式须为 YYYY-MM-DD", http_status=400, reason="invalid_date") from exc
        cache_key = f"cal:{start_date}:{end_date}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/a-share/calendar/trading-days",
            params,
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        payload = {
            "source": SOURCE,
            "market": "CN",
            "timezone": "Asia/Shanghai",
            "upstreamRequestId": upstream_rid,
            "data": to_json_safe(data),
        }
        self.cache.set(cache_key, payload, ttl_seconds=3600.0)
        return payload

    async def get_a_share_ipo(self, *, market: str, status: str) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled()
        if not market.strip() or not status.strip():
            raise HithinkError(1001, "缺少必填参数 market 或 status", http_status=400, reason="missing_parameter")
        cache_key = f"cnipo:{market}:{status}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/a-share/ipo/calendar-list",
            {"market": market.strip(), "status": status.strip()},
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        payload = {"source": SOURCE, "upstreamRequestId": upstream_rid, "data": to_json_safe(data)}
        self.cache.set(cache_key, payload, ttl_seconds=300.0)
        return payload

    async def proxy_allowlisted(
        self,
        path: str,
        params: dict[str, object],
        *,
        ttl: float = 60.0,
    ) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled()
        clean = {k: v for k, v in params.items() if v is not None and v != ""}
        cache_key = f"px:{path}:{json.dumps(clean, sort_keys=True, ensure_ascii=False)}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            path,
            clean,
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        payload = {
            "source": SOURCE,
            "endpoint": path,
            "upstreamRequestId": upstream_rid,
            "data": to_json_safe(data),
        }
        self.cache.set(cache_key, payload, ttl_seconds=ttl)
        return payload

    async def search_tickers(
        self,
        q: str,
        *,
        exchange: str | None = None,
        asset_type: str | None = None,
        limit: int = 10,
    ) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled()
        keyword = (q or "").strip()
        if not keyword or len(keyword) > 50:
            raise HithinkError(1001 if not keyword else 1003, "检索关键词须为 1 到 50 个字符", http_status=400, reason="invalid_query")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise HithinkError(1003, "limit 须在 1 到 50 之间", http_status=400, reason="out_of_range")
        cache_key = f"search:{keyword}:{exchange or ''}:{asset_type or ''}:{limit}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/meta/tickers/search",
            {"q": keyword, "exchange": exchange, "asset_type": asset_type, "limit": limit},
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        payload = {
            "source": SOURCE,
            "query": keyword,
            "upstreamRequestId": upstream_rid,
            "items": to_json_safe(data.get("item") if isinstance(data, dict) and isinstance(data.get("item"), list) else []),
        }
        self.cache.set(cache_key, payload, ttl_seconds=300.0)
        return payload

    async def list_tickers(
        self,
        *,
        asset_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        await self.refresh_runtime()
        api_key = self._require_enabled()
        if not 1 <= limit <= 1000 or offset < 0:
            raise HithinkError(1003, "分页参数超出范围（limit: 1-1000, offset >= 0）", http_status=400, reason="out_of_range")
        cache_key = f"tlist:{asset_type or ''}:{limit}:{offset}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/meta/tickers/list",
            {"asset_type": asset_type, "limit": limit, "offset": offset},
            api_key,
            transport_override=self._override(),
            breaker=self.breaker,
        )
        payload = {
            "source": SOURCE,
            "upstreamRequestId": upstream_rid,
            "data": to_json_safe(data),
        }
        self.cache.set(cache_key, payload, ttl_seconds=1800.0)
        return payload


def _normalize_optional_thscode_params(params: dict[str, str], *, require_single: bool = False, require_multi: bool = False) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in params.items():
        if k in ("code", "thscode"):
            if v.strip():
                try:
                    out["thscode"] = thscode("CN", v)
                except ValueError as exc:
                    raise ParameterError(1002, f"无效 A 股代码：{v}", reason="invalid_code") from exc
        elif k in ("codes", "thscodes"):
            tokens = [t.strip() for t in v.split(",") if t.strip()]
            normalized = []
            for t in tokens:
                try:
                    sym = thscode("CN", t)
                except ValueError as exc:
                    raise ParameterError(1002, f"无效 A 股代码：{t}", reason="invalid_code") from exc
                if sym not in normalized:
                    normalized.append(sym)
            if normalized:
                out["thscodes"] = ",".join(normalized)
        else:
            out[k] = v
    if require_single and not out.get("thscode"):
        raise ParameterError(1001, "缺少必填参数 code（或 thscode）", reason="missing_parameter")
    if require_multi and not out.get("thscodes"):
        raise ParameterError(1001, "缺少必填参数 codes（或 thscodes）", reason="missing_parameter")
    return out


def mount_hithink(app, settings, authority, fire_web_member):
    service = HithinkService(authority.db, settings, authority)
    app.state.hithink_service = service

    def _check_expected_account(request: Request, who):
        expected = request.headers.get("x-alcor-expected-account", "").strip()
        if expected and expected != who.id:
            raise HTTPException(
                403,
                "当前登录账号与页面上下文不一致，请刷新页面",
                headers={"X-Alcor-Retire-Context": "true"},
            )

    async def admin(request: Request, *, check_origin: bool = False):
        if check_origin:
            assert_native_origin(request, settings)
        if "authorization" in request.headers:
            raise HTTPException(403, "请使用当前网页管理员会话")
        who = await fire_web_member(request)
        _check_expected_account(request, who)
        if who.role != "admin":
            raise HTTPException(403, "需要管理员权限")
        return who

    async def member(request: Request):
        who = await history_member(request, authority.db)
        _check_expected_account(request, who)
        if not await app.state.rate_limit(authority.db, "hithink-read:" + who.id, 60, window_seconds=60):
            raise HithinkError(4001, "请求过于频繁，请稍后再试", http_status=429, retry_after=60, rate_limit_kind="rate_limited")
        return who

    def _error_response(request: Request, exc: Exception):
        if isinstance(exc, ParameterError):
            return envelope_error(request, exc.http_status, exc.code, exc.message, reason=exc.reason)
        if isinstance(exc, HithinkError):
            headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
            return envelope_error(request, exc.http_status, exc.code, exc.message, reason=exc.reason, headers=headers)
        if isinstance(exc, HTTPException):
            code_map = {400: 1002, 401: 2001, 403: 2003, 404: 3001, 409: 1004, 422: 1002, 429: 4001}
            return envelope_error(
                request,
                exc.status_code,
                code_map.get(exc.status_code, 5001),
                str(exc.detail),
                headers=exc.headers,
            )
        return envelope_error(request, 500, 5001, "同花顺服务处理异常", reason="internal_error")

    # ---- Admin config, receipt, and test ----

    @app.get("/api/hithink/config")
    async def get_config(request: Request):
        try:
            who = await admin(request)
            strict_query_params(request, set())
            return envelope_ok(request, await service.read_admin_config(who))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.put("/api/hithink/config")
    async def put_config(request: Request):
        try:
            who = await admin(request, check_origin=True)
            strict_query_params(request, set())
            if not await app.state.rate_limit(authority.db, "hithink-config:" + who.id, 20, window_seconds=60):
                return envelope_error(request, 429, 4001, "配置保存过于频繁，请稍后再试", reason="rate_limited", headers={"Retry-After": "60"})
            try:
                raw = json.loads(
                    await bounded_body(request, 32768),
                    object_pairs_hook=unique,
                    parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non_finite")),
                )
            except (ValueError, UnicodeDecodeError, RecursionError) as exc:
                raise HithinkError(1002, "请求 JSON 无效", http_status=400, reason="invalid_json") from exc
            return envelope_ok(request, await service.save_admin_config(who, raw))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/config/operations/{request_id}")
    async def get_config_receipt(request_id: str, request: Request):
        try:
            who = await admin(request)
            strict_query_params(request, set())
            return envelope_ok(request, await service.read_config_receipt(who, request_id))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.post("/api/hithink/test")
    async def post_test(request: Request):
        try:
            who = await admin(request, check_origin=True)
            strict_query_params(request, set())
            if not await app.state.rate_limit(authority.db, "hithink-test:" + who.id, 12, window_seconds=60):
                return envelope_error(request, 429, 4001, "连接测试过于频繁，请稍后再试", reason="rate_limited", headers={"Retry-After": "60"})
            raw_bytes = await bounded_body(request, 8192)
            preview_key = None
            if raw_bytes.strip():
                try:
                    payload = json.loads(raw_bytes, object_pairs_hook=unique)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise HithinkError(1002, "测试参数 JSON 无效", http_status=400, reason="invalid_json") from exc
                if not isinstance(payload, dict) or set(payload) - {"apiKey"}:
                    raise HithinkError(1002, "仅支持可选 apiKey 参数", http_status=400, reason="invalid_fields")
                if payload.get("apiKey") is not None:
                    if not isinstance(payload["apiKey"], str) or len(payload["apiKey"]) > 1024:
                        raise HithinkError(1002, "apiKey 格式无效", http_status=400, reason="invalid_api_key")
                    preview_key = payload["apiKey"]
            return envelope_ok(request, await service.test_connection(who, preview_key))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    # ---- A-share financials, batch financials, indicators, valuations ----

    @app.get("/api/hithink/a-share/financials")
    async def a_share_financials(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"code", "period", "limit", "start", "end"})
            code_val = params.get("code", "").strip()
            if not code_val:
                raise ParameterError(1001, "缺少必填参数 code", reason="missing_parameter")
            period = params.get("period", "quarterly") or "quarterly"
            limit = parse_int_param(params, "limit", None, min_value=1, max_value=20)
            return envelope_ok(
                request,
                await service.get_a_share_financials(
                    code_val,
                    period=period,
                    limit=limit,
                    start=params.get("start") or None,
                    end=params.get("end") or None,
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/financials/batch")
    async def a_share_financials_batch(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"statement", "codes", "period", "limit", "start", "end"})
            statement = params.get("statement", "").strip().lower()
            if not statement:
                raise ParameterError(1001, "缺少必填参数 statement（income/balance/cashflow）", reason="missing_parameter")
            period = params.get("period", "quarterly") or "quarterly"
            limit = parse_int_param(params, "limit", None, min_value=1, max_value=20)
            return envelope_ok(
                request,
                await service.get_a_share_financials_batch(
                    statement,
                    params.get("codes", ""),
                    period=period,
                    limit=limit,
                    start=params.get("start") or None,
                    end=params.get("end") or None,
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/financials/indicators")
    async def a_share_indicators(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"code", "report"})
            if not params.get("code", "").strip() or not params.get("report", "").strip():
                raise ParameterError(1001, "缺少必填参数 code 或 report", reason="missing_parameter")
            return envelope_ok(request, await service.get_a_share_indicators(params["code"], params["report"]))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/valuations")
    async def a_share_valuations(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"codes"})
            return envelope_ok(request, await service.get_a_share_valuations(params.get("codes", "")))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    # ---- A-share snapshot, history (none/qfq/hfq), corporate actions, calendar, IPO ----

    @app.get("/api/hithink/a-share/snapshot")
    async def a_share_snapshot(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"codes"})
            return envelope_ok(request, await service.get_a_share_snapshot(params.get("codes", "")))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/history")
    async def a_share_history(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"code", "interval", "adjust", "start", "end"})
            if not params.get("code", "").strip():
                raise ParameterError(1001, "缺少必填参数 code", reason="missing_parameter")
            return envelope_ok(
                request,
                await service.get_a_share_history(
                    params["code"],
                    interval=params.get("interval", "1d") or "1d",
                    adjust=params.get("adjust", "qfq") or "qfq",
                    start=params.get("start") or None,
                    end=params.get("end") or None,
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/corporate-actions")
    async def a_share_corporate_actions(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"code", "from", "to"})
            if not params.get("code", "").strip():
                raise ParameterError(1001, "缺少必填参数 code", reason="missing_parameter")
            return envelope_ok(
                request,
                await service.get_corporate_actions(
                    params["code"],
                    date_from=params.get("from") or None,
                    date_to=params.get("to") or None,
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/calendar")
    async def a_share_calendar(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"start_date", "end_date"})
            return envelope_ok(
                request,
                await service.get_trading_calendar(
                    start_date=params.get("start_date") or None,
                    end_date=params.get("end_date") or None,
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/ipo")
    async def a_share_ipo(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"market", "status"})
            return envelope_ok(
                request,
                await service.get_a_share_ipo(
                    market=params.get("market", ""),
                    status=params.get("status", ""),
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    # ---- A-share indices & sectors (all 6 endpoints) ----

    @app.get("/api/hithink/a-share/indices/catalog")
    async def a_share_index_catalog(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"tag"})
            return envelope_ok(request, await service.proxy_allowlisted("/api/a-share-index/catalog/ths-index-list", params, ttl=600.0))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/indices/constituents")
    async def a_share_index_constituents(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"thscode"})
            if not params.get("thscode", "").strip():
                raise ParameterError(1001, "缺少必填参数 thscode", reason="missing_parameter")
            return envelope_ok(request, await service.proxy_allowlisted("/api/a-share-index/constituents/ths-stock-list", params, ttl=600.0))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/indices/by-stock")
    async def a_share_index_by_stock(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"code", "thscode", "type"})
            norm = _normalize_optional_thscode_params(params, require_single=True)
            return envelope_ok(request, await service.proxy_allowlisted("/api/a-share-index/constituents/ths-index-list-by-stock", norm, ttl=600.0))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/indices/snapshot")
    async def a_share_index_snapshot(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"thscodes", "limit", "offset"})
            if not params.get("thscodes", "").strip():
                raise ParameterError(1001, "缺少必填参数 thscodes", reason="missing_parameter")
            limit = parse_int_param(params, "limit", None, min_value=1, max_value=100)
            offset = parse_int_param(params, "offset", None, min_value=0)
            out: dict[str, object] = {"thscodes": params["thscodes"].strip()}
            if limit is not None:
                out["limit"] = limit
            if offset is not None:
                out["offset"] = offset
            return envelope_ok(request, await service.proxy_allowlisted("/api/a-share-index/prices/snapshot", out, ttl=30.0))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/indices/history")
    async def a_share_index_history(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"thscode", "thscodes", "interval", "start", "end"})
            has_single = bool(params.get("thscode", "").strip())
            has_batch = bool(params.get("thscodes", "").strip())
            if has_single == has_batch:
                raise ParameterError(1004 if has_single else 1001, "thscode 与 thscodes 须二选一", reason="parameter_conflict")
            interval = params.get("interval", "1d") or "1d"
            if interval not in ("1d", "1w", "1mo"):
                raise ParameterError(1002, "interval 仅支持 1d、1w 或 1mo", reason="invalid_interval")
            if not params.get("start") or not params.get("end"):
                raise ParameterError(1001, "缺少必填参数 start 或 end（YYYY-MM-DD）", reason="missing_parameter")
            try:
                start_day = date.fromisoformat(params["start"])
                end_day = date.fromisoformat(params["end"])
            except ValueError as exc:
                raise ParameterError(1002, "start/end 须为 YYYY-MM-DD 格式", reason="invalid_date") from exc
            if end_day < start_day or (end_day - start_day).days > 3650:
                raise ParameterError(1003, "日期范围无效或超过 10 年", reason="out_of_range")
            start_ms = _date_to_ms(start_day, end_of_day=False)
            end_ms = _date_to_ms(end_day, end_of_day=True)
            if has_single:
                return envelope_ok(
                    request,
                    await service.proxy_allowlisted(
                        "/api/a-share-index/prices/historical",
                        {"thscode": params["thscode"].strip(), "interval": interval, "start": start_ms, "end": end_ms},
                        ttl=300.0,
                    ),
                )
            return envelope_ok(
                request,
                await service.proxy_allowlisted(
                    "/api/a-share-index/prices/historical-batch",
                    {"thscodes": params["thscodes"].strip(), "interval": interval, "start": start_ms, "end": end_ms},
                    ttl=300.0,
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    # ---- A-share special data & auction (all 20 endpoints) ----

    @app.get("/api/hithink/a-share/special/{kind}")
    async def a_share_special(kind: str, request: Request):
        try:
            await member(request)
            spec = SPECIAL_DATA_ROUTES.get(kind)
            if spec is None:
                raise ParameterError(3001, f"不支持的特色数据类型：{kind}", http_status=404, reason="unknown_kind")
            path, allowed, required, ttl = spec
            params = strict_query_params(request, allowed)
            for req_key in required:
                if not params.get(req_key, "").strip():
                    raise ParameterError(1001, f"缺少必填参数 {req_key}", reason="missing_parameter")
            need_single = kind in ("hot-stock-rank-trend", "dragon-tiger-stock-institution")
            need_multi = kind in ("anomaly-analysis-stock", "auction-snapshot")
            out = _normalize_optional_thscode_params(params, require_single=need_single, require_multi=need_multi)
            if "exclude_st" in params:
                out["exclude_st"] = "true" if parse_bool_param(params, "exclude_st") else "false"
            return envelope_ok(request, await service.proxy_allowlisted(path, out, ttl=ttl))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    # ---- HK IPO (all 3 endpoints) ----

    @app.get("/api/hithink/hk-share/ipo/{kind}")
    async def hk_share_ipo(kind: str, request: Request):
        try:
            await member(request)
            spec = HK_IPO_ROUTES.get(kind)
            if spec is None:
                raise ParameterError(3001, f"不支持的港股新股查询类型：{kind}", http_status=404, reason="unknown_kind")
            path, allowed, required, ttl = spec
            params = strict_query_params(request, allowed)
            for req_key in required:
                if not params.get(req_key, "").strip():
                    raise ParameterError(1001, f"缺少必填参数 {req_key}", reason="missing_parameter")
            return envelope_ok(request, await service.proxy_allowlisted(path, params, ttl=ttl))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    # ---- News, flashes, notices, stock timeline, anomalies, topics, article (all 8 public endpoints) ----

    @app.get("/api/hithink/news/{kind}")
    async def hithink_news(kind: str, request: Request):
        try:
            await member(request)
            spec = NEWS_ROUTES.get(kind)
            if spec is None:
                raise ParameterError(3001, f"不支持的资讯查询类型：{kind}", http_status=404, reason="unknown_kind")
            path, allowed, required, ttl = spec
            params = strict_query_params(request, allowed)
            for req_key in required:
                if not params.get(req_key, "").strip():
                    raise ParameterError(1001, f"缺少必填参数 {req_key}", reason="missing_parameter")
            need_single = kind in ("notices", "stock-timeline")
            out = _normalize_optional_thscode_params(params, require_single=need_single)
            if "important_only" in params:
                out["important_only"] = "true" if parse_bool_param(params, "important_only") else "false"
            return envelope_ok(request, await service.proxy_allowlisted(path, out, ttl=ttl))
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    # ---- Meta tickers search & list ----

    @app.get("/api/hithink/tickers/search")
    async def ticker_search(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"q", "exchange", "asset_type", "limit"})
            limit = parse_int_param(params, "limit", 10, min_value=1, max_value=50) or 10
            return envelope_ok(
                request,
                await service.search_tickers(
                    params.get("q", ""),
                    exchange=params.get("exchange") or None,
                    asset_type=params.get("asset_type") or None,
                    limit=limit,
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/tickers/list")
    async def ticker_list(request: Request):
        try:
            await member(request)
            params = strict_query_params(request, {"asset_type", "limit", "offset"})
            limit = parse_int_param(params, "limit", 100, min_value=1, max_value=1000) or 100
            offset = parse_int_param(params, "offset", 0, min_value=0) or 0
            return envelope_ok(
                request,
                await service.list_tickers(
                    asset_type=params.get("asset_type") or None,
                    limit=limit,
                    offset=offset,
                ),
            )
        except (ParameterError, HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    return service
