"""Canonical API response envelope, strict query validation, and error taxonomy (OpenAPI 3.1).

Used by newly added Alcor endpoints (such as Hithink integration and curated OpenAPI docs)
without altering any legacy v1/v2 App wire contracts.

Conventions:
- Envelope: {"code": int, "message": str, "request_id": str, "data": any | None}
- Success: HTTP 200 and code == 0; business error: data is always None.
- Machine-readable error reasons (e.g. rate_limited vs daily_limited, key_invalid) are surfaced
  via both X-Alcor-Error-Reason header and optional "reason" field on error responses.
- Null semantics: missing or undisclosed upstream values remain null, never zero-filled.
- Timestamps: UTC ISO-8601 strings or explicit Unix millisecond timestamps with documented zone.
- Rate limits: HTTP 429 with code == 4001, Retry-After, and X-RateLimit-Kind header.
"""

from fastapi import Request
from fastapi.responses import JSONResponse

ERROR_CODES = {
    0: "success",
    1001: "missing_required_parameter",
    1002: "invalid_parameter_format",
    1003: "parameter_out_of_range",
    1004: "parameter_or_revision_conflict",
    2001: "unauthenticated",
    2003: "forbidden_or_invalid_credential",
    2004: "capability_disabled_or_unauthorized",
    3001: "symbol_or_resource_not_found",
    3002: "data_not_ready",
    3004: "unsupported_market_or_asset_type",
    4001: "rate_limited",
    5001: "internal_or_upstream_error",
    5002: "upstream_timeout",
    5003: "upstream_unavailable",
}

DEFAULT_HEADERS = {
    "Cache-Control": "private, no-store",
    "Vary": "Cookie, Authorization",
    "X-Content-Type-Options": "nosniff",
}


class ParameterError(ValueError):
    """Typed parameter validation error mapped into canonical envelope codes."""

    def __init__(self, code: int, message: str, *, http_status: int = 400, reason: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.reason = reason


def request_id_for(request: Request | None) -> str:
    if request is None:
        return ""
    return str(getattr(request.state, "request_id", "") or "")


def strict_query_params(request: Request, allowed: set[str] | frozenset[str]) -> dict[str, str]:
    """Reject unknown or duplicate query parameters per strict financial API contract."""
    keys = set(request.query_params.keys())
    unknown = sorted(keys - set(allowed))
    if unknown:
        raise ParameterError(1002, f"不支持的查询参数：{', '.join(unknown[:5])}", reason="unknown_query_param")
    result: dict[str, str] = {}
    for key in keys:
        values = request.query_params.getlist(key)
        if len(values) != 1:
            raise ParameterError(1002, f"查询参数不允许重复：{key}", reason="duplicate_query_param")
        result[key] = values[0]
    return result


def parse_int_param(
    params: dict[str, str],
    name: str,
    default: int | None = None,
    *,
    required: bool = False,
    min_value: int | None = None,
    max_value: int | None = None,
) -> int | None:
    raw = params.get(name)
    if raw is None or raw == "":
        if required:
            raise ParameterError(1001, f"缺少必填参数 {name}", reason="missing_parameter")
        return default
    if not raw.lstrip("-").isdigit() or (raw.startswith("-") and len(raw) == 1):
        raise ParameterError(1002, f"参数 {name} 须为整数", reason="invalid_integer")
    value = int(raw)
    if (min_value is not None and value < min_value) or (max_value is not None and value > max_value):
        raise ParameterError(1003, f"参数 {name} 超出允许范围", reason="out_of_range")
    return value


def parse_bool_param(params: dict[str, str], name: str, default: bool | None = None) -> bool | None:
    raw = params.get(name)
    if raw is None or raw == "":
        return default
    lowered = raw.strip().lower()
    if lowered in ("true", "1"):
        return True
    if lowered in ("false", "0"):
        return False
    raise ParameterError(1002, f"参数 {name} 须为 true 或 false", reason="invalid_boolean")


def envelope_ok(
    request: Request | None,
    data,
    *,
    message: str = "success",
    status_code: int = 200,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    rid = request_id_for(request)
    merged = {**DEFAULT_HEADERS, **({"X-Request-ID": rid} if rid else {}), **(headers or {})}
    return JSONResponse(
        status_code=status_code,
        content={"code": 0, "message": message, "request_id": rid, "data": data},
        headers=merged,
    )


def envelope_error(
    request: Request | None,
    status_code: int,
    code: int,
    message: str,
    *,
    reason: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    rid = request_id_for(request)
    extra: dict[str, str] = {}
    if reason:
        extra["X-Alcor-Error-Reason"] = reason
    if code == 4001 and reason:
        extra["X-RateLimit-Kind"] = reason
    merged = {**DEFAULT_HEADERS, **({"X-Request-ID": rid} if rid else {}), **extra, **(headers or {})}
    body = {"code": code, "message": message, "request_id": rid, "data": None}
    if reason:
        body["reason"] = reason
    return JSONResponse(status_code=status_code, content=body, headers=merged)
