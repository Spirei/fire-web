"""Hithink (Fuyao / 同花顺金融数据) settings, connection test, and A-share data APIs.

All endpoints return the canonical {code, message, request_id, data} envelope.
Admin configuration seals the API Key in PostgreSQL via PrivateRuntimeSettings (Fernet)
and never echoes plaintext credentials.
"""

import asyncio
import copy
import json
import time
from dataclasses import asdict
from datetime import UTC, date, datetime
from hashlib import sha256
from ipaddress import ip_address
from uuid import UUID, uuid5

from fastapi import HTTPException, Request

from .api_envelope import envelope_error, envelope_ok
from .dividend_sources import Target
from .fx_provider_parser import unique
from .fx_provider_transport import resolve
from .legacy_history_bars import history_member
from .legacy_identity import assert_native_origin
from .market_authority import Authority, Policy
from .market_hithink import (
    ADJUST_TO_FUYAO,
    BASE_URL,
    HOST,
    SOURCE,
    VERSION,
    HithinkError,
    fetch_a_share_financials,
    fetch_json,
    thscode,
)
from .market_worker import Bound
from .private_runtime_settings import PrivateRuntimeSettings, load_runtime_on_connection
from .profile_http import bounded_body
from .security import lock_mutation_identity, lock_read_identity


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
        self.cache = _BoundedTTLCache(max_entries=256)
        self.last_test: dict[str, dict] = {}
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
            "lastTest": self.last_test.get(who.id),
            "capabilities": {
                "aShareFinancials": enabled and enable_financials and api_key_set,
                "aShareQuotes": enabled and enable_quotes and api_key_set,
                "aShareHistory": enabled and enable_quotes and api_key_set,
                "tickerSearch": enabled and api_key_set,
            },
        }

    def _policy_id(self, owner_id: str) -> str:
        return "quotes-hithink-" + sha256(owner_id.encode()).hexdigest()[:20]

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
            raise HithinkError(1002, "配置字段无效", http_status=400)
        try:
            rid = UUID(str(raw["requestId"]))
        except (ValueError, TypeError, KeyError) as exc:
            raise HithinkError(1001, "缺少或无效的 requestId（须为 UUID）", http_status=400) from exc
        expected = raw.get("expectedRevision")
        if type(expected) is not int or expected < 0:
            raise HithinkError(1002, "expectedRevision 须为非负整数", http_status=400)

        enabled = raw.get("enabled")
        enable_financials = raw.get("enableFinancials", True)
        enable_quotes = raw.get("enableQuotes", True)
        if not all(type(v) is bool for v in (enabled, enable_financials, enable_quotes)):
            raise HithinkError(1002, "启用开关须为布尔值", http_status=400)

        action = raw.get("apiKeyAction", "keep")
        if action not in ("keep", "set", "clear"):
            raise HithinkError(1002, "apiKeyAction 仅支持 keep、set 或 clear", http_status=400)
        api_key_value = raw.get("apiKey", "")
        if action == "set":
            if not isinstance(api_key_value, str) or not api_key_value.strip():
                raise HithinkError(1001, "请填写同花顺 API Key", http_status=400)
            api_key_value = api_key_value.strip()
            if len(api_key_value.encode("utf-8")) > 1024 or any(ord(c) < 32 or ord(c) == 127 for c in api_key_value):
                raise HithinkError(1002, "API Key 包含非法字符或过长", http_status=400)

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
                raise HithinkError(code, str(exc.detail), http_status=exc.status_code) from exc

            has_key = saved.get("secretState", {}).get("hithinkApiKey") == "configured"
            if enabled and enable_quotes and has_key:
                _, quote_warning = await self._sync_quote_source(conn, who, rid, True)

        await self.refresh_runtime()
        self.cache.clear()
        config = await self.read_admin_config(who)
        return {**config, "requestId": str(rid), "warning": quote_warning}

    async def test_connection(self, who, raw_api_key: str | None = None) -> dict:
        await self.refresh_runtime()
        api_key = (raw_api_key or "").strip() or self._active_api_key()
        if not api_key:
            raise HithinkError(2001, "请先填写或保存同花顺 API Key 再测试连接", http_status=400)
        started = time.perf_counter()
        tested_at = datetime.now(UTC).isoformat()
        try:
            data, upstream_rid = await fetch_json(
                "/api/a-share/prices/snapshot",
                {"thscodes": "600519.SH"},
                api_key,
                timeout=12.0,
                transport_override=self._override(),
            )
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
            elapsed_ms = round((time.perf_counter() - started) * 1000)
            result = {
                "ok": False,
                "state": "rate_limited" if exc.code == 4001 else "unavailable",
                "code": exc.code,
                "thscode": "600519.SH",
                "price": None,
                "sourceTime": None,
                "elapsedMs": elapsed_ms,
                "upstreamRequestId": exc.upstream_request_id,
                "testedAt": tested_at,
                "message": exc.message,
            }
        if not raw_api_key:
            self.last_test[who.id] = result
        return result

    async def get_a_share_financials(self, raw_code: str, *, period: str = "quarterly", limit: int = 8) -> dict:
        await self.refresh_runtime()
        api_key = self._active_api_key()
        if not getattr(self.settings, "hithink_enabled", False) or not api_key:
            raise HithinkError(
                2004,
                "A 股财务数据需在「设置 → 股票设置 → 同花顺金融数据」配置并启用 API Key",
                http_status=503,
            )
        if not getattr(self.settings, "hithink_enable_financials", True):
            raise HithinkError(2004, "站点尚未开启同花顺 A 股财务数据能力", http_status=503)
        try:
            symbol = thscode("CN", raw_code)
        except ValueError as exc:
            raise HithinkError(1002, "A 股代码格式无效（需 6 位数字代码）", http_status=400) from exc

        cache_key = f"fin:{symbol}:{period}:{limit}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        result = await fetch_a_share_financials(
            raw_code,
            api_key,
            period=period,
            limit=limit,
            transport_override=self._override(),
        )
        self.cache.set(cache_key, result, ttl_seconds=600.0)
        return result

    async def get_a_share_snapshot(self, raw_codes: str) -> dict:
        await self.refresh_runtime()
        api_key = self._active_api_key()
        if not getattr(self.settings, "hithink_enabled", False) or not api_key:
            raise HithinkError(2004, "同花顺金融数据尚未配置或启用", http_status=503)
        if not getattr(self.settings, "hithink_enable_quotes", True):
            raise HithinkError(2004, "站点尚未开启同花顺 A 股行情能力", http_status=503)
        tokens = [t.strip() for t in (raw_codes or "").split(",") if t.strip()]
        if not tokens:
            raise HithinkError(1001, "缺少必填参数 codes", http_status=400)
        if len(tokens) > 20:
            raise HithinkError(1003, "单次最多查询 20 只 A 股", http_status=400)
        normalized = []
        for token in tokens:
            try:
                code_str = thscode("CN", token)
            except ValueError as exc:
                raise HithinkError(1002, f"无效 A 股代码：{token}", http_status=400) from exc
            if code_str not in normalized:
                normalized.append(code_str)
        cache_key = "snap:" + ",".join(normalized)
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/a-share/prices/snapshot",
            {"thscodes": ",".join(normalized)},
            api_key,
            transport_override=self._override(),
        )
        ts = data.get("timestamp")
        items = []
        for row in data.get("item") or []:
            if not isinstance(row, dict):
                continue
            items.append({
                "thscode": row.get("thscode"),
                "ticker": row.get("ticker"),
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
            })
        payload = {
            "source": SOURCE,
            "timestampMs": ts if type(ts) is int else None,
            "sourceTime": datetime.fromtimestamp(ts / 1000, UTC).isoformat() if type(ts) is int and ts > 0 else None,
            "timezone": "Asia/Shanghai",
            "upstreamRequestId": upstream_rid,
            "items": items,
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
        api_key = self._active_api_key()
        if not getattr(self.settings, "hithink_enabled", False) or not api_key:
            raise HithinkError(2004, "同花顺金融数据尚未配置或启用", http_status=503)
        if not getattr(self.settings, "hithink_enable_quotes", True):
            raise HithinkError(2004, "站点尚未开启同花顺 A 股行情能力", http_status=503)
        if interval not in ("1d", "1w", "1mo"):
            raise HithinkError(1002, "interval 仅支持 1d、1w 或 1mo", http_status=400)
        if adjust not in ("none", "qfq", "hfq", "forward", "backward"):
            raise HithinkError(1002, "adjust 仅支持 none、qfq 或 hfq", http_status=400)
        fuyao_adjust = ADJUST_TO_FUYAO.get(adjust, adjust)
        try:
            symbol = thscode("CN", raw_code)
            end_day = date.fromisoformat(end) if end else datetime.now(UTC).date()
            start_day = date.fromisoformat(start) if start else date(end_day.year - 1, end_day.month, min(end_day.day, 28))
            if start_day > end_day or (end_day - start_day).days > 3650:
                raise HithinkError(1003, "起止日期区间无效或超过 10 年上限", http_status=400)
        except ValueError as exc:
            raise HithinkError(1002, "股票代码或日期格式无效（YYYY-MM-DD）", http_status=400) from exc

        cache_key = f"hist:{symbol}:{interval}:{fuyao_adjust}:{start_day}:{end_day}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached

        from .market_hithink import _date_to_ms, _ms_to_shanghai_date

        start_ms = _date_to_ms(start_day, end_of_day=False)
        end_ms = _date_to_ms(end_day, end_of_day=True)
        if interval == "1d":
            data, upstream_rid = await fetch_json(
                "/api/a-share/prices/historical",
                {"thscode": symbol, "interval": "1d", "start": start_ms, "end": end_ms, "adjust": fuyao_adjust},
                api_key,
                transport_override=self._override(),
            )
            raw_bars = data.get("item") or []
        else:
            data, upstream_rid = await fetch_json(
                "/api/a-share/prices/historical-batch",
                {"thscodes": symbol, "interval": interval, "start": start_ms, "end": end_ms, "adjust": fuyao_adjust},
                api_key,
                transport_override=self._override(),
            )
            groups = data.get("item") or []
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
            "adjust": adjust,
            "upstreamRequestId": upstream_rid,
            "items": bars,
        }
        self.cache.set(cache_key, payload, ttl_seconds=300.0)
        return payload

    async def search_tickers(self, q: str, *, asset_type: str | None = None, limit: int = 10) -> dict:
        await self.refresh_runtime()
        api_key = self._active_api_key()
        if not getattr(self.settings, "hithink_enabled", False) or not api_key:
            raise HithinkError(2004, "同花顺金融数据尚未配置或启用", http_status=503)
        keyword = (q or "").strip()
        if not keyword or len(keyword) > 50:
            raise HithinkError(1001 if not keyword else 1003, "检索关键词须为 1 到 50 个字符", http_status=400)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise HithinkError(1003, "limit 须在 1 到 50 之间", http_status=400)
        cache_key = f"search:{keyword}:{asset_type or ''}:{limit}"
        cached = self.cache.get(cache_key)
        if cached is not None:
            return cached
        data, upstream_rid = await fetch_json(
            "/api/meta/tickers/search",
            {"q": keyword, "asset_type": asset_type, "limit": limit},
            api_key,
            transport_override=self._override(),
        )
        payload = {
            "source": SOURCE,
            "query": keyword,
            "upstreamRequestId": upstream_rid,
            "items": data.get("item") if isinstance(data, dict) and isinstance(data.get("item"), list) else [],
        }
        self.cache.set(cache_key, payload, ttl_seconds=300.0)
        return payload


def mount_hithink(app, settings, authority, fire_web_member):
    service = HithinkService(authority.db, settings, authority)
    app.state.hithink_service = service

    async def admin(request: Request, *, check_origin: bool = False):
        if check_origin:
            assert_native_origin(request, settings)
        if "authorization" in request.headers:
            raise HTTPException(403, "请使用当前网页管理员会话")
        who = await fire_web_member(request)
        if who.role != "admin":
            raise HTTPException(403, "需要管理员权限")
        return who

    def _error_response(request: Request, exc: Exception):
        if isinstance(exc, HithinkError):
            headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
            return envelope_error(request, exc.http_status, exc.code, exc.message, headers=headers)
        if isinstance(exc, HTTPException):
            code_map = {400: 1002, 401: 2001, 403: 2003, 404: 3001, 409: 1004, 422: 1002, 429: 4001}
            return envelope_error(
                request,
                exc.status_code,
                code_map.get(exc.status_code, 5001),
                str(exc.detail),
                headers=exc.headers,
            )
        return envelope_error(request, 500, 5001, "同花顺服务处理异常")

    @app.get("/api/hithink/config")
    async def get_config(request: Request):
        try:
            who = await admin(request)
            return envelope_ok(request, await service.read_admin_config(who))
        except (HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.put("/api/hithink/config")
    async def put_config(request: Request):
        try:
            who = await admin(request, check_origin=True)
            if not await app.state.rate_limit(authority.db, "hithink-config:" + who.id, 20, window_seconds=60):
                return envelope_error(request, 429, 4001, "配置保存过于频繁，请稍后再试", headers={"Retry-After": "60"})
            try:
                raw = json.loads(
                    await bounded_body(request, 32768),
                    object_pairs_hook=unique,
                    parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non_finite")),
                )
            except (ValueError, UnicodeDecodeError, RecursionError) as exc:
                raise HithinkError(1002, "请求 JSON 无效", http_status=400) from exc
            return envelope_ok(request, await service.save_admin_config(who, raw))
        except (HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.post("/api/hithink/test")
    async def post_test(request: Request):
        try:
            who = await admin(request, check_origin=True)
            if not await app.state.rate_limit(authority.db, "hithink-test:" + who.id, 12, window_seconds=60):
                return envelope_error(request, 429, 4001, "连接测试过于频繁，请稍后再试", headers={"Retry-After": "60"})
            raw_bytes = await bounded_body(request, 8192)
            preview_key = None
            if raw_bytes.strip():
                try:
                    payload = json.loads(raw_bytes, object_pairs_hook=unique)
                except (ValueError, UnicodeDecodeError) as exc:
                    raise HithinkError(1002, "测试参数 JSON 无效", http_status=400) from exc
                if not isinstance(payload, dict) or set(payload) - {"apiKey"}:
                    raise HithinkError(1002, "仅支持可选 apiKey 参数", http_status=400)
                if payload.get("apiKey") is not None:
                    if not isinstance(payload["apiKey"], str) or len(payload["apiKey"]) > 1024:
                        raise HithinkError(1002, "apiKey 格式无效", http_status=400)
                    preview_key = payload["apiKey"]
            return envelope_ok(request, await service.test_connection(who, preview_key))
        except (HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/financials")
    async def a_share_financials(request: Request, code: str = "", period: str = "quarterly", limit: int = 8):
        try:
            who = await history_member(request, authority.db)
            if not await app.state.rate_limit(authority.db, "hithink-read:" + who.id, 60, window_seconds=60):
                return envelope_error(request, 429, 4001, "请求过于频繁，请稍后再试", headers={"Retry-After": "60"})
            if not code.strip():
                raise HithinkError(1001, "缺少必填参数 code", http_status=400)
            return envelope_ok(request, await service.get_a_share_financials(code, period=period, limit=limit))
        except (HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/snapshot")
    async def a_share_snapshot(request: Request, codes: str = ""):
        try:
            who = await history_member(request, authority.db)
            if not await app.state.rate_limit(authority.db, "hithink-read:" + who.id, 60, window_seconds=60):
                return envelope_error(request, 429, 4001, "请求过于频繁，请稍后再试", headers={"Retry-After": "60"})
            return envelope_ok(request, await service.get_a_share_snapshot(codes))
        except (HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/a-share/history")
    async def a_share_history(
        request: Request,
        code: str = "",
        interval: str = "1d",
        adjust: str = "qfq",
        start: str | None = None,
        end: str | None = None,
    ):
        try:
            who = await history_member(request, authority.db)
            if not await app.state.rate_limit(authority.db, "hithink-read:" + who.id, 60, window_seconds=60):
                return envelope_error(request, 429, 4001, "请求过于频繁，请稍后再试", headers={"Retry-After": "60"})
            if not code.strip():
                raise HithinkError(1001, "缺少必填参数 code", http_status=400)
            return envelope_ok(
                request,
                await service.get_a_share_history(code, interval=interval, adjust=adjust, start=start, end=end),
            )
        except (HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    @app.get("/api/hithink/tickers/search")
    async def ticker_search(request: Request, q: str = "", asset_type: str | None = None, limit: int = 10):
        try:
            who = await history_member(request, authority.db)
            if not await app.state.rate_limit(authority.db, "hithink-read:" + who.id, 60, window_seconds=60):
                return envelope_error(request, 429, 4001, "请求过于频繁，请稍后再试", headers={"Retry-After": "60"})
            return envelope_ok(request, await service.search_tickers(q, asset_type=asset_type, limit=limit))
        except (HithinkError, HTTPException) as exc:
            return _error_response(request, exc)

    return service
