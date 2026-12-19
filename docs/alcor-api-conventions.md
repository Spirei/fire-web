# Alcor API 规范与同花顺金融数据接入契约

本文档对照结构化金融 API（OpenAPI 3.1.0 / 同花顺扶摇 Financial-API 规范）明确 Alcor 服务端新增接口的统一契约、全量接入范围与故障兜底机制，同时完整保持既有 App v1/v2 契约兼容。

## 1. 机器可读契约与文档索引

| 入口 | 格式 | 说明 |
| --- | --- | --- |
| `GET /api/docs/openapi.json` | OpenAPI 3.1.0 JSON | 结合精细化契约与实时挂载路由生成的全站 OpenAPI 3.1 规范（含 `servers`） |
| `GET /api/v2/openapi.json` | OpenAPI 3.1.0 JSON | 同构 OpenAPI 3.1 契约，附带 `X-Alcor-API-Version: 2` |
| `GET /api/docs/llms.txt` | `text/plain; charset=utf-8` | 面向 AI Agent 与代码助手的精简索引 |
| `GET /api/docs/llms-full.txt` | `text/plain; charset=utf-8` | 完整规范全文、错误码表、白名单枚举与全站端点清单 |

## 2. 统一响应信封、严格校验与追踪

新规范端点（`/api/hithink/*`）统一采用固定信封，绝不泄出框架默认 422 结构：

```json
{
  "code": 0,
  "message": "success",
  "request_id": "550e8400-e29b-41d4-a716-446655440000",
  "data": {}
}
```

- **成功判断**：同时满足 HTTP `200` 且 `code == 0`。
- **错误响应**：`code != 0`，`data` 恒为 `null`，附带机读 `reason` 字段（及 `X-Alcor-Error-Reason` 响应头）、`X-Request-ID` 与 `Cache-Control: private, no-store`。
- **严格参数校验**：拒绝未知或重复 query 参数；整数/布尔/日期解析失败统一返回 `code=1002`；互斥参数冲突（如同时传 `limit` 与 `start`/`end` 或半开区间）返回 `code=1004`。
- **批量接口局部空组**：批量快照、批量财报、批量估值按首次出现顺序去重；有效但上游无记录的标的保留显式空组（`empty: true` 或 `timestamp: null, item: []`），局部非法代码收入 `skipped` 而不整批失败，全部无效才返回 `3001`。
- **既有客户端兼容**：`/api/v1/*`、`/api/v2/*`、`/api/app/*` 完整保持原 `{code, message, data}` 业务码与结构，并确保错误与校验响应均附带 `X-Request-ID` 与 `X-Alcor-API-Version`。

## 3. 复权口径与空值规则

- **完整复权支持**：A 股历史 K 线支持 `none`（不复权）、`qfq`（前复权 → 上游 `forward`）、`hfq`（后复权 → 上游 `backward`），响应同时回显标准 `adjust` 与 `providerAdjust`，并配套提供 `/api/hithink/a-share/corporate-actions` 除复权事件流。
- **空值不补零**：上游未披露、停牌缺项或不存在的财务/行情/估值字段保持 `null` 或省略，绝不填充为 `0`。

## 4. API Key 失效 / 限流熔断与多层兜底方案

当同花顺 API Key 失效（`2001`/`2003`）、触发今日限额（`4001 daily_limited`）、秒级限流（`4001 rate_limited`）或连续上游故障（`5002`/`5003`）时，服务端自动启动熔断与兜底：

1. **熔断冷却状态机**：
   - `key_invalid`：触发后熔断冷却 30 分钟，避免反复发出无效认证请求；管理员在设置页保存新 Key 或通过连接测试后立即解除。
   - `daily_limited`：严格停止自动重试，按 `Asia/Shanghai` 冷却至次日 `00:00`，响应头附带 `X-RateLimit-Kind: daily_limited` 与 `Retry-After`。
   - `rate_limited`：短暂退避 30 秒，响应头附带 `X-RateLimit-Kind: rate_limited`。
   - `upstream_unavailable`：连续 3 次上游失败触发 60 秒熔断。
2. **A 股行情与 K 线自动回退备用行情源**：熔断开启时 `market_transport` 立即短路同花顺采集，Alcor 现有多源行情池自动无缝切换至已授权的 **富途、腾讯、东方财富、Yahoo**（行情与日 K 零中断）。
3. **A 股财务报表 7 天长效降级缓存**：`/api/financials?market=CN` 与 `/api/hithink/a-share/financials` 在熔断期间优先返回最近 7 天内已核实的真实财报缓存，并显式标注 `stale: true`、`degraded: true` 与 `fallbackReason`；从未拉取过的标的诚实提示更新 Key 或明日再试，绝不造数。
4. **设置页实时可见**：`GET /api/hithink/config` 与「设置 → 投资与行情 → 同花顺金融数据」实时展示熔断与兜底状态及冷却截止时间。

## 5. 全量已接入端点清单（53 项 A 股/指数/资讯/港股新股/元数据）

| 分组 | 路径 | 说明 |
| --- | --- | --- |
| 配置与诊断 | `GET/PUT /api/hithink/config`、`GET /api/hithink/config/operations/{request_id}`、`POST /api/hithink/test` | 管理员加密管理 API Key（支持 `X-Alcor-Expected-Account` 账号核对、UUID 幂等回执与连通测试） |
| 财务与估值 | `GET /api/financials?market=CN`、`GET /api/hithink/a-share/financials`、`/financials/batch`、`/financials/indicators`、`/valuations` | 三张财报（支持季度/年度、区间与 `limit` 互斥）、批量财报、五类能力指标与批量估值 |
| 行情与复权 | `GET /api/hithink/a-share/snapshot`、`/history`、`/corporate-actions`、`/calendar`、`/ipo` | A 股快照（自动补齐中文名）、日/周/月前/后/不复权 K 线、除复权因子、交易日历与新股日历 |
| 指数与板块 | `GET /api/hithink/a-share/indices/{catalog\|constituents\|by-stock\|snapshot\|history}` | 同花顺指数/概念目录、成分股、个股所属板块反查、指数快照与单只/批量历史 K 线 |
| 特色与竞价 | `GET /api/hithink/a-share/special/{kind}` | 热榜/飙升榜/涨跌停池/连板天梯/龙虎榜/营业部/异动监控/集合竞价等 20 项 |
| 资讯与公告 | `GET /api/hithink/news/{kind}` | 快讯/刷新、个股公告列表与详情解读、个股分时新闻、异动解读、热门专题、资讯正文共 8 项 |
| 港股新股 | `GET /api/hithink/hk-share/ipo/{applications\|calendar\|detail}` | 港股递表记录、认购与待上市日历、发行详情共 3 项 |
| 标的元数据 | `GET /api/hithink/tickers/search`、`/tickers/list` | 标的检索与代码表分页浏览 |
