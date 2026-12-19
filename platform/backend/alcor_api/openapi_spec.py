"""Curated OpenAPI 3.1.0 specification and llmstxt.org index for Alcor API.

Aligned with industry structured financial API conventions:
- Standard response envelope {code, message, request_id, data}
- Explicit error code taxonomy & HTTP 429 / Retry-After semantics
- Null-never-zero disclosure semantics & explicit timezone/timestamp contracts
- Backward-compatible with existing App v1/v2 endpoints
"""

from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse

from . import __version__
from .api_envelope import ERROR_CODES

CURATED_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}


def build_openapi_document() -> dict:
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Alcor 投资记实 API",
            "version": __version__,
            "description": (
                "Alcor 服务端统一金融与投资账本 API（Web 与 iOS App 共用）。\n\n"
                "通用约定：\n"
                "- 新接口统一返回信封 `{code, message, request_id, data}`，`code == 0` 表示成功，错误时 `data` 为 `null`。\n"
                "- 所有接口均附带 `X-Request-ID` 响应头，便于端到端追踪。\n"
                "- 缺失或上游未披露字段保持 `null` 或省略，绝不自动补零。\n"
                "- 时间戳采用带时区偏移的 UTC ISO-8601 字符串，或明确标注时区的毫秒 Unix 时间戳（A 股日历按 `Asia/Shanghai` 解释）。\n"
                "- 触发限流返回 HTTP 429 与 `Retry-After`；请遵守退避策略，日限额耗尽时停止自动重试。\n"
                "- 写操作采用客户端稳定 UUID `requestId` 幂等回执与 `revision` 乐观锁（CAS），超时不换编号重放。"
            ),
        },
        "tags": [
            {"name": "Discovery & Auth", "description": "同源版本发现、原生登录与授权管理（v1/v2）"},
            {"name": "Market Data", "description": "多源行情、历史 K 线与行情源检测（Web/App 共用）"},
            {"name": "Financials", "description": "美股（SEC）与 A 股（同花顺金融数据）财务报表与估值"},
            {"name": "Hithink", "description": "同花顺金融数据（扶摇 API）站点配置、连接测试与 A 股规范查询"},
            {"name": "Portfolio & Ledger", "description": "持仓快照、资产总览、订单与资金账本（v2）"},
            {"name": "Documentation", "description": "机器可读 OpenAPI 3.1 契约与 LLM 索引"},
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
                        "data": {"description": "成功时承载业务对象，错误时为 null"},
                    },
                },
                "V2Envelope": {
                    "type": "object",
                    "required": ["code", "message"],
                    "properties": {
                        "code": {"type": "integer", "description": "App v2 业务码（0 成功，40101/40102 未授权，40301 权限不足，42901 限流，50001/50002 服务异常）"},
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
        "paths": {
            "/api/docs/openapi.json": {
                "get": {
                    "tags": ["Documentation"],
                    "summary": "获取 Alcor OpenAPI 3.1.0 契约文档",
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
            "/api/v2/auth/config": {
                "get": {
                    "tags": ["Discovery & Auth"],
                    "summary": "App v2 同源能力与路径发现",
                    "responses": {
                        "200": {
                            "description": "发现配置",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/V2Envelope"}}},
                        }
                    },
                }
            },
            "/api/v2/quotes": {
                "post": {
                    "tags": ["Market Data"],
                    "summary": "批量读取最新报价（支持 preferFastSources 与 marketSourceOrder）",
                    "security": [{"BearerAuth": []}],
                    "responses": {
                        "200": {
                            "description": "最新报价快照",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/V2Envelope"}}},
                        }
                    },
                }
            },
            "/api/v2/market-source-tests": {
                "get": {
                    "tags": ["Market Data"],
                    "summary": "读取各行情源最近一次分市场检测结果",
                    "security": [{"BearerAuth": []}],
                    "responses": {"200": {"description": "检测记录"}},
                },
                "post": {
                    "tags": ["Market Data"],
                    "summary": "管理员触发单个行情源探测（UUID 幂等回执）",
                    "security": [{"BearerAuth": []}],
                    "responses": {"200": {"description": "探测结果"}},
                },
            },
            "/api/financials": {
                "get": {
                    "tags": ["Financials"],
                    "summary": "读取个股财务数据（美股 SEC / A 股同花顺金融数据）",
                    "parameters": [
                        {"name": "market", "in": "query", "required": True, "schema": {"type": "string", "enum": ["US", "CN"]}},
                        {"name": "code", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "period", "in": "query", "required": False, "schema": {"type": "string", "enum": ["quarterly", "annual"], "default": "quarterly"}},
                    ],
                    "responses": {"200": {"description": "标准化财务指标与估值数据"}},
                }
            },
            "/api/hithink/config": {
                "get": {
                    "tags": ["Hithink"],
                    "summary": "读取同花顺金融数据配置状态（不回显明文 API Key）",
                    "security": [{"SessionCookie": []}],
                    "responses": {
                        "200": {
                            "description": "配置状态",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}},
                        }
                    },
                },
                "put": {
                    "tags": ["Hithink"],
                    "summary": "保存或清除同花顺 API Key 与能力开关（加密持久化，UUID 幂等 + CAS）",
                    "security": [{"SessionCookie": []}],
                    "responses": {
                        "200": {
                            "description": "更新后的配置状态",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}},
                        }
                    },
                },
            },
            "/api/hithink/test": {
                "post": {
                    "tags": ["Hithink"],
                    "summary": "测试同花顺金融数据连通性（最小探测 600519.SH 快照）",
                    "security": [{"SessionCookie": []}],
                    "responses": {
                        "200": {
                            "description": "测试结果与耗时",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}},
                        }
                    },
                }
            },
            "/api/hithink/a-share/financials": {
                "get": {
                    "tags": ["Hithink"],
                    "summary": "查询 A 股三张财报、五类财务指标与估值快照（服务端缓存）",
                    "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                    "parameters": [
                        {"name": "code", "in": "query", "required": True, "schema": {"type": "string", "description": "6 位 A 股代码或 thscode（如 600519 / 600519.SH）"}},
                        {"name": "period", "in": "query", "required": False, "schema": {"type": "string", "enum": ["quarterly", "annual"], "default": "quarterly"}},
                        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8}},
                    ],
                    "responses": {
                        "200": {
                            "description": "A 股财务与估值",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}},
                        }
                    },
                }
            },
            "/api/hithink/a-share/snapshot": {
                "get": {
                    "tags": ["Hithink"],
                    "summary": "批量查询 A 股实时行情快照（单次最多 20 只）",
                    "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                    "parameters": [
                        {"name": "codes", "in": "query", "required": True, "schema": {"type": "string", "description": "逗号分隔的 A 股代码，如 600519,000001"}},
                    ],
                    "responses": {
                        "200": {
                            "description": "A 股快照列表",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}},
                        }
                    },
                }
            },
            "/api/hithink/a-share/history": {
                "get": {
                    "tags": ["Hithink"],
                    "summary": "查询 A 股历史 K 线（支持 1d/1w/1mo 及前/后/不复权）",
                    "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                    "parameters": [
                        {"name": "code", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "interval", "in": "query", "required": False, "schema": {"type": "string", "enum": ["1d", "1w", "1mo"], "default": "1d"}},
                        {"name": "adjust", "in": "query", "required": False, "schema": {"type": "string", "enum": ["none", "qfq", "hfq"], "default": "qfq"}},
                        {"name": "start", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                        {"name": "end", "in": "query", "required": False, "schema": {"type": "string", "format": "date"}},
                    ],
                    "responses": {
                        "200": {
                            "description": "A 股历史 K 线",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}},
                        }
                    },
                }
            },
            "/api/hithink/tickers/search": {
                "get": {
                    "tags": ["Hithink"],
                    "summary": "检索 A 股 / 基金 / 衍生品标的代码与名称",
                    "security": [{"SessionCookie": []}, {"BearerAuth": []}],
                    "parameters": [
                        {"name": "q", "in": "query", "required": True, "schema": {"type": "string"}},
                        {"name": "asset_type", "in": "query", "required": False, "schema": {"type": "string"}},
                        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}},
                    ],
                    "responses": {
                        "200": {
                            "description": "标的检索结果",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ApiEnvelope"}}},
                        }
                    },
                }
            },
            "/api/v2/account-assets": {
                "get": {
                    "tags": ["Portfolio & Ledger"],
                    "summary": "获取当前账号资产统一快照（持仓、现金、估值与来源依据）",
                    "security": [{"BearerAuth": []}],
                    "responses": {
                        "200": {
                            "description": "资产快照",
                            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/V2Envelope"}}},
                        }
                    },
                }
            },
        },
    }


def build_llms_txt() -> str:
    return "\n".join([
        f"# Alcor 投资记实 API 文档索引 (v{__version__})",
        "",
        "> 单地址接入的个人投资记实与多源行情平台 API。Web 与 App 共用服务端业务模型与缓存。",
        "> OpenAPI 3.1.0 机器契约：`/api/docs/openapi.json` 与 `/api/v2/openapi.json`。",
        "",
        "## 通用契约",
        "- 新规范接口信封：`{\"code\": 0, \"message\": \"success\", \"request_id\": \"...\", \"data\": ...}`；业务错误时 `data` 为 `null`。",
        "- 既有 App v1/v2 接口保持原 `{code, message, data}` 兼容信封，所有响应均携带 `X-Request-ID` 响应头。",
        "- 空值规范：上游未披露或缺失字段保持 `null` 或省略，绝不自动补零。",
        "- 时区与时间：UTC ISO-8601 或显式毫秒 Unix 时间戳；A 股交易日与报告期按 `Asia/Shanghai` 解释。",
        "- 限流与重试：HTTP 429 配合 `Retry-After`；`code=4001` 时瞬时限流退避重试，日限额达上限时停止自动重试。",
        "- 幂等与并发：写操作使用客户端 UUID `requestId` 幂等回执与 `revision` 乐观锁（CAS），超时先查原回执。",
        "",
        "## 错误码分类（新规范端点）",
        "- `0`: 成功",
        "- `1001` / `1002` / `1003` / `1004`: 缺少必填参数 / 格式无效 / 超出范围 / 参数或版本冲突",
        "- `2001` / `2003` / `2004`: 未认证 / 无权限或凭据无效 / 能力未开启或未授权",
        "- `3001` / `3002` / `3004`: 标的或资源不存在 / 数据尚未就绪 / 资产类型或市场不支持",
        "- `4001`: 触发限流（结合 HTTP 429 与 Retry-After）",
        "- `5001` / `5002` / `5003`: 内部或协议异常 / 上游超时 / 上游暂不可用",
        "",
        "## 核心接口域",
        "- 发现与认证：`GET /api/v1/auth/config`、`GET /api/v2/auth/config`、`POST /api/v2/auth/login`",
        "- 资产与账本：`GET /api/v2/account-assets`、`GET /api/v2/account-assets/orders`",
        "- 行情与 K 线：`POST /api/v2/quotes`、`GET /api/v2/stock-detail`、`POST /api/v2/kline/prepare`、`GET /api/v2/market-source-tests`",
        "- 个股财报：`GET /api/financials?market=US|CN&code=...`（美股 SEC / A 股同花顺）",
        "- 同花顺金融数据（扶摇 API）：",
        "  - `GET /api/hithink/config`（管理员读取配置状态，不回显明文 Key）",
        "  - `PUT /api/hithink/config`（管理员加密保存/清除 API Key 与能力开关）",
        "  - `POST /api/hithink/test`（管理员测试 600519.SH 快照连通性）",
        "  - `GET /api/hithink/a-share/financials?code=600519&period=quarterly&limit=8`",
        "  - `GET /api/hithink/a-share/snapshot?codes=600519,000001`",
        "  - `GET /api/hithink/a-share/history?code=600519&interval=1d&adjust=qfq`",
        "  - `GET /api/hithink/tickers/search?q=茅台&limit=10`",
        "",
    ])


def mount_openapi_docs(app, settings):
    @app.get("/api/docs/openapi.json")
    async def docs_openapi(request: Request):
        return JSONResponse(build_openapi_document(), headers=CURATED_HEADERS)

    @app.get("/api/v2/openapi.json")
    async def v2_openapi(request: Request):
        return JSONResponse(
            build_openapi_document(),
            headers={**CURATED_HEADERS, "X-Alcor-API-Version": "2"},
        )

    @app.get("/api/docs/llms.txt")
    async def docs_llms(request: Request):
        return PlainTextResponse(
            build_llms_txt(),
            media_type="text/plain; charset=utf-8",
            headers=CURATED_HEADERS,
        )
