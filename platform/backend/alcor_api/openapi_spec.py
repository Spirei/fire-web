"""Dynamic + curated OpenAPI 3.1.0 specification and llms.txt / llms-full.txt contracts for Alcor API.

Aligned with structured financial API conventions:
- Standard response envelope {code, message, request_id, data} (plus optional reason on errors)
- Explicit error code taxonomy & HTTP 429 / Retry-After / X-RateLimit-Kind semantics
- Null-never-zero disclosure semantics & explicit timezone/timestamp contracts
- Full A-share adjustment support (none / qfq / hfq) & circuit-breaker fallback guarantees
- Dynamic projection of all mounted platform /api/* routes (keeping existing App v1/v2 untouched)
"""

from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.routing import APIRoute

from . import __version__
from .api_envelope import ERROR_CODES
from .hithink_api import HK_IPO_ROUTES, NEWS_ROUTES, SPECIAL_DATA_ROUTES

CURATED_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}


def _tag_for_path(path: str) -> str:
    if path.startswith("/api/docs/") or path.endswith("/openapi.json"):
        return "Documentation"
    if path.startswith("/api/hithink/"):
        return "Hithink"
    if path.startswith("/api/financials") or "/financial-statements" in path or "/earnings" in path:
        return "Financials"
    if any(k in path for k in ("/auth/", "/passkeys", "/totp", "/session", "/users", "/profile")):
        return "Discovery & Auth"
    if any(k in path for k in ("/market", "/quotes", "/kline", "/indices", "/charts", "/rates", "/stock-detail")):
        return "Market Data"
    if any(k in path for k in ("/account-assets", "/records", "/orders", "/brokers", "/cash", "/portfolio", "/watch-groups", "/simple-ledger", "/funds")):
        return "Portfolio & Ledger"
    if any(k in path for k in ("/feed", "/celebs", "/news")):
        return "Feed & News"
    if any(k in path for k in ("/settings", "/admin/", "/backups", "/system")):
        return "Settings & Admin"
    return "Platform"


def _curated_paths() -> dict:
    return {
        "/api/docs/openapi.json": {
            "get": {
                "tags": ["Documentation"],
                "summary": "获取 Alcor 完整 OpenAPI 3.1.0 契约文档",
                "responses": {"200": {"description": "OpenAPI 3.1.0 JSON"}},
            }
        },
        "/api/v2/openapi.json": {
            "get": {
                "tags": ["Documentation"],
                "summary": "获取 Alcor App v2 OpenAPI 3.1.0 契约文档",
                "responses": {"200": {"description": "OpenAPI 3.1.0 JSON"}},
            }
        },
        "/api/docs/llms.txt": {
            "get": {
                "tags": ["Documentation"],
                "summary": "获取面向 AI 助手的精简 API 索引（llms.txt）",
                "responses": {"200": {"description": "text/plain; charset=utf-8"}},
            }
        },
        "/api/docs/llms-full.txt": {
            "get": {
                "tags": ["Documentation"],
                "summary": "获取面向 AI 助手的完整 API 契约与规范全文（llms-full.txt）",
                "responses": {"200": {"description": "text/plain; charset=utf-8"}},
            }
        },
        "/api/financials": {
            "get": {
                "tags": ["Financials"],
                "summary": "读取个股财务数据（美股 SEC / A 股同花顺金融数据，支持熔断降级缓存）",
                "parameters": [
                    {"name": "market", "in": "query", "required": True, "schema": {"type": "string", "enum": ["US", "CN"]}},
                    {"name": "code", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "period", "in": "query", "required": False, "schema": {"type": "string", "enum": ["quarterly", "annual"], "default": "quarterly"}},
                ],
                "responses": {"200": {"description": "标准化财务指标、五类财务能力指标与估值快照"}},
            }
        },
        "/api/hithink/config": {
            "get": {
                "tags": ["Hithink"],
                "summary": "读取同花顺金融数据配置、熔断健康状态与兜底策略（不回显明文 API Key）",
                "security": [{"SessionCookie": []}],
                "responses": {"200": {"description": "配置与健康状态", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            },
            "put": {
                "tags": ["Hithink"],
                "summary": "保存/替换/清除同花顺 API Key 与能力开关（加密持久化，UUID 幂等 + CAS + 账号核对）",
                "security": [{"SessionCookie": []}],
                "responses": {"200": {"description": "更新后的配置状态", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            },
        },
        "/api/hithink/config/operations/{request_id}": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询同花顺配置写入操作的幂等回执",
                "security": [{"SessionCookie": []}],
                "parameters": [{"name": "request_id", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}],
                "responses": {"200": {"description": "原操作回执", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/test": {
            "post": {
                "tags": ["Hithink"],
                "summary": "测试同花顺金融数据连通性（探测 600519.SH 快照，测试通过即解除熔断）",
                "security": [{"SessionCookie": []}],
                "responses": {"200": {"description": "测试结果与耗时", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/financials": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询单只 A 股三表、五类财务指标与估值（limit 与 start/end 互斥，冲突返回 1004；支持熔断期降级缓存）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "code", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "period", "in": "query", "required": False, "schema": {"type": "string", "enum": ["quarterly", "annual"], "default": "quarterly"}},
                    {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1, "maximum": 20}},
                    {"name": "start", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                    {"name": "end", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                ],
                "responses": {"200": {"description": "A 股财务与估值", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/financials/batch": {
            "get": {
                "tags": ["Hithink"],
                "summary": "批量查询多只 A 股利润表/资产负债表/现金流量表（最多 10 只，保留合法空组）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "statement", "in": "query", "required": True, "schema": {"type": "string", "enum": ["income", "balance", "cashflow"]}},
                    {"name": "codes", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "period", "in": "query", "required": False, "schema": {"type": "string", "enum": ["quarterly", "annual"], "default": "quarterly"}},
                    {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1, "maximum": 20}},
                    {"name": "start", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                    {"name": "end", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                ],
                "responses": {"200": {"description": "批量财报结果", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/financials/indicators": {
            "get": {
                "tags": ["Hithink"],
                "summary": "按报告期查询单只 A 股五类财务能力指标（成长/盈利/偿债/营运/现金流）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "code", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "report", "in": "query", "required": True, "schema": {"type": "string", "pattern": "^\\d{4}-[1-4]$"}},
                ],
                "responses": {"200": {"description": "五类财务指标", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/valuations": {
            "get": {
                "tags": ["Hithink"],
                "summary": "批量查询 A 股最新估值快照（PE TTM/MRQ、PB MRQ、PS TTM、PCF TTM，最多 50 只）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [{"name": "codes", "in": "query", "required": True, "schema": {"type": "string"}}],
                "responses": {"200": {"description": "估值快照列表", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/snapshot": {
            "get": {
                "tags": ["Hithink"],
                "summary": "批量查询 A 股实时行情快照（最多 20 只，自动补全中文名并保留局部空组）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [{"name": "codes", "in": "query", "required": True, "schema": {"type": "string"}}],
                "responses": {"200": {"description": "A 股快照列表", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/history": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询 A 股历史 K 线（支持 1d/1w/1mo，完整支持不复权 none、前复权 qfq、后复权 hfq）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "code", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "interval", "in": "query", "required": False, "schema": {"type": "string", "enum": ["1d", "1w", "1mo"], "default": "1d"}},
                    {"name": "adjust", "in": "query", "required": False, "schema": {"type": "string", "enum": ["none", "qfq", "hfq"], "default": "qfq"}},
                    {"name": "start", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                    {"name": "end", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                ],
                "responses": {"200": {"description": "A 股历史 K 线", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/corporate-actions": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询 A 股除权除息与复权因子事件流（分红/送股/配股）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "code", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "from", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                    {"name": "to", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                ],
                "responses": {"200": {"description": "除复权数据", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/calendar": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询 A 股交易日历",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "start_date", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                    {"name": "end_date", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                ],
                "responses": {"200": {"description": "交易日列表", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/ipo": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询 A 股新股发行与申购日历",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "market", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "status", "in": "query", "required": True, "schema": {"type": "string"}},
                ],
                "responses": {"200": {"description": "A 股新股日历", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}}}},
            }
        },
        "/api/hithink/a-share/indices/catalog": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询同花顺指数与板块目录",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [{"name": "tag", "in": "query", "required": False, "schema": {"type": "string"}}],
                "responses": {"200": {"description": "指数目录"}},
            }
        },
        "/api/hithink/a-share/indices/constituents": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询指定指数或概念板块成分股",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [{"name": "thscode", "in": "query", "required": True, "schema": {"type": "string"}}],
                "responses": {"200": {"description": "成分股列表"}},
            }
        },
        "/api/hithink/a-share/indices/by-stock": {
            "get": {
                "tags": ["Hithink"],
                "summary": "按 A 股代码反查所属同花顺行业与概念板块",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "code", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "type", "in": "query", "required": False, "schema": {"type": "string"}},
                ],
                "responses": {"200": {"description": "所属板块列表"}},
            }
        },
        "/api/hithink/a-share/indices/snapshot": {
            "get": {
                "tags": ["Hithink"],
                "summary": "批量查询 A 股指数行情快照",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [{"name": "thscodes", "in": "query", "required": True, "schema": {"type": "string"}}],
                "responses": {"200": {"description": "指数快照"}},
            }
        },
        "/api/hithink/a-share/indices/history": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询单只或批量 A 股指数历史 K 线（thscode 与 thscodes 互斥）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "thscode", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "thscodes", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "interval", "in": "query", "required": False, "schema": {"type": "string", "enum": ["1d", "1w", "1mo"], "default": "1d"}},
                    {"name": "start", "in": "query", "required": True, "schema": {"type": "string", "format": "date"}},
                    {"name": "end", "in": "query", "required": True, "schema": {"type": "string", "format": "date"}},
                ],
                "responses": {"200": {"description": "指数历史 K 线"}},
            }
        },
        "/api/hithink/a-share/special/{kind}": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询 A 股特色数据（热榜/涨跌停/连板/龙虎榜/营业部/异动监控/集合竞价共 20 项）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "kind", "in": "path", "required": True, "schema": {"type": "string", "enum": sorted(SPECIAL_DATA_ROUTES)}},
                ],
                "responses": {"200": {"description": "特色数据"}},
            }
        },
        "/api/hithink/hk-share/ipo/{kind}": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询港股新股（递表 applications / 认购日历 calendar / 发行详情 detail）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "kind", "in": "path", "required": True, "schema": {"type": "string", "enum": sorted(HK_IPO_ROUTES)}},
                ],
                "responses": {"200": {"description": "港股新股数据"}},
            }
        },
        "/api/hithink/news/{kind}": {
            "get": {
                "tags": ["Hithink"],
                "summary": "查询同花顺公开资讯（快讯/个股公告与解读/分时新闻/异动解读/热门专题/正文共 8 项）",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "kind", "in": "path", "required": True, "schema": {"type": "string", "enum": sorted(NEWS_ROUTES)}},
                ],
                "responses": {"200": {"description": "资讯数据"}},
            }
        },
        "/api/hithink/tickers/search": {
            "get": {
                "tags": ["Hithink"],
                "summary": "检索 A 股 / 基金 / 衍生品标的代码与名称",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "q", "in": "query", "required": True, "schema": {"type": "string"}},
                    {"name": "exchange", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "asset_type", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}},
                ],
                "responses": {"200": {"description": "标的检索结果"}},
            }
        },
        "/api/hithink/tickers/list": {
            "get": {
                "tags": ["Hithink"],
                "summary": "分页获取证券、基金、期货与期权代码表",
                "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                "parameters": [
                    {"name": "asset_type", "in": "query", "required": False, "schema": {"type": "string"}},
                    {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}},
                    {"name": "offset", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 0, "default": 0}},
                ],
                "responses": {"200": {"description": "代码表"}},
            }
        },
    }


def _collect_mounted_paths(app) -> dict:
    paths = _curated_paths()
    if app is None:
        return paths
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        path = route.path
        if not path.startswith("/api/") or "{path:path}" in path:
            continue
        methods = sorted(m.lower() for m in (route.methods or set()) if m in {"GET", "POST", "PUT", "PATCH", "DELETE"})
        if not methods:
            continue
        entry = paths.setdefault(path, {})
        for method in methods:
            if method in entry:
                continue
            tag = _tag_for_path(path)
            entry[method] = {
                "tags": [tag],
                "summary": route.summary or route.name.replace("_", " "),
                "responses": {
                    "200": {
                        "description": "OK",
                        **(
                            {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/V2Envelope"}}}}
                            if path.startswith(("/api/v1/", "/api/v2/"))
                            else {}
                        ),
                    }
                },
            }
    return dict(sorted(paths.items()))


def build_openapi_document(app=None, settings=None) -> dict:
    origin = getattr(settings, "public_origin", None) if settings is not None else None
    paths = _collect_mounted_paths(app)
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Alcor 投资记实 API",
            "version": __version__,
            "description": (
                "Alcor 服务端统一金融与投资账本 API（Web 与 iOS App 共用）。\n\n"
                "通用约定：\n"
                "- 新规范端点（`/api/hithink/*`）统一返回 `{code, message, request_id, data}`，`code == 0` 表示成功，错误时 `data` 为 `null` 并可附带机读 `reason`。\n"
                "- 既有 `/api/v1/*`、`/api/v2/*`、`/api/app/*` 完整保持原有 App 线缆契约；所有响应均携带 `X-Request-ID`。\n"
                "- 缺失或上游未披露字段保持 `null` 或省略，绝不自动补零。\n"
                "- 时间戳采用带时区偏移的 UTC ISO-8601 字符串，或明确标注时区的毫秒 Unix 时间戳（A 股按 `Asia/Shanghai` 解释）。\n"
                "- 触发限流返回 HTTP 429、`Retry-After` 与 `X-RateLimit-Kind`（区分 `rate_limited` 退避重试与 `daily_limited` 明日再试）。\n"
                "- 写操作采用客户端 UUID `requestId` 幂等回执、`revision` 乐观锁（CAS）与 `X-Alcor-Expected-Account` 账号防串台核对。\n"
                "- 同花顺 API Key 失效或限流时自动触发熔断冷却：A 股行情与 K 线自动回退富途/腾讯/东方财富/Yahoo，A 股财报优先降级展示 7 天内已核实缓存并标注 `stale: true`。"
            ),
        },
        **({"servers": [{"url": origin}]} if origin else {}),
        "tags": [
            {"name": "Discovery & Auth", "description": "同源版本发现、原生登录与授权管理（v1/v2）"},
            {"name": "Market Data", "description": "多源行情、历史 K 线与行情源检测（Web/App 共用）"},
            {"name": "Financials", "description": "美股（SEC）与 A 股（同花顺金融数据）财务报表、指标与估值"},
            {"name": "Hithink", "description": "同花顺金融数据（扶摇 API）配置、熔断兜底与 A 股/指数/资讯/港股新股全量规范接口"},
            {"name": "Portfolio & Ledger", "description": "持仓快照、资产总览、订单与资金账本（v2）"},
            {"name": "Feed & News", "description": "动态流与资讯"},
            {"name": "Settings & Admin", "description": "站点管理与配置"},
            {"name": "Documentation", "description": "机器可读 OpenAPI 3.1 契约与 LLM 索引"},
            {"name": "Platform", "description": "其他平台接口"},
        ],
        "components": {
            "securitySchemes": {
                "BearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "App v2 访问令牌（Authorization: Bearer fat_...）",
                },
                "SessionCookie": {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": "alcor_session",
                    "description": "Web 登录会话 Cookie（写操作需同源 Origin 校验）",
                },
            },
            "schemas": {
                "ApiEnvelope": {
                    "type": "object",
                    "required": ["code", "message", "request_id", "data"],
                    "properties": {
                        "code": {"type": "integer", "description": "业务状态码，0 表示成功"},
                        "message": {"type": "string", "description": "人类可读状态或错误说明"},
                        "request_id": {"type": "string", "description": "服务端请求追踪 ID，与 X-Request-ID 一致"},
                        "reason": {"type": "string", "description": "错误时的机读分类（如 rate_limited / daily_limited / key_invalid）"},
                        "data": {"description": "成功时承载业务对象，错误时为 null"},
                    },
                },
                "V2Envelope": {
                    "type": "object",
                    "required": ["code", "message"],
                    "properties": {
                        "code": {"type": "integer", "description": "App v2 业务码"},
                        "message": {"type": "string"},
                        "data": {"description": "业务载荷"},
                    },
                },
                "ErrorCodeCatalog": {
                    "type": "object",
                    "description": "规范错误码分类（适用于 /api/hithink/* 等新规范端点）",
                    "example": {str(k): v for k, v in ERROR_CODES.items()},
                },
            },
        },
        "paths": paths,
    }


def build_llms_txt() -> str:
    return "\n".join([
        f"# Alcor 投资记实 API 文档索引 (v{__version__})",
        "",
        "> 单地址接入的个人投资记实与多源行情平台 API。Web 与 App 共用服务端业务模型与缓存。",
        "> OpenAPI 3.1.0 完整契约：`/api/docs/openapi.json`、`/api/v2/openapi.json`。",
        "> 完整文本契约：`/api/docs/llms-full.txt`。",
        "",
        "## 通用契约",
        "- 新规范接口信封：`{\"code\": 0, \"message\": \"success\", \"request_id\": \"...\", \"data\": ...}`；业务错误时 `data` 为 `null` 并附带机读 `reason`。",
        "- 严格参数校验：拒绝未知或重复 query 参数，参数类型错误统一返回 `code=1002`，互斥参数冲突返回 `code=1004`。",
        "- 既有 App v1/v2 接口保持原 `{code, message, data}` 兼容信封，所有响应均携带 `X-Request-ID`。",
        "- 空值规范：上游未披露或缺失字段保持 `null` 或省略，绝不自动补零。",
        "- 复权口径：A 股 K 线支持 `none`（不复权）、`qfq`（前复权 / forward）、`hfq`（后复权 / backward）。",
        "- 限流与熔断兜底：HTTP 429 配合 `Retry-After` 与 `X-RateLimit-Kind`（`rate_limited` 短退避 / `daily_limited` 停重试至次日 00:00）；API Key 失效自动熔断并回退富途/腾讯/东方财富/Yahoo 行情源，财报自动降级展示 7 天内已核实缓存。",
        "",
        "## 核心接口域",
        "- 发现与认证：`GET /api/v1/auth/config`、`GET /api/v2/auth/config`、`POST /api/v2/auth/login`",
        "- 资产与账本：`GET /api/v2/account-assets`、`GET /api/v2/account-assets/orders`",
        "- 行情与 K 线：`POST /api/v2/quotes`、`GET /api/v2/stock-detail`、`POST /api/v2/kline/prepare`、`GET /api/v2/market-source-tests`",
        "- 个股财报：`GET /api/financials?market=US|CN&code=...&period=quarterly|annual`",
        "- 同花顺金融数据（全量 53 项 A 股/指数/资讯/港股新股/元数据）：",
        "  - 配置与健康：`GET/PUT /api/hithink/config`、`GET /api/hithink/config/operations/{request_id}`、`POST /api/hithink/test`",
        "  - 财务与估值：`GET /api/hithink/a-share/financials`、`/financials/batch`、`/financials/indicators`、`/valuations`",
        "  - 行情/复权/日历/IPO：`GET /api/hithink/a-share/snapshot`、`/history`、`/corporate-actions`、`/calendar`、`/ipo`",
        "  - 指数与板块：`GET /api/hithink/a-share/indices/{catalog|constituents|by-stock|snapshot|history}`",
        "  - 特色数据与竞价：`GET /api/hithink/a-share/special/{kind}`（20 项）",
        "  - 资讯与公告：`GET /api/hithink/news/{kind}`（8 项）",
        "  - 港股新股：`GET /api/hithink/hk-share/ipo/{applications|calendar|detail}`",
        "  - 标的检索与代码表：`GET /api/hithink/tickers/search`、`/tickers/list`",
        "",
    ])


def build_llms_full_txt(app=None, settings=None) -> str:
    doc = build_openapi_document(app, settings)
    lines = [
        build_llms_txt().rstrip(),
        "",
        "## 错误码完整字典（/api/hithink/*）",
        "",
        "| code | 语义 | 说明 |",
        "| --- | --- | --- |",
    ]
    for code, name in ERROR_CODES.items():
        lines.append(f"| `{code}` | `{name}` | 业务码 {code} |")
    lines.extend([
        "",
        "## 特色数据 kind 白名单（/api/hithink/a-share/special/{kind}）",
        ", ".join(f"`{k}`" for k in sorted(SPECIAL_DATA_ROUTES)),
        "",
        "## 公开资讯 kind 白名单（/api/hithink/news/{kind}）",
        ", ".join(f"`{k}`" for k in sorted(NEWS_ROUTES)),
        "",
        "## 港股新股 kind 白名单（/api/hithink/hk-share/ipo/{kind}）",
        ", ".join(f"`{k}`" for k in sorted(HK_IPO_ROUTES)),
        "",
        f"## 全站已挂载 API 端点清单（共 {len(doc['paths'])} 条路径）",
        "",
    ])
    for path, methods in doc["paths"].items():
        for method, meta in methods.items():
            summary = meta.get("summary", "")
            lines.append(f"- `{method.upper()} {path}` — {summary}")
    lines.append("")
    return "\n".join(lines)


def mount_openapi_docs(app, settings):
    @app.get("/api/docs/openapi.json")
    async def docs_openapi(request: Request):
        return JSONResponse(build_openapi_document(app, settings), headers=CURATED_HEADERS)

    @app.get("/api/v2/openapi.json")
    async def v2_openapi(request: Request):
        return JSONResponse(
            build_openapi_document(app, settings),
            headers={**CURATED_HEADERS, "X-Alcor-API-Version": "2"},
        )

    @app.get("/api/docs/llms.txt")
    async def docs_llms(request: Request):
        return PlainTextResponse(
            build_llms_txt(),
            media_type="text/plain; charset=utf-8",
            headers=CURATED_HEADERS,
        )

    @app.get("/api/docs/llms-full.txt")
    async def docs_llms_full(request: Request):
        return PlainTextResponse(
            build_llms_full_txt(app, settings),
            media_type="text/plain; charset=utf-8",
            headers=CURATED_HEADERS,
        )
