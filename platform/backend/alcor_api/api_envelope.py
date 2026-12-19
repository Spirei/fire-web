"""Canonical API response envelope and error taxonomy aligned with OpenAPI 3.1.

Used by newly added Alcor endpoints (such as Hithink integration and curated OpenAPI docs)
without altering any legacy v1/v2 App wire contracts.

Conventions:
- Envelope: {"code": int, "message": str, "request_id": str, "data": any | None}
- Success: HTTP 200 and code == 0; business error: data is always None.
- Null semantics: missing or undisclosed upstream values remain null, never zero-filled.
- Timestamps: UTC ISO-8601 strings or explicit Unix millisecond timestamps with documented zone.
- Rate limits: HTTP 429 with code == 4001 and Retry-After header; message distinguishes
  transient throttling (rate_limited) from daily quota exhaustion (daily_limited).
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


def request_id_for(request: Request | None) -> str:
    if request is None:
        return ""
    return str(getattr(request.state, "request_id", "") or "")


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
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    rid = request_id_for(request)
    merged = {**DEFAULT_HEADERS, **({"X-Request-ID": rid} if rid else {}), **(headers or {})}
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "request_id": rid, "data": None},
        headers=merged,
    )
