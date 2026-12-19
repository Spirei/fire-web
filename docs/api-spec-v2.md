> 历史实现记录：文中的 Node/SQLite 内部实现和旧测试命令已退出；当前运行、接口清理与验证入口见 [Fire 迁移说明](fire-api-migration.md)。本文保留来源和旧客户端合约，不作为当前部署步骤。

# Alcor · API 规范（v2）

## 机器可读 OpenAPI 3.1 与同花顺 A 股数据

- `GET /api/v2/openapi.json`、`GET /api/docs/openapi.json` 提供 OpenAPI 3.1.0 结构化契约；`GET /api/docs/llms.txt` 提供 AI 友好精简索引。
- 新增 `/api/hithink/*` 端点统一采用 `{code, message, request_id, data}` 规范信封（错误时 `data: null`，明确 `1xxx/2xxx/3xxx/4001/5xxx` 错误码与空值不补零）；既有 App v1/v2 接口与 4 元 `marketSourceOrder` 契约完全保持不变。详见 [API 规范与同花顺接入契约](alcor-api-conventions.md)。
- `GET /api/financials?market=CN&code=600519` 在站点启用同花顺金融数据后返回 A 股合并利润表、资产负债表、现金流量表、财务指标与估值快照；未配置时明确提示前往设置页配置 API Key。

## App 行情源检测

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/market-source-tests` | App Bearer，`portfolio.read` |
| POST | `/api/v2/market-source-tests` | App Bearer，`portfolio.read`，且当前账号是管理员 |

GET 的成功信封为 `{"code":0,"message":"ok","data":{"canProbe":true,"results":{"futu":{},"eastmoney":{},"tencent":{},"yahoo":{}}}}`。结果按当前账号的来源配置读取，`canProbe` 由服务器按实际权限返回。POST 接收 `{"provider":"tencent","requestId":"客户端生成的 UUID"}`，成功信封的 `data` 是所选来源的一次检测结果。用同一 UUID 重查原结果。

`markets` 使用 `US`、`HK`、`CN`、`JP`、`KR`。逐市场 `state` 为 `available`、`unavailable` 或 `unknown`。`session` 为 `REGULAR`、`PRE`、`AFTER` 或 `OVERNIGHT`，时段未知时可为空。`elapsedMs` 为该市场实际检测请求的整数毫秒数，未知时可省略或为空。`sourceTime` 来自报价本身。失败结果可带 `message`。

`POST /api/v2/quotes` 支持 `preferFastSources: true`。`data.quotes[证券ID].source` 标明该条报价的实际来源。长桥直连由 App 处理。

**网页登录实时逐笔**：登录并具备对应市场的富途行情许可后，可使用 `GET /api/quotes`。市场和代码示例为 `?market=US&code=NVDA&live=1`、`?market=HK&code=02314&live=1`、`?market=CN&code=600519&live=1`。响应币种分别为 `USD`、`HKD`、`CNY`。新成交返回 `state=observed`、`quote.delivery=REALTIME` 及字符串 `sequence`。休市或暂时没有新成交时，API 先读取获准富途来源最后一笔有效的成交或报价，再尝试对应市场其余获准来源。确认休市时 `reason=market_closed`。美股逐笔中的 `session` 是 `PRE`、`REGULAR`、`AFTER` 或 `OVERNIGHT`，`sessionWindowAuthority` 表示采用供应商市场状态或成交时间口径。此时 `state=fallback`、`quote.delivery=SNAPSHOT`，`freshness`、`quote.time`、`quote.cached` 和 `quote.displayStale` 保留实际状态。没有可返回的数据时 `state=unavailable` 且 `quote=null`。

**App 实时逐笔**：`GET /api/v2/quotes?market=US&code=NVDA&live=1` 使用现有 App Bearer 的 `portfolio.read`。能力发现通过 `live_quote` 给出路径、方法与 `markets: ["US", "HK", "CN"]`，响应与网页登录实时逐笔同形。API 核对每个来源的当前授权和市场覆盖，优先尝试获准的富途实时逐笔，其余已授权来源按服务端手动顺序，未设置时自动排序。App 消费服务端选中的来源及状态。仅存在于设备上的行情凭据无法供服务端使用。`reason` 表示未取得实时成交的原因，如 `source_not_approved` 或 `no_fresh_trade`。短时并发请求可能返回 429，客户端按 `Retry-After` 控制重试。

网页和 App 的实时逐笔均在 `data.code` 前返回 `data.name`。名称优先使用已登记的中文名，只找到其他语言名称时保留该名称，目录无记录时返回 `null`。实时报价和休市报价都使用同一字段。

实时报价仅补充已核对来源、证券和交易周期的快照字段，`priceExact`、`time`、`sequence` 保留原成交信息。富途美股盘后 `prevClose`、`change` 和 `changePct` 以前一交易日常规收盘为基准，`providerSessionChange` 和 `providerSessionChangePct` 单列盘后相对当日常规收盘的变动。百分数 1 表示 1%。可确认的常规盘收盘价、昨收与开高低保留在 `regularSession`，常规盘换手率保留在 `regularSnapshotMetrics.turnover`。盘前和夜盘只采用对应周期的基准，无法核实的值为空或省略。

`volume` 为所选时段成交量，`volumeUnit=shares` 表示股。备用源未确认单位时返回 `provider_native_shares_or_lots_not_normalized`，不能直接当作股数。`amount` 是成交额，`turnover` 是换手率。已获准来源临时无数据时使用 `no_fresh_trade`，只有没有适用授权时才返回 `source_not_approved`。

**网页登录报价**：登录 Alcor 网页后，浏览器可直接打开 `GET /api/quotes?market=US&code=NVDA`。响应 `data` 包含 `market`、`code`、`currency`、`state` 和 `quote`。报价保留实际 `source`、`time`、`session`、`priceExact` 和 `displayStale`。缺失报价时 `quote` 为 null，过期报价标为 `stale`。读取使用当前登录用户获准的行情来源，服务端读取最新已观测事实，响应不缓存。App 使用原有 Bearer Token 和报价接口。

## App 资产快照与证券资料声明

匿名 auth/config 的 account_assets 声明能力；精确字段、类型和缺失语义见 [冻结合约](native-account-assets-contract.md)。新接口只接受 App Bearer，后台读取不结算挂单。

`account_assets.features.ledger_inputs` 为 `true` 时，使用 `GET /api/app/account-assets?basis=ledger` 读取直连行情估值所需的持仓、成本和已核实原币现金。`basis` 为 `ledger`。`positions` 和 `originalCash` 对应真实账本，`additionalBooks` 包含模拟与归属待确认的记录。缺少原币现金依据时返回空值。服务端在此模式下只读取账本，客户端独立读取已授权行情和汇率。

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/account-assets` | portfolio.read |
| GET | `/api/v2/account-assets/instruments/{recordId}` | portfolio.read |
| PUT | `/api/v2/account-assets/instruments/{recordId}` | portfolio.write |
| GET | `/api/v2/account-assets/operations/{requestId}` | portfolio.read |
| GET | `/api/v2/account-assets/orders` | portfolio.read |
| POST | `/api/v2/account-assets/orders/cancellations` | orders.cancel |
| GET | `/api/v2/account-assets/trading` | orders.read |
| GET | `/api/v2/account-assets/fee-repairs` | orders.read |
| POST | `/api/v2/account-assets/fee-repairs/preview` | orders.write |
| POST | `/api/v2/account-assets/fee-repairs/submissions` | orders.write |
| POST | `/api/v2/account-assets/trading/corrections` | orders.write |
| POST | `/api/v2/account-assets/trading/corrections/preview` | orders.write |
| POST | `/api/v2/account-assets/trading/preview` | orders.write |
| POST | `/api/v2/account-assets/trading/submissions` | orders.write |
| POST | `/api/v2/account-assets/trading/orders/{orderId}/preview` | orders.write |
| PUT | `/api/v2/account-assets/trading/orders/{orderId}` | orders.write |
| POST | `/api/v2/account-assets/trading/orders/{orderId}/observations` | orders.write |
| GET | `/api/v2/account-assets/summary` | assets.read |
| GET | `/api/v2/account-assets/positions` | positions.read |
| GET | `/api/v2/account-assets/cash` | cash.read |
| POST | `/api/v2/account-assets/cash` | portfolio.write |

App 专用接口，固定前缀 `/api/v2`。与 Web / v1 共用账号、授权、持仓及账本，版本切换不搬迁数据。私有接口只接受 App access token；公开行情和图标支持本地模式匿名读取。

## App 本机订单同步

App 从 `GET /api/v2/auth/config` 的 `native_trade_sync.orders` 核对版本 1、固定路径和 `owner-order-state-v1`。接口使用同源 App Bearer。

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/account-assets/native-orders` | `portfolio.read` |
| POST | `/api/v2/account-assets/native-orders` | `portfolio.write` |

已接管的账户通过 [App 原生账本](native-ledger-v2.md) 原子同步订单、持仓和现金。旧订单读取入口包含当前生效订单。

POST 上报本机账本已经保存的订单状态。必填字段为 `tradeId`、`recordId`、`status`、`market`、`code`、`name`、`side`、`orderType`、`quantity`、`price`、`orderPrice`、`fees`、`priceCurrency`、`createdAt` 和 `execution`。数量、价格、费用和结算金额按十进制文本发送。状态为 `pending`、`filled`、`cancelled`、`expired` 或 `deleted`。成交携带 `filledAt`，保留实际成交时间。预约委托可携带 `startsAt`。删除携带 `deletedAt`、`deletedFrom` 和原订单字段。账户归属取自请求授权。

回执的 `data` 包含 `ownerId`、`tradeId` 和 `status`。重复提交同一状态返回相同回执。订单可以由挂单进入一个终态，删除可以从原状态到达，过时状态返回 409。同步只保存 App 订单及其状态，Fire 交易、持仓和资金账本由各自交易接口更新。

GET 返回 `ownerId`、最多 100 条当前订单 `items` 和下一页游标 `before`。按 `scope=all` 或 `scope=today` 读取，续页原样传递编码后的 `before`。按订单的实际成交时间或创建时间及编号倒序分页，当日范围使用各市场交易所当地日期。旧 `native-fills` 已有成交在新接口中继续可见。同编号只返回一条，已删除的订单退出列表。

当发现响应含 `manual_fill_edits: 1`，App 可为手工已成交订单同步 `editHistory`，按时间排列每次编辑前的 `quantity`、`price`、`editedAt` 及已有的 `settlementCurrency` 和 `settlementAmount`。订单编号、实际成交时间、录入时间和实际费用保留。Fire 核对原始成交及已收到的编辑链，追加已核对的版本。重复提交返回同一回执，编辑分支冲突返回 409。回执及订单列表以 `editCount` 表示确认的编辑次数。

## 1. 版本发现与迁移

<details>
<summary>新连接 · 先发现，再授权</summary>

1. 无 Cookie / Bearer 读取固定同源 `GET /api/v1/auth/config`，禁止跳转。
2. 合法 v1 配置包含 `api_versions_supported:[1,2]`、`app_api_version:2`、`app_api_base_path:"/api/v2"` 时，再读取固定同源 `GET /api/v2/auth/config`。
3. 验证 `version:2`、固定 client / callback、S256 和全部接口路径。成功后新连接选择 v2；新 App 连接固定使用 v2；旧服务器未声明支持2时提示升级服务器。
4. 超时、5xx、结构错误或声明2却 v2 不可用，均不能静默降级。

按 origin / grant 持久化 apiVersion。旧凭据缺少版本时为 v1；重新连接或明确迁移时才切换。授权兑换、刷新、撤销及完整业务请求固定同一版本；缓存和异步结果也区分版本。写请求超时或进入后台后不自动重放，不跨版本重试。

</details>

<details>
<summary>v2 发现 · 固定路径与能力</summary>

```json
{
  "version": 2,
  "api_versions_supported": [1, 2],
  "app_api_version": 2,
  "app_api_base_path": "/api/v2",
  "client_id": "fire-ios",
  "redirect_uri": "com.fire.app:/oauth/callback",
  "authorization_path": "/app/authorize",
  "authorization_submit_path": "/api/v1/auth/authorize",
  "token_path": "/api/v2/auth/token",
  "revoke_path": "/api/v2/auth/revoke"
}
```

这是 `auth/config` 的 data 摘要。完整响应还包含 scope、scopes_supported、code_challenge_methods_supported、profile_path、upload_path、email_path、password_path、feed_path、security 和 native_login。

security.version 为2，read_scope / write_scope 为 security.read / security.write，email_verification_path、totp_path、passkeys_path、devices_path、password_reset_path 都使用 `/api/v2/auth`。

网页 PKCE 同意仍在 `/app/authorize`，网页提交固定 `/api/v1/auth/authorize`。这两个地址使用浏览器会话；App token 兑换使用选定版本。发现字段不是任意主机的授权，凭据不发送到第三方地址。

</details>

## 2. 原生登录、PKCE 与授权范围

<details>
<summary>App 内登录 · 账号密码与二步验证</summary>

两版 `auth/config` 的 `native_login` 明确声明 `supported:true`、`version:2`、`api_version:2`、固定 `client_id:"fire-ios"`、`login_path:"/api/v2/auth/login"`、`two_factor_path:"/api/v2/auth/login/totp"`、`permissions_path:"/api/v2/auth/permissions"`、基础 scope、scopes_supported、factors:["totp","backup_code"] 和 challenge_expires_in:300。缺少能力声明不猜端点，不降级到旧 Web 长期令牌。

匿名 POST `/api/v2/auth/login`：`{client_id:"fire-ios",username,password,device_name?}`。支持用户名或邮箱，拒绝额外 `scope/userId`。基础范围固定 `portfolio.read portfolio.write`，不设置 Cookie、不建立 Web session。

无二步验证，成功 data 为 `{status:"authenticated",apiVersion:2,access_token,refresh_token,token_type:"Bearer",expires_in:900,grant_id,scope,user}`。User 与该 access 调用 auth/me 完全相同，包含真实头像、完整 capabilities 与 security；App role 固定 user。

启用二步时仅返回 `{status:"requires_2fa",apiVersion:2,purpose:"login",challenge_token:"flc_...",expires_in:300,factors:["totp","backup_code"]}`，不返回 User 或会话令牌。匿名 POST `/api/v2/auth/login/totp`：`{client_id:"fire-ios",challenge_token,code}`，成功返回同一 authenticated 结构。挑战保存摘要、绑定账户安全状态/client/origin/scope/用途，5分钟过期、最多8次、成功单次消费；不能与 Web ticket 混用。

密码错误40103、因子错误40104、挑战无效/过期/已使用40105均为 HTTP403，保留旧连接；限流42901。凭证消费与 grant 创建同事务，失败不部分写入或消费备用码。新 grant 使用相同的15分钟 access、轮换 refresh、30天空闲/90天最长与重放撤销策略。

</details>

<details>
<summary>额外权限 · 用户明确申请</summary>

POST `/api/v2/auth/permissions`，携带当前 App Bearer：`{client_id:"fire-ios",scope:"profile.write"}`。scope 为明确申请的范围，最终并入原 scope，security.write/feed.write 需各自 read；普通登录仍仅签发基础范围，跨设备恢复只能沿 auth/consent 核对服务端已批准范围。

有效本人连接明确申请后直接返回 authenticated，不要求密码或二次验证码，也不创建 permissions 挑战。native_login.version=2，permissions_authentication="current_grant"，permissions_requires_password=false，permissions_requires_2fa=false；旧客户端的 currentPassword 字段仍接受但不使用。只有实际修改邮箱、密码、两步验证、删除密钥/设备/账号等敏感操作才校验凭据，登录验证保持不变。

成功产生新 grant，返回 replaces_grant_id；旧 grant 权限不变。客户端原子保存新 access、refresh 与 origin/grant/apiVersion 后再撤销旧 grant。失败、取消、过期或限流不清旧连接；只有当前 Bearer 确实无效时返回 HTTP401/40101或40102。

</details>

<details>
<summary>系统浏览器授权 · 一次性代码兑换</summary>

App 本地生成随机 verifier、state 与 S256 challenge；打开授权页面时提交 response_type=code、client_id=fire-ios、redirect_uri=com.fire.app:/oauth/callback、code_challenge_method=S256、code_challenge、state 和 scope。

收到回调后精确核对 callback URI 和 state，仅向同源端点提交：

```http
POST /api/v2/auth/token
Content-Type: application/json
```

```json
{
  "grant_type": "authorization_code",
  "client_id": "fire-ios",
  "redirect_uri": "com.fire.app:/oauth/callback",
  "code": "fac_<一次性代码>",
  "code_verifier": "<原始随机 verifier>"
}
```

成功 data 包含 access_token、refresh_token、token_type、expires_in、scope 和 grant_id。代码只能兑换一次，v1/v2 共用这一限制。将凭据与 origin / grant / apiVersion 一起原子保存在安全存储中，不放 URL、日志或公共缓存。

```http
Authorization: Bearer fat_<App access token>
```

</details>

<details>
<summary>Scope · 读写分开，旧授权不扩权</summary>

| 范围 | 能力 |
| --- | --- |
| portfolio.read | 本人身份、投资读取、券商读取，凭当前密码修改本人邮箱或密码 |
| portfolio.write | 本人投资、分组、订单、资金与账本写入 |
| assets.read / positions.read / cash.read | 新账户汇总 / 持仓 / 原币现金只读 |
| orders.read / orders.write / orders.cancel | 新交易上下文读取 / 交易提交与改单 / 明确批量撤单 |
| profile.write | 本人资料和头像编辑 |
| feed.read / feed.write | 本人动态读取 / 编辑、生成和讨论 |
| security.read / security.write | 本人账户安全读取 / 管理 |

所有授权必须有 portfolio.read；默认 portfolio.read portfolio.write 保持不变。feed.write 必须同时有 feed.read，security.write 必须同时有 security.read。可选范围必须由用户明确请求，经有效本人连接显式申请或网页 PKCE 同意；刷新令牌或切换版本不增加权限。App 授权不继承网站管理员权限。

</details>

<details>
<summary>刷新与断开 · 不跨版本重试</summary>

POST `/api/v2/auth/token`：`{grant_type:"refresh_token",client_id:"fire-ios",refresh_token}`。access token 有效15分钟；refresh token 轮换，闲置30天、总期限90天。重放旧 refresh 会撤销同一家族，v1/v2 共用撤销状态。

POST `/api/v2/auth/revoke`：`{client_id:"fire-ios",token}`，token 可为 fat_ access 或 frt_ refresh；撤销所属 grant。

刷新保持原 grant 和范围；发生40101/40102可按既有会话策略处理，不能切换API版本。40301权限不足及40103/40104凭据校验失败不等于连接过期。

</details>

## 3. 响应与错误

```json
{"code":0,"message":"ok","data":{}}
```

分页接口另含 meta。成功读 data，失败结合 HTTP 状态与 code；不要只按 HTTP401或业务码前缀清除连接。

| HTTP | code | 含义 |
| --- | --- | --- |
| 400 | 40001 / 40002 / 40003 | 参数、请求体或恢复验证码无效 |
| 401 | 40101 / 40102 | 缺少有效 App token / 连接过期或已撤销 |
| 403 | 40301 | scope不足或来源不可信 |
| 403 | 40103 / 40104 / 40105 | 密码错误 / 第二因素错误 / 原生登录挑战无效，旧连接保持 |
| 404 | 40401 | 本人资源不存在 |
| 409 | 40901 / 40902 | 数据冲突或安全挑战过期 |
| 429 | 42901 | 请求限流 |
| 500 | 50001 | 内部错误 |
| 503 | 50301 | 原生通行密钥注册未启用 |

已公布方法以外返回405，未公布路径404，不重定向到另一版本。安全响应和令牌不缓存。失败不泄露内部诊断。

## 4. 完整接口清单

public 可匿名访问且不继承 Cookie 身份；显式携带 Authorization 时需有效 App grant。credential 根据请求体内的 PKCE、refresh、revoke、恢复或原生登录凭证认证。其他行写出所需 scope，均只操作当前 grant 用户。

### 4.1 连接与身份

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/auth/config` | public |
| POST | `/api/v2/auth/login` | credential |
| POST | `/api/v2/auth/login/totp` | credential |
| POST | `/api/v2/auth/permissions` | portfolio.read |
| GET | `/api/v2/account-sync` | portfolio.read |
| GET | `/api/v2/app-state` | portfolio.read |
| POST | `/api/v2/app-state` | portfolio.write |
| GET | `/api/v2/app-state/operations/{requestId}` | portfolio.read |
| GET | `/api/v2/auth/consent` | portfolio.read |
| POST | `/api/v2/auth/consent` | portfolio.read |
| GET | `/api/v2/market-calendar` | public |
| GET | `/api/v2/market-calendar/batch` | public |
| POST | `/api/v2/auth/token` | credential |
| POST | `/api/v2/auth/revoke` | credential |
| GET | `/api/v2/auth/me` | portfolio.read |
| PUT | `/api/v2/auth/profile` | profile.write |
| PUT | `/api/v2/auth/email` | portfolio.read |
| POST | `/api/v2/auth/password` | portfolio.read |

### 4.2 原生账户安全

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| POST | `/api/v2/auth/password-reset/request` | credential |
| POST | `/api/v2/auth/password-reset/verify` | credential |
| POST | `/api/v2/auth/password-reset/confirm` | credential |
| GET | `/api/v2/auth/email-verification` | security.read |
| POST | `/api/v2/auth/email-verification/request` | security.write |
| POST | `/api/v2/auth/email-verification/confirm` | security.write |
| GET | `/api/v2/auth/totp` | security.read |
| POST | `/api/v2/auth/totp/setup` | security.write |
| POST | `/api/v2/auth/totp/confirm` | security.write |
| POST | `/api/v2/auth/totp/disable` | security.write |
| POST | `/api/v2/auth/totp/backup-codes` | security.write |
| GET | `/api/v2/auth/passkeys` | security.read |
| DELETE | `/api/v2/auth/passkeys` | security.write |
| POST | `/api/v2/auth/passkeys/register-options` | security.write |
| POST | `/api/v2/auth/passkeys/register-verify` | security.write |
| GET | `/api/v2/auth/security-devices` | security.read |
| DELETE | `/api/v2/auth/security-devices` | security.write |

### 4.3 投资与账本

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/overview` | portfolio.read |
| GET | `/api/v2/records` | portfolio.read |
| POST | `/api/v2/records` | portfolio.write |
| GET | `/api/v2/records/{id}` | portfolio.read |
| GET | `/api/v2/records/operations/{requestId}` | portfolio.read |
| PUT | `/api/v2/records/{id}` | portfolio.write |
| DELETE | `/api/v2/records/{id}` | portfolio.write |
| POST | `/api/v2/records/group-assign` | portfolio.write |
| POST | `/api/v2/records/group-reorder` | portfolio.write |
| GET | `/api/v2/watch-groups` | portfolio.read |
| POST | `/api/v2/watch-groups` | portfolio.write |
| PUT | `/api/v2/watch-groups/{id}` | portfolio.write |
| DELETE | `/api/v2/watch-groups/{id}` | portfolio.write |
| POST | `/api/v2/watch-groups/{id}/icon` | portfolio.write |
| POST | `/api/v2/watch-groups/reorder` | portfolio.write |
| GET | `/api/v2/orders` | portfolio.read |
| POST | `/api/v2/orders` | portfolio.write |
| PUT | `/api/v2/orders/{id}` | portfolio.write |
| DELETE | `/api/v2/orders/{id}` | portfolio.write |
| GET | `/api/v2/funds` | portfolio.read |
| POST | `/api/v2/funds` | portfolio.write |
| DELETE | `/api/v2/funds/{id}` | portfolio.write |
| GET | `/api/v2/fire-settings` | portfolio.read |
| PUT | `/api/v2/fire-settings` | portfolio.write |
| GET | `/api/v2/simple-ledger` | portfolio.read |
| PUT | `/api/v2/simple-ledger` | portfolio.write |
| GET | `/api/v2/brokers` | portfolio.read |

### 4.4 动态

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/resource-library` | resources.read |
| GET | `/api/v2/resource-library/folders` | resources.read |
| POST | `/api/v2/resource-library/folders` | resources.write |
| DELETE | `/api/v2/resource-library/folders/{folderId}` | resources.write |
| GET | `/api/v2/resource-library/files` | resources.read |
| POST | `/api/v2/resource-library/files` | resources.write |
| GET | `/api/v2/resource-library/files/{fileId}` | resources.read |
| DELETE | `/api/v2/resource-library/files/{fileId}` | resources.write |
| GET | `/api/v2/resource-library/files/{fileId}/content` | resources.read |
| GET | `/api/v2/resource-library/uploads/{requestId}` | resources.read |
| GET | `/api/v2/resource-library/deletions/{requestId}` | resources.read |
| GET | `/api/v2/feed` | feed.read |
| GET | `/api/v2/feed/groups` | feed.read |
| POST | `/api/v2/feed/groups` | feed.write |
| PUT | `/api/v2/feed/groups/{groupId}` | feed.write |
| POST | `/api/v2/feed/subscriptions/test` | feed.write |
| GET | `/api/v2/feed/profile` | feed.read |
| PUT | `/api/v2/feed/profile` | feed.write |
| POST | `/api/v2/feed/profile/avatar` | feed.write |
| GET | `/api/v2/feed/jobs` | feed.read |
| PUT | `/api/v2/feed/preferences` | feed.write |
| POST | `/api/v2/feed/refresh` | feed.write |
| GET | `/api/v2/feed/jobs/{jobId}` | feed.read |
| GET | `/api/v2/feed/posts/{postId}` | feed.read |
| PUT | `/api/v2/feed/posts/{postId}` | feed.write |
| GET | `/api/v2/feed/posts/{postId}/discussion` | feed.read |
| POST | `/api/v2/feed/posts/{postId}/discussion` | feed.write |

### 4.5 行情与公开资源

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| POST | `/api/v2/upload` | profile.write |
| GET | `/api/v2/assets` | public |
| GET | `/api/v2/assets/lookup` | public |
| GET | `/api/v2/celebs` | public |
| GET | `/api/v2/celebs/{id}` | public |
| GET | `/api/v2/celebs/{id}/returns` | public |
| POST | `/api/v2/quotes` | public |
| GET | `/api/v2/quote-subscriptions` | portfolio.read |
| POST | `/api/v2/quote-subscriptions` | portfolio.write |
| DELETE | `/api/v2/quote-subscriptions` | portfolio.write |
| POST | `/api/v2/charts` | public |
| GET | `/api/v2/chart-series` | public |
| GET | `/api/v2/kline` | public |
| GET | `/api/v2/index-kline` | public |
| GET | `/api/v2/kline-sessions` | public |
| GET | `/api/v2/stock-detail` | public |
| GET | `/api/v2/search` | public |
| GET | `/api/v2/earnings` | public |
| GET | `/api/v2/rates` | public |
| GET | `/api/v2/indices` | public |
| GET | `/api/v2/company-profile` | public |
| GET | `/api/v2/settings/public` | public |

不提供旧 Web 登录会话合同、Cookie 会话管理、管理员写入、备份/导入导出、财务报表或 portfolio-series。券商目录（brokers）仍需 portfolio.read，本地模式券商使用本地库。

## 5. 原生账户安全

下表所有端点相对于 `/api/v2/auth`；读取需要 security.read，管理需要 security.write。开启二次验证后 code 可为当前TOTP或一次性备用码。错误密码/因素为HTTP403，不注销连接。

- GET email-verification → {email,verified,canRequest}，需要 read。
- POST email-verification/request，空 JSON → {ok:true,verified:false,retryAfter:60}（已验证则 verified:true）。需要 write。邮件包含既有 HTTPS /verify-email?token=... 链接；发送不标记已验证。
- POST email-verification/confirm {token} → {ok:true,verified:true,user}，需要 write；token 必须属于 Bearer 用户，绑定现有邮箱/密码且一次性。原生请求发出的邮件正文会显示43字符 token，可复制到原生输入框；现有网页链接确认后 App 用 GET 刷新。
- GET totp → {enabled,name,backupCodesRemaining}，read，不返回密钥或已有备用码。
- POST totp/setup {currentPassword} → {challengeId,secret,otpauthUrl,qrPng,expiresAt}，write；临时挑战10分钟、绑定账户和 grant，未确认不启用。
- POST totp/confirm {challengeId,currentPassword,code,name?} → {ok:true,enabled:true,backupCodes,reauthenticationRequired:true}，write；code 是新验证器首个 TOTP；成功撤销所有 Web 会话和 App grant。先一次展示 backupCodes，再清除匹配旧连接。
- POST totp/disable {currentPassword,code} → {ok:true,enabled:false,reauthenticationRequired:true}，write；code 为现有 TOTP/备用码，成功撤销所有会话/授权。
- POST totp/backup-codes {currentPassword,code} → {ok:true,backupCodes,reauthenticationRequired:boolean}，write；原备用码全部失效，明文只本次返回；通常不失效当前 grant，旧明文因子迁移导致安全戳改变时返回 true，按真实状态处理。
- GET passkeys → {keys:[{id,name,rpID,createdAt,lastUsedAt,backedUp}],registration:{supported:false,rpID,origin,reason}}，read。
- DELETE passkeys {id,currentPassword,code?} → {ok:true,reauthenticationRequired}，write；删除本人密钥，同时撤销来自该密钥的 Web 会话/App grant，当前 grant 若来自此密钥返回 true。
- POST passkeys/register-options、POST passkeys/register-verify：当前明确返回 503/50301（关联域名未核验），不得调用系统注册或宣称已支持；未来启用须单独验证部署并约定挑战合约。
- GET security-devices → {devices:[{id,kind:"web"|"app",name,createdAt:number|null,lastUsedAt:number|null,expiresAt,current,scope?}]}，read；App id 为 grant_id，Web id 为不可用来认证的摘要标识，原生连接下所有 Web 项 current=false。不返回令牌/hash/IP。
- DELETE security-devices {id,currentPassword,code?} → {revoked:true,reauthenticationRequired}，write；缺/外用户 id 为404；撤销当前 grant 时 true，客户端只清匹配 origin/grant。既有 Cookie /auth/devices 保持兼容。

40101/40102 表示登录/会话失效；权限不足返回40301/HTTP403，客户端可提供显式重新授权；当前密码错误40103/HTTP403、因子错误40104/HTTP403，不能退出 App；挑战过期40902/HTTP409；参数40001、限流42901、内部50001。事务失败不消费因子、不提交部分安全变更。

### 5.1 公共密码恢复

- POST password-reset/request {login,challenge?} → {ok:true,challenge,retryAfter:60,message}，对未知账号、未验证邮箱、邮件服务不可用等使用一致回执与随机 challenge。仅已验证邮箱实际异步发送验证码，限流与共享邮件预算沿用 Web。challenge 不放 URL。
- POST password-reset/verify {challenge,code} → {ok:true,token,expiresAt}，错误统一40003，不泄露账号；最多5次，5分钟期限，一次性消费验证码。
- POST password-reset/confirm {token,newPassword} → {ok:true,reauthenticationRequired:true}，一次性恢复凭证与改密/撤销全部会话同事务。成功仅清除发起恢复时仍匹配的本地连接。弱密码不消费 token。token 不放 URL，不记录日志/缓存。

原生新增通行密钥当前不可用，registration.supported=false，reason=associated_domain_unverified；不要仅因 Web 可注册就调用系统注册。列表和删除可用。成功后按 reauthenticationRequired boolean 清除匹配 origin / grant / apiVersion 的旧连接，不清除已经换入的新连接。备用码明文只展示一次。

## 6. 投资与行情示例

<details>
<summary>记录与总资产</summary>

GET `/api/v2/records?page=1&pageSize=20&market=US` 返回本人数组与 meta={page,pageSize,total,collectionRevision}，pageSize 上限100。后续页携带首个 collectionRevision，集合变化返回40902，应从第一页只读重取，不能合并不同版本的分页。GET records/{id} 返回本人单条记录；记录新增正整数 revision，数值空值仍为 `""`。

安全提交须发现 `auth/config → data.records_contract.version=1`，按所选 v2 的固定路径使用；旧载荷与信封仍兼容。新 POST 示例：

```json
{"requestId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","name":"苹果","code":"AAPL","market":"US","price":210.5,"cost":200,"qty":10,"group":"主账户","note":""}
```

PUT records/{id} 使用完整记录输入，另加 requestId 和读取到的 revision；DELETE 使用 JSON `{requestId,revision}`。price/qty 非负，cost 可为负数。记录、活动、集合版本与操作回执在同一事务提交；重复键返回40901、不再次写入，版本冲突40902，含成交历史的删除40903。安全提交成功 data 仍为已保存记录，DELETE 为 `{deleted:true,id,revision}`；meta={requestId,kind,recordId,revision,collectionRevision}。须核对回执再确认保存；失效401、有效连接缺范围403，旧 portfolio.write 授权可用、只读授权不自动扩大。

断开/超时/500 时仅 GET `/api/v2/records/operations/{requestId}` 查询。data={requestId,kind,recordId,state,code,message,record,deleted,revision,collectionRevision,createdAt,completedAt}；state=completed/failed，GET 成功不能当写成功。record 是原提交快照，删除时 null；404 仅为此刻没有已提交回执，不能断言无写入或自动重放。保持 v1/v2，不用 Cookie、刷新令牌或切版本重发写入；完整冻结字段见 [App 股票记录合约](app-records.md)。

App 与 Web records 为同账户同库。`GET /api/v2/search?q=...` 搜索已有证券，records 新增本人自选/持仓，不能新增全局证券目录；可选 watchGroupId 仅归属本人自定义组，group 是券商，qty 空/0 是自选、正数是持仓快照，不生成成交订单。

GET `/api/v2/overview?currency=USD` 返回持仓估值、现金与总资产。totalMarket 是持仓市值；totalAsset 包含现金。缺汇率或来源异常时金额可为null，并返回完整性与缺失币种，不能按1:1换算。

GET fire-settings → data={fire}；PUT 请求 `{fire,assetRecord?}` → data={ok:true,assetHistory}。v1 此资源的历史裸JSON仍保留，v2使用统一信封。simple-ledger 返回账本 data，PUT 部分字段合并；这些端点都共用本人数据。

</details>

<details>
<summary>批量行情与素材</summary>

POST `/api/v2/quotes` 或 charts，批量 items 最多100只：

```json
{"items":[{"id":"US:AAPL","market":"US","code":"AAPL"}]}
```

quotes data={quotes:{证券ID:报价}}，charts data={charts:{证券ID:分时}}。行情保持原币种金额、source / coverage 与缺失状态，不生成假报价。

GET `/api/v2/assets` 或 assets/lookup 读取目录/匹配图标。POST upload 只用于明确 profile.write 的本人头像，不开放公共素材管理员写入；multipart kind=avatar、file，最大5MiB并校验内容。图片URL按当前origin解析，公开资源不会授予个人资料权限。

</details>

### 用户行情订阅（v2）

两版 `auth/config` 的 `quote_subscriptions_contract` 声明固定 `/api/v2/quote-subscriptions`、读写 scope、支持市场、单次100只、每用户256只、七天空闲到期和90秒热需求。客户端先检查该能力；自动登记行情读取不需要额外请求。历史 K 线、分时、`stock-detail?view=history` 和订阅列表查询不登记或续期。

| 操作 | 请求 | 效果 |
| --- | --- | --- |
| 查看 | GET `/api/v2/quote-subscriptions`，可选 `?market=HK` | 仅返回本人未到期订阅，不续期 |
| 订阅/续期 | POST `/api/v2/quote-subscriptions`，`{"items":[{"market":"HK","code":"700"}]}` | 规范代码去重，更新本人期限，立即具备入池资格 |
| 取消部分 | DELETE 同路径，`{"items":[{"market":"HK","code":"00700"}]}` | 只移除本人所列需求 |
| 清空本人 | DELETE 同路径，`{"all":true}` | 只移除本人全部需求 |

只接受 App Bearer；GET 需 `portfolio.read`，POST/DELETE 需 `portfolio.write`，不增加旧授权范围。证券支持 US/HK/CN/JP/KR/ASSET；请求不携带记录ID、用户ID或金额，未知字段/市场/无效代码/超过100只为400，超过64KiB为413，超出本人256只为409且整批不写入。自动登记超过本人容量时只淘汰本人的最久未读订阅，不阻塞行情读取。

成功 `data={subscriptions:[{market:"HK",code:"00700",lastRequestedAt:1791014890000,expiresAt:1791619690000,state:"hot"}]}`；时间为 Unix 毫秒，`state` 为最近90秒仍有需求的 `hot` 或保留但暂停主动读取的 `dormant`，不代表报价新鲜度、交易所正在开市或强制实时推送。响应 `no-store, private`，不含其他订阅者及用户账户信息。

每个用户分别以最后真实请求时间计算七天期限，后台更新与列表查询不续期。取消、到期及删除账户只释放本人需求，其他用户或匿名读者仍需该证券时继续保留共享报价；取消不改变持仓、自选、订单或资金，下次实际行情读取会重新登记。已开始的共享报价读取允许完成，但结果不会重新创建已取消的订阅。订阅与到期清理持久化；重启后第一次认证需求恢复未过期条目，休眠证券不会因恢复而批量读取上游。共享调度仍限当前服务进程，多个服务器尚不统一源站任务。

### 6.1 个股详情

个股详情页（moomoo 风格：头部行情 + 4 列指标 + 多币种市值 + K 线）的数据统一走该接口，
Web 前端与 iOS App 消费同一份数据，移动端**无需自行做币种换算 / K 线聚合**。

### 请求

`GET /api/v2/stock-detail?market=US&code=AAPL`

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `market` | 是 | 市场代码：`US` / `HK` / `CN` / `JP` / `KR` |
| `code` | 是 | 股票代码（如 `AAPL`、`00700`、`600519`），仅允许字母数字 `._-` |

### 响应示例

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "market": "US",
    "code": "AAPL",
    "name": "AAPL",
    "currency": "USD",
    "quote": {
      "name": "AAPL",
      "price": 313.33,
      "change": 0.92,
      "changePct": 0.29,
      "open": 311.45,
      "high": 314.81,
      "low": 310.74,
      "prevClose": 312.41,
      "volume": 34437191,
      "amount": 10776446647,
      "pe": 35.93,
      "turnover": 1.3,
      "marketCap": 4569952165000,
      "time": "2026-08-07 16:00:01"
    },
    "marketCap": {
      "USD": 4569952165000,
      "HKD": 35850817739208.5,
      "CNY": 30836209228554,
      "SGD": 5853651728148.5,
      "JPY": 723606225806100,
      "KRW": 6470823768031750
    },
    "rates": { "USD": 1, "HKD": 0.1275, "CNY": 0.1482, "SGD": 0.7807, "JPY": 0.0063, "KRW": 0.0007 },
    "kline": [
      { "d": "2026-08-07", "o": 311.45, "h": 314.81, "l": 310.74, "c": 313.33, "v": 34437181 }
    ]
  }
}
```

### 字段说明

| 字段 | 说明 |
| --- | --- |
| `quote` | 实时行情（腾讯 / 新浪，含今开 / 最高 / 最低 / 昨收 / 成交量 / 成交额 / 市盈率 / 换手率 / 总市值）；暂无行情时 `null` |
| `marketCap` | 六币种市值（`USD` / `HKD` / `CNY` / `SGD` / `JPY` / `KRW`），本地币种为原始市值，其余按汇率换算；无市值（如部分 ETF）时为 `null` |
| `rates` | 对 USD 的汇率（缓存 + 兜底，见 `/api/v2/rates`） |
| `kline` | 日 K（前复权）：`d` 日期 `YYYY-MM-DD`、`o` 开、`h` 高、`l` 低、`c` 收、`v` 量（A股为手，其余为股）；美股 Yahoo 日线（拆股复权）→ 新浪兜底；港股 A股 日韩腾讯 fqkline，A股可兜底东财；少量基准优先富途，10 分钟缓存，最多 320 条 |

完整详情并行读取行情、汇率、K 线，响应等待三路结束；任一路失败只缺对应字段（`quote: null` / `marketCap: null` / `kline: []`），HTTP 仍返回 `code: 0`。

历史曲线使用 `GET /api/v2/stock-detail?market=US&code=AAPL&view=history`，仅返回 `{ market, code, kline }`，跳过实时行情、汇率及 ETF 市值查询。失败返回 HTTP 502 / `50002`，可立即重试。旧容器忽略 `view` 后仍返回完整详情，客户端只读取其中 `kline`，无需新增授权或切换连接。`includeKline=0` 继续用于完整详情的行情读取；`view=history` 时优先返回历史。

月收盘 `/api/v2/kline` 与旧版 `/api/kline` 共用同一数据与缓存；旧版保持 `{ closes }` 并截取最近 12 个月。两者使用规范化代码、有界缓存和在途请求合并；美股并行探测交易所，首个有效结果取消剩余探测，失败继续腾讯兜底。腾讯月线取收盘列而非开盘列；月份升序、去重并与价格一一对应。上游不可用或返回空历史时为 HTTP 502 / `50002`。
周 / 月 K 由客户端对 `kline` 聚合（周：ISO 周首日开 / 末日收 / 高低取极值；月：自然月同理）。

### 6.2 公司简况

Web“公司”页与 iOS App 共用同一份公司资料契约。

### 请求

`GET /api/v2/company-profile?market=US&code=AAPL`

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `market` | 是 | 当前首版支持 `US`；其他市场返回 `supported: false` |
| `code` | 是 | 股票代码，仅允许字母数字 `._-` |

### 响应示例

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "supported": true,
    "source": "SEC EDGAR",
    "company": "Apple Inc.",
    "symbol": "AAPL.US",
    "exchange": "纳斯达克全球精选市场",
    "founded": "1976",
    "industry": "电子计算机",
    "fiscalYearEnd": "9 月 26 日",
    "website": "https://www.apple.com/",
    "description": "苹果公司设计、制造和销售智能手机……",
    "address": "ONE APPLE PARK WAY, CUPERTINO, CA, 95014",
    "phone": "(408) 996-1010"
  }
}
```

资料按公司缓存 24 小时。`website`、`address`、`phone` 可能为空字符串；无法覆盖的成立年份返回 `—`。

### 6.3 分时走势

供 Web 行情板、持仓列表和 iOS 迷你走势图共用。一次最多请求 100 只股票，服务端会按市场选择数据源，并在主数据源缺失时自动回退；单只股票无数据不会导致整批请求失败。

### 请求

`POST /api/v2/charts`

```json
{
  "items": [
    { "id": "US.AAPL", "market": "US", "code": "AAPL" },
    { "id": "HK.00700", "market": "HK", "code": "00700" },
    { "id": "CN.600519", "market": "CN", "code": "600519" }
  ]
}
```

`id` 由客户端定义，并原样作为 `charts` 的键；建议使用稳定的 `市场.代码` 格式。`market` 支持 `US`、`HK`、`CN`、`JP`、`KR`、`SG` 等标准市场代码。

证券代码必须按字符串传递并保留前导零：A 股使用六位代码（如世纪华通 `002602`、五粮液 `000858`），港股建议使用五位代码（如腾讯 `00700`）。该规则也适用于 `/api/v2/quotes`，iOS 不应先把代码转换为整数。

迷你图可在请求体增加 `"sample": true`，每只证券最多返回 60 个点，保留首尾与分桶高低点；用于列表预览，不用于计算组合资产或详细分析。不传或为 `false` 时保留完整分时。旧容器忽略该字段时仍可解码完整图。客户端缓存必须区分完整图／迷你图及真实／演示来源。

### 响应示例

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "charts": {
      "HK.00700": {
        "date": "20260811",
        "points": [
          { "time": "09:30", "price": 552.5, "volume": 128400 }
        ]
      }
    }
  }
}
```

| 字段 | 说明 |
| --- | --- |
| `date` | 数据所属交易日；上游可能返回 `YYYYMMDD` 或 `YYYY-MM-DD`，客户端展示前应统一格式化 |
| `points[].time` | 交易所当地时间，格式 `HH:mm` |
| `points[].price` | 最新/收盘价 |
| `points[].volume` | 当前分钟成交量；上游缺失时为 `0` |

数据策略：

- 美股直接读取含扩展时段的 1 分钟行情，覆盖盘前、盘中、盘后（04:00–19:59，美东时间）。
- 港股、A 股优先读取主行情源；单只证券缺失时自动回退备用 1 分钟数据源。
- 日股、韩股、新加坡股在主源不支持时也会尝试对应交易所的备用代码。
- 未获取到走势的证券不会出现在 `charts` 中；iOS 应保留旧缓存或显示暂无走势，不要把整批响应视为失败。

批量行情 `/api/v2/quotes` 与旧 `/api/quotes` 可传 `"includeMarketCap": false`，跳过额外的 ETF 份额／基金规模补全；已有上游市值仍会返回。省略该字段保持完整报价，供个股详情和 ETF 排序使用。ETF 份额成功缓存 24 小时、失败冷却 6 小时；并发相同代码共用读取，市值按各调用者现价计算，单次补全最多访问 12 个不同证券。

`/api/v2/quotes` 和 `/api/v2/charts` 在客户端接受 gzip 且响应至少 1 KB、压缩可缩小时异步压缩，正确处理 `gzip;q=0`；信封和字段不变。响应为 `Cache-Control: no-store, private` 与 `Vary: Accept-Encoding`，请求 ID 不进入 HTTP 共享缓存，公开市场值只在服务端按证券共享。URLSession／浏览器自动解压。

超过 100 只应拆为最多两个同时进行的滚动批次。网络、限流或上游失败只影响本批，其他批继续返回。App 保留失败批的有效旧值，公开价格回退最长 10 分钟、分时最长 30 分钟，过期／上游旧图不续期；取消、来源切换、证书及权限错误直接结束，不用旧值掩盖。网页失败批保留原价，首帧快照与在途返回都校验记录 ID 对应的市场和代码，修改证券后不会恢复原证券的报价；后台停止未完成的读取。

服务端分时缓存 30 秒，行情结果共享 2 秒。列表页建议只请求当前可见证券（Web 当前每页 6 只）；iOS 前台活跃时建议每 30 秒刷新分时，进入后台或非交易时段停止轮询。

v1/v2 共用按市场分开的公共行情池。已认证的批量报价、资产总览和完整个股详情读取会自动登记本人证券需求；同一请求的重复记录与代码别名只计一次，第二次独立请求后入池。最近90秒仍有读取时按市场独立调度（现有时段判断为活跃时目标五秒，午休/闭市/周末六十秒，加密货币十秒），无人读取后休眠，下次读取恢复；连续七天无人请求自动释放，后台更新不续期。每市场独立最多256个活跃条目、一个在途批次、每批20只，首次/待准入需求最多1024只；容量满时优先释放同市场最久未读的休眠条目。公共报价池只保留市场和规范代码，价格不持久化，不共享用户持仓或账户金额。本人订阅存入私有数据库，首次认证行情或订阅读取恢复未到期需求；匿名需求仍为进程内记录。

七天是需求保留期限，不是报价有效期。活跃市场最多十秒、闭市最多六十秒、加密货币最多十五秒的同一时段池快照可先返回；其中超出两秒共享缓存的报价带可选 `cached:true`，保留真实 `time/source/session`，超龄或时段改变继续正常读取。总览的 `quoteStatus.cached` 包含这些记录，`pending` 包含已到期排队或进行中的池更新；原有一分钟总览兜底与缺失状态保持。市场时段判断不推断节假日或临时停市，实际报价时间仍以源数据为准。完整规则见 [资产总览与活跃行情池](api-spec.md)。

- **交易日**：按交易所当地日期计算。美股使用 `America/New_York`，港股与 A 股使用 `Asia/Shanghai`，不按设备时区切换。
- **单股盈亏**：`(最新价 - 昨收价) × 持仓数量`。
- **跨市场汇总**：先按本币计算，再用当前汇率换算到展示币种。
- **刷新**：首次拉取全部市场快照；之后在对应市场盘前、盘中、盘后及可用的美股夜盘每 30 秒刷新。进入后台或非交易时段停止轮询，保留最后有效值。

美股仍以**美东时间 20:00**归档前一盈亏周期；接着开始的20:00–04:00夜盘归入下一盈亏交易日期，跨午夜保持同一夜盘周期。预期夜盘从周日至周四晚开始，周五20:00后保持已结算至周日晚20:00；节假日及实际报价可用性另行核对，不以时钟标签认定实时开市。不得使用中国时间20:00或设备本地午夜切换美股盈亏日期。

- **返回字段**：`price`、`change`、`changePct` 为采用来源的报价与涨跌；来源可确认时附 `session: PRE | REGULAR | AFTER | OVERNIGHT` 及 `prevClose`。客户端按实际返回时段与时间判定，不能用请求时段重标报价。
- **涨跌基准**：`prevClose` 与 `change` 属于同一口径。盘前使用最近常规收盘；常规盘及盘后保留当日相对前一常规交易日收盘的涨跌；夜盘用富途实际 `overnight_change_val` 反推 `prevClose = price - change`，即该周期20:00前最近常规收盘，不借旧 `prev_close_price`。0涨跌仍是有效报价。
- **来源时间**：原样保留，支持秒和1–9位小数秒，例如 `2026-10-01 23:36:54.780`。无时区的美股时间按 `America/New_York` 解析；带偏移的ISO时间按其偏移解析，不按中国日期直接匹配夜盘盈亏日期。
- **夜盘回退**：富途只有同周期且具备实际夜盘价与涨跌基准才标记 `OVERNIGHT`；旧字段、缺字段或无效时间时保留原常规价、原时间及 `REGULAR`。当前Yahoo盘前/盘后图表的20:00末根点不算夜盘；其常规价只采用配对的 `regularMarketTime`，缺时间留空。
- **客户端**：两版行情共用服务和上述字段。缺少可确认的当期报价时继续保留持仓，本期金额显示 `—`，不填0、不隐藏股票、不用旧价算本期夜盘收益。个股夜盘可用性不同，完整规则见 [夜盘报价交接](overnight-quotes.md)。

美股 K 线会先规范化交易所后缀（例如 `SPCH.AM → SPCH`）。日 K 首选新浪，空数据时自动回退 Yahoo 日线；5 日分钟线同样在新浪缺失时回退 Yahoo 5 分钟线。客户端只消费统一的 `items` / `points`，无需识别上游，适用于新上市 ETF 与美交所证券。

### 6.3.1 全天与五日分时

单只证券的分钟序列，与上面的批量迷你图 `POST /api/v2/charts` 分开。v1、v2 分别为 `GET /api/v1/chart-series`、`GET /api/v2/chart-series`，权限 public。两版 `auth/config` 的 `chart_series` 为 `{version:1, path, markets:["US","HK","CN","JP","KR"]}`，`path` 跟随所读配置的版本。

`GET /api/v2/chart-series?market=US&code=AAPL&days=1`

`days` 只接受 `1` 或 `5`。`code` 为 1–40 位大写字母、数字、`.`、`_`、`-`。参数不符返回 40001。单地址每分钟 90 次、全站每分钟 500 次，超出返回 42901。真实分钟点不足两个时返回 50002。

`data` 为 `{market, code, days, source, coverage:{overnight}, points:[{date, time, price}]}`。`date` 是 `YYYY-MM-DD`，`time` 是 `HH:mm`，都按交易所时区：美股 `America/New_York`，港股 `Asia/Hong_Kong`，A 股 `Asia/Shanghai`，日股 `Asia/Tokyo`，韩股 `Asia/Seoul`。只保留实际观测到的正价格；不按日历补点，不用昨收填空，同一分钟出现不同价格时丢掉该分钟。

`days=5` 的美股只保留常规交易时段 `09:30`–`16:00`。`days=1` 的美股可以纳入前一当地日 `20:00` 起的点来选取本次交易日，点上的 `date` 仍是原始当地日；出现 `20:00` 及以后或 `04:00` 以前的点时 `coverage.overnight` 为 true，否则为 false。`days=1` 先读富途分钟，失败再读含盘前盘后的 Yahoo 1 分钟；`days=5` 读 Yahoo 5 分钟。同一证券和天数共享约 30 秒。北交所代码（`4`、`8`、`920` 开头）没有对应序列。

### 6.4 K 线时段

返回美股最近交易日 1 分钟分时数据，时间均为**美东时间**。Web 和 iOS 可按 `session` 字段直接筛选，无需自行推断时段。

### 请求

`GET /api/v2/kline-sessions?market=US&code=AAPL`

### 响应示例

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "market": "US",
    "code": "AAPL",
    "source": "Yahoo Finance extended hours",
    "coverage": {
      "pre": "04:00-09:29",
      "regular": "09:30-16:00",
      "after": "16:01-19:59",
      "overnight": false
    },
    "points": [
      { "date": "2026-08-07", "time": "09:30", "price": 311.45, "volume": 120451, "session": "REGULAR" }
    ]
  }
}
```

| `session` | 时间范围（美东） | 说明 |
| --- | --- | --- |
| `PRE` | 04:00–09:29 | 盘前 |
| `REGULAR` | 09:30–16:00 | 盘中 |
| `AFTER` | 16:01–19:59 | 盘后 |
| 夜盘 | 20:00–03:59 | 当前数据源暂不提供，`coverage.overnight=false` |

行情缓存 30 秒。夜盘暂不返回伪数据；iOS 应根据 `coverage.overnight` 将夜盘入口置灰。

### 6.5 自选股分组

自选股分组为服务端独立实体（`watch_groups` 表），记录通过 `watch_group_id` 归属，券商仍走 `records.group_name`（持仓显示），两者彻底解耦；Web 与 iOS 共享同一份分组数据。

### 分组模型

| 字段 | 说明 |
| --- | --- |
| `id` | 分组 id（`wg-*`） |
| `name` | 显示名称（市场分组可重命名，自定义分组重命名即时生效） |
| `icon` | 分组图标 URL（自定义分组相机上传，同时注册素材库 `type=group` 防清理丢失） |
| `sort` | 展示顺序（`reorder` 批量写入） |
| `visible` | `-1` 自动（空分组隐藏）/ `0` 隐藏 / `1` 显示 |
| `kind` | `market` 内置市场分组（美股/港股/A股/新加坡/日股/韩股，不可删除，动态按市场过滤） / `custom` 用户自定义 |
| `market` | `kind=market` 时的市场代码 |

### 接口示例

**GET /api/v2/watch-groups** —— 列表（首次访问自动播种市场分组 + 迁移旧数据；`sort` 升序）
```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "groups": [
      { "id": "wg-abc123", "name": "美股", "icon": "", "sort": 0, "visible": -1, "kind": "market", "market": "US" },
      { "id": "wg-def456", "name": "科技", "icon": "/uploads/asset/group/科技.png", "sort": 6, "visible": -1, "kind": "custom", "market": "" }
    ]
  }
}
```

**POST /api/v2/watch-groups** —— 新建自定义分组
```json
// 请求体
{ "name": "核心持仓" }
// 成功响应（重复名称返回 40901「分组已存在」）
{ "code": 0, "message": "ok", "data": { "group": { "id": "wg-xyz789", "name": "核心持仓", "icon": "", "sort": 7, "visible": -1, "kind": "custom", "market": "" } } }
```

**PUT /api/v2/watch-groups/{id}** —— 更新（字段可选：`name` 重命名 / `icon` 图标 / `visible` 显隐）
```json
// 请求体：重命名 + 显隐
{ "name": "核心持仓", "visible": 1 }
// 请求体：上传 / 清除图标（icon 传空字符串 = 清除）
{ "icon": "/uploads/asset/group/科技.png" }
// 成功响应
{ "code": 0, "message": "ok", "data": { "group": { "id": "wg-xyz789", "name": "核心持仓", "icon": "", "sort": 7, "visible": 1, "kind": "custom", "market": "" } } }
```

**DELETE /api/v2/watch-groups/{id}** —— 删除自定义分组（清空记录归属 + 图标素材；市场分组返回 40001「市场分组不可删除」）
```json
{ "code": 0, "message": "ok", "data": { "deleted": true } }
```

**POST /api/v2/watch-groups/reorder** —— 整体排序（body 传全量分组 id，按数组顺序写入 `sort`）
```json
// 请求体
{ "order": ["wg-abc123", "wg-xyz789", "wg-def456"] }
// 成功响应
{ "code": 0, "message": "ok", "data": { "updated": 3 } }
```

**POST /api/v2/records/group-assign** —— 批量分配 / 移出分组
```json
// 请求体（groupId 传空字符串 = 移出分组；仅可分配到 custom 分组）
{ "ids": ["r-001", "r-002"], "groupId": "wg-xyz789" }
// 成功响应
{ "code": 0, "message": "ok", "data": { "updated": 2 } }
```

**约定**
- 全部接口需登录（`Authorization: Bearer fat_<App access token>` ，不接受 Cookie），未登录返回 `40101`；限流 `42901`。
- 分组数量（count）由客户端用记录计算：市场分组 = `records.market` 匹配数，自定义分组 = `watch_group_id` 匹配数，接口不额外返回。
- 分组图标上传：`POST /api/v2/watch-groups/{id}/icon`（multipart `file`），返回 `{ code: 0, data: { group } }`。服务端校验登录、分组归属及图片内容，完成图标存储和素材注册；不需要再次 PUT。公共素材上传仍仅管理员可用。
- 素材库「分组图标」分类只展示非券商自定义分组（有 `type=broker` 同名图标的券商分组走「券商图标」分类）。

### 行为约定

- 添加股票自动进入「全部 + 对应市场」；市场分组是动态过滤（按 `records.market`），自定义分组才是显式归属（按 `records.watch_group_id`）。
- 删除自定义分组：清空该分组下所有记录的 `watch_group_id`（一条 SQL），并删除图标素材。
- 旧版 `?filter=G:名称` / `M:US` URL 自动迁移到分组 id；分组不存在时回退「全部」。
- 旧 localStorage 分组配置（`fire:watch-groups:v1`）首次加载时一次性同步到服务端并清除。

### 6.6 交易与订单

订单是可审计的成交凭证；持仓记录是订单执行后的最新快照。普通交易只追加订单，录入错误通过专用更正接口修改并重算账本。Web 的持仓一级页只展示组合，点击股票进入二级详情后再执行交易、查看该股票订单。iOS 可直接复用以下接口。

订单录入错误可通过 `PUT /api/v2/orders/{id}` 留痕更正。服务端会按成交时间重放该股票全部已成交订单，重新计算每笔成交后的数量、成本、已实现盈亏以及当前持仓；若更正后任意时点出现超卖，则整次修改回滚并返回 `40001`。

### 查询单只股票订单

```http
GET /api/v2/orders?recordId=r-aapl&scope=today&limit=200
Authorization: Bearer fat_<App access token>
```

- `scope=today`：按 `tradedAt`（成交时间）归入本地时区当日成交；`history`：按成交时间早于当日；`all`：全部（默认）。`createdAt` 仅表示订单记录写入时间，不参与“当日订单”归类。
- `recordId` 可选；传入后只返回当前用户该条持仓的订单。
- `limit` 为 `1...5000`，默认 `200`。

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "scope": "today",
    "recordId": "r-aapl",
    "orders": [{
      "id": "o-123",
      "recordId": "r-aapl",
      "market": "US",
      "code": "AAPL",
      "name": "苹果",
      "side": "buy",
      "status": "filled",
      "qty": 10,
      "price": 210.5,
      "fees": 1,
      "amount": 2105,
      "realizedPnl": null,
      "positionQtyBefore": 20,
      "positionCostBefore": 192.05,
      "positionQtyAfter": 30,
      "positionCostAfter": 198.366667,
      "broker": "长桥证券",
      "note": "分批建仓",
      "tradedAt": "2026-08-12T02:30:00.000Z",
      "createdAt": "2026-08-12T02:30:01.000Z"
    }]
  }
}
```

### 执行交易

```http
POST /api/v2/orders
Content-Type: application/json
Authorization: Bearer fat_<App access token>

{
  "recordId": "r-aapl",
  "side": "sell",
  "qty": 5,
  "price": 220,
  "fees": 1.5,
  "tradedAt": "2026-08-12T10:30:00.000Z",
  "note": "分批止盈"
}
```

成功返回 `{ order, position }`。

| 项目 | 计算规则 |
| --- | --- |
| 买入成本 | 按原持仓成本额、本次成交额与费用加权 |
| 卖出后成本 | `(卖出前数量 × 卖出前成本 − 卖出数量 × 成交价) ÷ 剩余数量` |
| 已实现盈亏 | `(成交价 - 卖出前成本) × 数量 - 费用` |
| 精度 | 成交后成本保留 3 位小数，后续持仓盈亏使用该可见成本 |

- 卖出采用摊薄 / 保本成本：亏损卖出提高剩余成本，盈利卖出降低成本，累计回款超过投入时可为负数。
- 卖出费用仅计入已实现盈亏，不重复计入剩余成本。
- 订单返回 `positionQtyBefore`、`positionCostBefore` 及成交后快照，供审计与重放。
- 超卖返回 `40001`；订单写入与持仓更新在同一数据库事务内完成。

### 删除历史订单

```http
DELETE /api/v2/orders/o-123
Authorization: Bearer fat_<App access token>
```

成功返回 `{ deletedId, position }`。服务端删除目标订单后，会从该股票第一笔成交前的基准持仓开始重放剩余订单，重新计算每笔订单快照和当前持仓；若删除会令后续任一卖出订单超卖，则整次删除回滚并返回 `40001`。该操作不可撤销，客户端应仅在历史订单页提供，并在执行前二次确认。

---

## 7. 动态与分页

feed.read读取本人帖子和分组，feed.write管理分组、订阅、指示、生成、喜欢/隐藏和讨论。两版发现新增可选 `feed_contract:{version:1,groups_path,subscriptions_test_path}`；路径使用被选择版本，修订号不改变API版本。完整冻结合约见 [App新闻动态](app-feed-news.md)，App本轮只选news组，不纳入people原帖；default也可能是people，先读groups再选择。

GET feed 的 limit=1–50，cursor 为不透明游标；资金列表使用 limit / offset，记录使用 page / pageSize，不能把所有接口当同一种分页。POST feed/groups `{name,mode:"news"}` 新建；PUT feed/groups/{groupId} `{name,revision}` 改名并保留指示、订阅、开关和间隔。POST feed/subscriptions/test `{name,url}` 只测试公开RSS/Atom，不保存；实际订阅通过当前组preferences保存，最多8项。

PUT feed/preferences：`{instructions,revision,enabled?,intervalMinutes?}`，revision冲突HTTP409；POST feed/refresh 空JSON启动任务，读取 jobs/{jobId} 的状态，完成后再读取帖子。POST posts/{postId}/discussion：`{text}`，1–2000字符，失败不保存半个讨论。

jobId 格式 fj- 加24位小写hex，postId 格式 fp- 加24位小写hex。读取后只应用仍匹配 origin / grant / apiVersion 的结果，离开页面或进入后台暂停轮询；超时写入结果不确定时先重新读取，不重发写请求。

## 8. 兼容与接入检查

- 旧连接保持v1，新 App 连接固定使用v2，服务器不支持时提示升级；旧客户端和浏览器继续使用原接口。
- auth/me 的 data 直接是 User；scope 与 capabilities 反映实际 grant，不因版本号自动开启安全编辑。
- 需要 profile/feed/security 写权限时明确重新授权；不要根据账号管理员角色放大 App 能力。
- 金额、订单、资金、汇率与分页业务含义沿用现有服务。同一账号在Web与App读取同源数据。
- HTTP返回不能证明已部署所有版本；先读取实际发现，不向发现字段给出的任意地址发送凭据。


## 9. 三地全年休市日历

新增 App 功能统一使用 v2；休市日历没有 v1 端点。Web 与 API 共用 `lib/marketCalendar.ts` 的年度安排，不建立另一套账户或行情数据。

### 请求和认证

- 单市场：`GET /api/v2/market-calendar?market=US&year=2026`
- 三市场批量：`GET /api/v2/market-calendar/batch?year=2026`

- 单市场接口 `market` 必填，精确大写 `CN` / `HK` / `US`，不可重复。
- `year` 必填，四位整数 2000–2100，不可重复；仅 2026 已核实。合法但未收录年份返回 HTTP 200、未知覆盖状态，不猜测交易日。
- 批量接口仅需 `year`，固定返回 US/HK/CN，传入 market 或 markets 返回参数错误；不提供 v1 批量端点。
- 两个接口均公开只读，可匿名调用，无新增 scope。Cookie 不提供身份；显式 Bearer 必须是有效 App access token。异源 Origin、无效 Bearer 即使携带缓存校验也拒绝。
- 错误使用 `{code,message}`：参数错误 HTTP 400 / 40001；认证、来源沿用 v2 规则。仅 GET，其他方法不支持。
- `GET /api/v1/auth/config` 和 `/api/v2/auth/config` 的 `data.market_calendar` 均以 path 指向固定 `/api/v2/market-calendar`，batch_path 指向固定 `/api/v2/market-calendar/batch`，包含 `api_version:2`、`access:"public"`、schema/data 版本、市场、时区、交易所和 verified_years。


#### auth/config 能力字段完整示例

以下 JSON 是 `data.market_calendar` 对象本身，两版 auth/config 使用同一对象，字段名与类型保持一致。`markets` 为数组；`schema_version` / `api_version` 为整数；`calendar_version` 为字符串；`verified_years` 为整数数组。

```json
{
  "path": "/api/v2/market-calendar",
  "batch_path": "/api/v2/market-calendar/batch",
  "api_version": 2,
  "access": "public",
  "schema_version": 1,
  "calendar_version": "2026-10-02.1",
  "markets": [
    {
      "market": "CN",
      "name": "A 股（沪深）",
      "time_zone": "Asia/Shanghai",
      "exchanges": [
        "SSE",
        "SZSE"
      ],
      "verified_years": [
        2026
      ]
    },
    {
      "market": "HK",
      "name": "港股",
      "time_zone": "Asia/Hong_Kong",
      "exchanges": [
        "SEHK"
      ],
      "verified_years": [
        2026
      ]
    },
    {
      "market": "US",
      "name": "美股",
      "time_zone": "America/New_York",
      "exchanges": [
        "NYSE",
        "NASDAQ"
      ],
      "verified_years": [
        2026
      ]
    }
  ],
  "temporary_closures": "unknown"
}
```

### 响应

成功为 `{code:0,message:"ok",data:{...}}`（message 仅展示，不用它判断状态）。data 完整字段：

| 字段 | 含义 |
|---|---|
| schemaVersion | 整数，当前 1；字段结构版本，区别于接口 v2 |
| calendarVersion | 字符串，当前 `2026-10-02.1`；数据修订版本 |
| market / marketName | 市场代码与展示名称 |
| timeZone / year | IANA 市场时区与所请求年份 |
| coverage | status=verified/unknown、from/to、verifiedYears、exchanges、verifiedAt（未知年份 null）、basis=official_annual_schedule、temporaryClosures=unknown |
| sources | id、title、url、publishedAt（无官方日期则 null）、verifiedAt；未知年份为空数组 |
| days | 全年按当地日期升序的每一天，包括周末；闰年 366 天 |

`days` 的单日示例（港股半日市）：

```json
{
  "date": "2026-12-24",
  "weekday": 4,
  "isWeekend": false,
  "status": "half_day",
  "isTradingDay": true,
  "name": "圣诞节前夕",
  "reason": "official_schedule",
  "actualTradingStatus": "unknown",
  "close": {
    "continuous": "12:00",
    "auction": {"earliest":"12:08","latest":"12:10","appliesTo":"CAS_securities"}
  },
  "sourceIds": ["hkex-2026","hkex-hours"]
}
```

- `date` 是交易所当地日历的 `YYYY-MM-DD` 字符串，不是 UTC 午夜时间戳。`weekday` 为 0=周日至6=周六，`isWeekend` 仅陈述星期事实，不能替代 status。
- status：trading=年度计划交易日；weekend=周末休市；holiday=节假日休市（与周末重合时优先）；half_day=计划半日市；unknown=未确认。
- isTradingDay：trading/half_day 为 true；holiday/weekend 为 false；unknown 为 null。name 为节日/半日市名称或不确定说明，其他为 null。
- reason 为 official_schedule / unverified_year / temporary_uncertainty；若维护时确认某天安排存在临时不确定性，unknown 覆盖年度安排，isTradingDay=null、close=null。当前没有临时停市信息流。
- **所有 actualTradingStatus 都是 unknown**。这是年度计划，不是当前开市检测；coverage.temporaryClosures=unknown。不要将 trading 解释为正在交易，不据此判断个股停牌。
- close 仅半日市有值。US continuous=13:00、auction=null，时区 America/New_York，夏令时由 IANA 规则处理。HK continuous=12:00；CAS 适用证券随机在12:08–12:10结束，不能把12:10当作所有证券的固定收市。CN 无半日安排。其他状态 close=null。
- sourceIds 对应 sources.id；未知年份 sources/sourceIds 均为空，即使日期落在周末也不宣称其已核实休市。

### 三市场批量响应

同样使用 `{code:0,message:"ok",data}`。`data` 字段：

| 字段 | 类型 / 含义 |
|---|---|
| schemaVersion | 整数，当前 1 |
| calendarVersion | 字符串，年度数据修订版本，与单市场相同 |
| year | 整数，所请求年份 |
| calendars | 对象，固定含 US / HK / CN 三个键，每个值是上文定义的完整 MarketCalendar，与对应单市场接口 data 深度一致 |

访问方式为 `data.calendars.US.days`、`data.calendars.HK.days`、`data.calendars.CN.days`，每个市场保留自己的 `market`、`timeZone`、`coverage`、`sources`、`days`。批量不会把所有日期混为一个 days 数组。未知年份的三个对象均保持 coverage.status=unknown、isTradingDay=null。

“全部”视图优先一次请求批量；收到后按市场拆入年度缓存。切到单市场可复用同一市场对象，无须再次请求。若批量端点尚未部署，明确检测后并行读取三个单市场端点，禁止退回 v1 或以批量失败猜测休市。

批量返回同一年度数据版本下的完整三市场实体，没有部分成功格式。认证和缓存规则与单市场相同，无新增 scope。

### 缓存与 iOS 使用

HTTP `Cache-Control: public, max-age=300, must-revalidate`，`ETag` 含 schemaVersion/calendarVersion/请求模式/市场/年份，单市场和批量及不同年份互不混用，`Vary: Origin, Authorization`。发送 If-None-Match 可返回无正文304，保留缓存实体；请求参数、数据修订或 schema 变化必须区分缓存。错误不缓存。

缓存键至少包含站点 origin / API v2 / 请求模式 / market / year；批量实体另外以 batch / year 保存，不能把单市场的 ETag 复用于批量；返回仅应用到仍匹配请求上下文的日历。iOS 自行使用原生模型，不导入 Web TypeScript 模块。点选市场时只展示该市场，优先复用缓存，无缓存再请求；用户选择「全部」时按相同当地 date 字符串汇总三份数据，保留每个市场自己的状态、时区与来源；休市用所选市场图标、half_day 加金色圆点、unknown 显示紫色圆点及未确认。年切换及快速连点不能显示上一年的旧结果。

保持现有纽约时间20:00盈亏归档周期及业务规则。日历仅辅助识别计划休市，不改持仓、账本、盈亏计算或报价新鲜度判断；未知安排不自动触发业务写入。

### 核实范围与来源

首版覆盖 2026 年 SSE / SZSE 现货股票（A 股沪深，不含北交所）、SEHK 证券市场、NYSE / Nasdaq 常规现金股票交易。不覆盖期权、盘前盘后、个股停牌及临时停市。

- [上交所休市安排](https://www.sse.com.cn/disclosure/dealinstruc/closed/)
- [深交所2026年安排](https://www.szse.cn/disclosure/notice/general/t20251222_618087.html)
- [HKEX 2026年安排](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2025/ce_SEHK_CT_075_2025.pdf)
- [HKEX 证券交易时段](https://www.hkex.com.hk/Services/Trading-hours-and-Severe-Weather-Arrangements/Trading-Hours/Securities-Market)
- [NYSE 交易假期](https://www.nyse.com/trade/hours-calendars)
- [Nasdaq 交易假期](https://www.nasdaq.com/market-activity/stock-market-holiday-schedule)

2026 计划交易天数（含半日）：沪深242、港股247（半日3）、美股251（半日2）。美股7月2日正常，7月3日休市；民用调休补班周末不转成交易日。

后续年度须逐交易所核对后登记，并提高 calendarVersion；结构不兼容时提高 schemaVersion。首版只支持一个已核实年度，切换其他年份明确显示未知。

### Web 与 App 的市场选择

单市场请求必须指定单个 `market=US`、`HK` 或 `CN`，响应中的 `data.market` 和全部 `days` 只属于该市场，不混入另一个市场的休市或半日市。切换市场时复用对应市场年度缓存，无缓存再请求；状态筛选由客户端依据 `days[].status` 完成，年度 API 保留完整日期网格。

Web 示例：`/global?section=calendar&market=HK&month=2026-12&status=half_day`。`status` 为 `closed`、`half_day` 或 `unknown`；`closed` 匹配全天休市（`holiday` 或 `weekend`），不改变 API 日期状态。不提供时显示该市场全部日期。再次点击当前状态取消筛选。刷新直接读取 URL，不先显示另一市场。年月合并为 `month=YYYY-MM`，选中日期只记 `day=24`；默认状态省略。旧 calYear/calMonth/calDay/calStatus 地址继续读取，下一次操作转换为精简形式。Web 的 `market=ALL` 仅表示前端三地汇总，单市场 API 不接受 ALL；全部视图使用批量端点或分别请求 US/HK/CN 后汇总。


## 个人资源库

冻结合约 1 与字段、分页/排序、类型、限额、结果查询、私有下载、永久删除回执见 [App 个人资源库](app-resource-library.md)。`resource_library` discovery 出现后才启用；resources.write 必须包含 resources.read，基础登录范围保持原样。


## 分步账户验证与邮件模板

邮件六位验证码30分钟有效，验证后修改凭证5分钟一次性有效，成功撤销全部登录与App授权。完整请求与发现字段见 `docs/native-account-change-contract.md`。

| 方法 | 路径 | 授权 |
| --- | --- | --- |
| GET | `/api/v2/auth/mail-templates` | public |
| POST | `/api/v2/auth/password-change/verify` | security.write |
| POST | `/api/v2/auth/password-change/confirm` | security.write |
| POST | `/api/v2/auth/email-change/request` | security.write |
| POST | `/api/v2/auth/email-change/verify` | security.write |
| POST | `/api/v2/auth/email-change/confirm` | security.write |


<details>
<summary>App 账户交易与独立现金核对（2026-10-13）</summary>

同源 auth/config 新增 account_trading；v1/v2 共用交易预览、提交、改单、明确行情观察及持久回执。新交易须 orders.write，批量撤单须 orders.cancel，旧授权不扩权。本机定投、文档、发帖、标注和偏好保持本机边界。内部记账不向外部券商下单、不承诺后台执行。完整路径与权限见同源发现的固定声明；原生适配器同时核对仓库 docs/app-account-trading.md 合同。

### 预览与提交

先 GET trading，捕获 accountId、snapshotRevision 及对应持仓 recordRevision。版本是服务端金融输入的 SHA-256，行情变化不会改变它；记录、声明、订单状态、现金流水和附加单状态变化会使旧预览失效。只能提供本人已存在、已声明 cash_equity/etf 且未声明退市的证券。未知数量／成本／现金不得补零。数量、价格、费用为有限 JSON number，至多八位小数，单笔金额上限 10^12；这只是内部记账单位，不冒充交易所最小手数。

示例（占位 ID／版本由实际读取替换）：

```json
{
  "requestId": "00000000-0000-4000-8000-000000000001",
  "accountId": "本人账户ID",
  "recordId": "本人证券ID",
  "recordRevision": 1,
  "snapshotRevision": "实际读取的64位十六进制版本",
  "side": "buy",
  "mode": "record",
  "orderType": "limit",
  "qty": 2,
  "price": 10,
  "fees": 0,
  "tif": "gtc",
  "session": "REGULAR",
  "tradedAt": "2026-10-13T01:30:00.000Z",
  "note": ""
}
```

side 为 buy/sell/dividend；dividend 仅 actual record，不能附加单。mode=record 必须提供已发生、带时区且不早于该证券已记录成交的实际时间；日期不得归一化为其他日。缺历史基线时不重写过去成交，先核对历史顺序；mode=order 禁止 tradedAt。orderType 为 limit/market，tif 为 day/gtc；session 为 REGULAR/EXTENDED，仅 US 支持扩展时段。费用必须本人明确登记，包括明确填写 0；feeSource=owner_recorded、feeBreakdown=null，不假造佣金或购买力。港股通 record 另提供正 settlementAmount，即券商实际 CNY 实付／实收净额（含费用），不是当前 FX 换算。

preview 不写业务数据，返回金额、费用、原币、净结算额、现金／数量／摊薄成本前后值和其他待执行单占用。费用、数量和价格或账户输入变化后必须重新预览。pending 占用在每次实际成交前再核对，同一 OCO 组只占一次；没有融资、卖空或部分成交。API 金额与 Web 共用既有摊薄成本和现金记账，不套用本机不同的成本策略。

改单确认使用发现的 `amend_preview_path`：POST `trading/orders/{orderId}/preview`，请求与 PUT 相同并提供 orderRevision。服务端只读核对本人最新 pending API 主单及原证券／渠道身份，排除被修改订单本身的占用，继续保留其他委托占用，返回 orderId/orderRevision。修改提交复用同一校验；新建 preview 不接受 orderRevision，不能冒充改单预览。 API 主单项提供 attachmentInputsAvailable 及 attachments（原确认输入，null 表示明确未设置）；子单和旧订单不提供完整配置证明。改单编辑必须先还原全部比例、逐腿类型／委托价／费用、时段及有效期，不能从尚未生成的子单反推或默默清空原配置。

submissions 在同一事务核对 grant、账户、快照、证券版本、现金和数量，再写订单、持仓、资金流水、附加单元数据和回执。record 原子登记真实成交，订单项 executionModel=owner_recorded_fill；order 创建 pending，executionModel=explicit_quote_observation，不在提交时猜测市价成交。清仓保留明确数量 0，允许核对后再次买入；缺失数量仍拒绝，不推断为 0。回执只保留本次变动及必要核对状态，不重复存整份账户历史。PUT 改单提供同一交易输入及最新 orderRevision；仅支持尚未成交的 API 主单，保留 ID／订单号／原创建时间。确认时间单独记录，旧报价不能用于改后委托。已成交历史不经旧订单接口删除或重写；同一证券存在 API 成交后，旧接口也不能通过更正早期订单重放并改写这些回执，Web 隐藏对应入口。

## 明确行情观察与附加单

新 API 条件单与旧惰性结算隔离；读取账户、列表或旧订单页均不能使它成交。仅 App 当前允许执行时 POST observations，body 为 requestId/accountId/snapshotRevision/orderRevision/recordRevision；服务端独立取得同证券真实行情，不接受客户端价格。来源仅 futu/tencent/yahoo；必须有可解析交易所时间（含腾讯斜杠／紧凑日期）、保存或改单后报价、最多30秒且非未来、有效价格和明确 REGULAR/PRE/AFTER 时段。未知、夜盘、过期、失效账户或缺输入不能成交。没有后台自动执行承诺，未观察到的期间不回溯成交。当日有效到期由明确观察请求确认。

attachments 可选，结构为 `{takeProfit?,stopLoss?,session,tif}`，至少一项；每项 `{percent,orderType,limitPrice?,fees}`，percent 在0与100之间，market 不接受 limitPrice，limit 缺委托价时采用实际触发价。每笔子单的费用必须明确提供。主单全额成交后才按真实成交价建立相反方向、同成交数量的子单；止盈／止损共享 parentOrderId。限价子单触发后保留已触发状态，不能因价格再次跨越触发点而丢失激活。任一子单全额成交，同次事务撤销待执行的另一侧。订单返回 attachmentRole、parentOrderId、revision 和真实状态；不假称外部券商已经收到或执行。

## 现金核对与流水

GET cash 返回本人 accountId/snapshotRevision、独立原币现金来源与完整性、已存资金流水及 pagination。查询只接受 limit（1–200，默认100）、offset（非负整数）、currency、snapshotRevision；后续分页沿相同快照，变化为40902，重新读取第一页。transactionSource=stored_fund_ledger，ordersCashSource=filled_trade_orders；旧成交尚无存储的自动流水时，读取不补写，独立余额仍按真实成交核算。

POST cash 为 `{requestId,accountId,snapshotRevision,currency,balance,note?}`；balance 为本人核对的该币种合计现金，含银行与既有现金来源，不能当某个券商独立子账户。核对只追加 adjustment 差额，保留名称和原流水；数值没有变化也保存一次确定回执。当前来源不完整、版本冲突或差额不可核对时拒绝，不从总权益／股价反推余额。市场现金拆分仍不可用。

## 回执、失败与生命周期

所有写请求只发送一次，requestId 为小写 UUID，与证券声明及撤单共用本人操作命名空间；跨版本重复为40901，不能重放。成功信封 data 为 `{requestId,accountId,kind,state,code,message,data,completedAt}`，kind 为 submit_trade/amend_trade/observe_trade/reconcile_cash/cancel_orders。确定业务冲突返回相应错误并保存 state=failed/data=null 回执；存储异常完整回滚，不伪造成功。

请求超时、断网、返回后台或401时，不刷新并重放写入；只用原 requestId 查询 operations。查询404不等于可以自动重发，须重新读取并由本人确认新请求。grant/origin/apiVersion/account/cache 代次变化取消旧请求与草稿消费，迟到结果不覆盖新账户；成功写入或明确失败后重新读取真实账户状态。普通读取可以沿原 token 刷新合并规则，新写入不得自动刷新重发。

备份恢复：普通 JSON 迁移升级为格式 v2，保留港股通 account_market、实际 settlement_currency/settlement_amount，仍接受旧 v1；资金重建与导入同一事务。含 API 交易元数据的账户不使用旧 JSON 导出或覆盖恢复，发现声明 portable_json_transfer 不支持；请使用保留所有表的完整数据库备份。原账户回执与条件单不能在迁移中被删除或降成旧惰性执行单。

验收：tests/app-asset-orders.cjs、tests/app-trading.cjs 使用独立 SQLite、真实 v1/v2 路由和授权，禁止向真实账户写测试成交、现金或条件单。生产镜像更新后，再检查同源 auth/config 和实际 buildSha；App 原生适配器、手机安装与真实外部券商执行不能由服务端回归代替。


</details>

## 个人券商记账账户

沿当前本人App授权独立保存账户、私有图标及操作回执；与共享 `/brokers` 目录分离，无法借此获得管理员权限。能力、CAS、持仓group关联、改名及图标限制见[冻结合约](native-broker-accounts-contract.md)。

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/broker-accounts/cash` | portfolio.read |
| GET | `/api/v2/broker-accounts/{accountId}/cash` | portfolio.read |
| GET | `/api/v2/broker-accounts/{accountId}/cash/entries` | portfolio.read |
| POST | `/api/v2/broker-accounts/cash/preview` | portfolio.write |
| POST | `/api/v2/broker-accounts/cash/submissions` | portfolio.write |
| POST | `/api/v2/broker-accounts/{accountId}/unbindings` | portfolio.write |
| POST | `/api/v2/broker-accounts/{accountId}/bindings` | portfolio.write |
| GET | `/api/v2/broker-accounts/{accountId}/connection` | portfolio.read |
| PUT | `/api/v2/broker-accounts/{accountId}/holding-source` | portfolio.write |
| PUT | `/api/v2/broker-accounts/{accountId}/connection` | portfolio.write |
| DELETE | `/api/v2/broker-accounts/{accountId}/connection` | portfolio.write |
| POST | `/api/v2/broker-accounts/{accountId}/statements/preview` | portfolio.write |
| POST | `/api/v2/broker-accounts/{accountId}/statements/fetch` | portfolio.write |
| POST | `/api/v2/broker-accounts/{accountId}/statements/apply` | portfolio.write |
| GET | `/api/v2/broker-accounts/presets` | portfolio.read |
| GET | `/api/v2/broker-accounts` | portfolio.read |
| POST | `/api/v2/broker-accounts` | portfolio.write |
| GET | `/api/v2/broker-accounts/{accountId}` | portfolio.read |
| PUT | `/api/v2/broker-accounts/{accountId}` | portfolio.write |
| DELETE | `/api/v2/broker-accounts/{accountId}` | portfolio.write |
| GET | `/api/v2/broker-accounts/{accountId}/icon` | portfolio.read |
| POST | `/api/v2/broker-accounts/{accountId}/icon` | portfolio.write |
| DELETE | `/api/v2/broker-accounts/{accountId}/icon` | portfolio.write |
| GET | `/api/v2/broker-accounts/operations/{requestId}` | portfolio.read |

个人账户持仓使用稳定 `brokerAccountId`；IBKR Flex配置、上传/读取预览及确认导入详见 [官方账单合约](native-broker-statements.md)。

个人券商账户显式返回 `holdingSource:manual|official`；官方接管须预览后 `takeOverOfficial:true`，切回手动为 holding-source PUT，保留配置并作废旧预览。官方离线不自动降级；所有持仓/交易入口受数据库互斥约束。

## 原生个人主页账户同步

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/personal-profile` | portfolio.read |
| PATCH | `/api/v2/personal-profile` | profile.write |
| GET | `/api/v2/personal-profile/background` | portfolio.read |
| POST | `/api/v2/personal-profile/background` | profile.write |
| GET | `/api/v2/personal-profile/operations/{requestId}` | portfolio.read |

仅本人App连接，私有背景/简介/性别，字段PATCH、revision及UUID回执与首次迁移详见native-personal-profile.md。

买入时可按显式发现的 `account_trading.buy_target` 选择本人手动券商目标，预览只读、提交原子建仓／加仓并记账，详见 [原生交易合约](app-account-trading.md#买入时选择个人券商账户buy_target-v12026-10-18)。旧recordId、scope和UUID回执不变。

个人券商cash_ledger提供按币种期初、外部入出金、只读归属总览和流水，资金预览/提交沿portfolio.read/write与原券商UUID回执；[实际资金合约及能力边界](native-broker-cash-contract.md)。

现金归属总览通过cash_ledger.account_overview显式发现，在既有GET broker-accounts/cash请求include=accounts，一次返回完整本人账户/版本化图标、现金快照及总账分解；仅portfolio.read，严格100账户界限，旧summary和金融写入不变。完整字段见 [资金合约](native-broker-cash-contract.md#一次性账户归属总览account_overview-v1)。

## 通知渠道

能力由 `auth/config.social_channels` 声明。字段与 v1 相同，不含 Webhook 或令牌。

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/social-channels` | portfolio.read |

## 股价提醒

能力由 `auth/config.price_alerts` 声明，详细合同与部署配置见 [股价提醒通知](native-price-alert-notifications.md)。

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/api/v2/price-alerts` | portfolio.read |
| GET | `/api/v2/price-alerts/operations/{requestId}` | portfolio.read |
| POST | `/api/v2/price-alerts/operations/{requestId}` | portfolio.write |
| POST | `/api/v2/price-alerts/telegram-link` | portfolio.write |

### 企业微信个人提醒扩展

沿 `price_alerts.wechat` 显式发现，客户端使用 `X-Alcor-Price-Alerts: wechat-v1` 协商第四渠道。原 operations/{requestId} 支持 wechat_start（单成员 recipient）、wechat_confirm（challengeId/verificationCode/enabled）及 wechat_disconnect，均核对 channelRevision；旧三渠道回执兼容。验证码5分钟、最多6次错误，服务端密钥不下发。详情见 [股价提醒通知](native-price-alert-notifications.md)。

### 飞书、Discord 与 QQ 个人提醒扩展

沿 `price_alerts.messengers` 显式发现。客户端使用 `X-Alcor-Price-Alerts: messengers-v1` 才看到 feishu、discord、qq，并保留 wechat；`wechat-v1` 仍只有四渠道，无此请求头仍只有三渠道。操作名为 `feishu_start|confirm|disconnect`、`discord_*`、`qq_*`，收件人分别是单个 open_id 或邮箱、Discord 用户 ID、QQ openid。验证码、次数、限流和密钥规则与企业微信个人提醒相同。详情见 [股价提醒通知](native-price-alert-notifications.md)。


### Account-scoped App consent

Discovery: native_login.account_consent={version:1,path:"/api/v2/auth/consent",authentication:"current_grant",scope_source:"account_client"}. GET requires a live App Bearer and returns apiVersion/version/client_id/user_id/grant_id/scope/revision. This scope describes account approval, not current-device access.

POST accepts only client_id and revision. The transaction checks the live grant and latest approval revision (409 on conflict), then issues an independent device grant with scope equal to the union of current access and account approval. The response is the complete permissions authenticated receipt with replaces_grant_id; unchanged grants return status="unchanged" and the GET descriptor. Responses are private,no-store. Invalid or late receipts must not replace a connection. See docs/native-account-consent.md for lifecycle and migration details.


### Account content synchronization

`account_sync` discovery version 1 fixes `/api/v2/account-sync`, `/api/v2/app-state`, `/api/v2/app-state/operations/{requestId}`, 15-second foreground cadence, `patch_only:true` and `automatic_mutation_replay:false`. Namespaces are only `watch` and `fees`; device appearance, credentials and arbitrary preferences are excluded.

GET account-sync returns `{version,userId,epoch,revisions}`. Owner-scoped transactional revisions cover profile, portfolio, watch groups, broker configuration, alerts, resources, feed, settings and account consent. Changes are signals to re-read the original authorized endpoint; counters never confer access to data or mutations. Lazy tables attach tracking before their first write.

GET app-state requires `namespace=watch|fees` and returns `{version,userId,namespace,fields:{key:{revision,value}}}`. Deleted fields retain a null value and a revision. POST requires `{requestId,namespace,changes:[{key,revision,value}]}`; only changed keys are submitted, and all key versions must match in the same transaction. Disjoint edits merge. Same-key conflicts retain the winning data and produce a stored conflict receipt; there is no last-writer overwrite. Successful receipts contain a partial snapshot of the affected keys. Receipts are recovered only by original UUID; a repeated UUID with different body is rejected.

Watch fields use JSON-array paths for hidden/pinned/memberships/orders/notes/aliases. They never create, delete or move a financial record. Fee plan JSON is transported as original base64 bytes to preserve Decimal precision; active plans require the current owner's broker account and cannot overlap effective periods. Sync does not alter historical order fees, cash or profit. Responses are private,no-store and require a live App Bearer; Cookie and another account cannot substitute.

### 个股详情快照指标（quotes 可选字段）

`POST /api/v2/quotes`（v1 同源）每条行情可包含 `detailMetrics: { currency, time, source, turnoverRate, peTtm, pe, marketCap, dividendYieldTtm }`。字段缺失或 null 为未知；换手率／股息率均为百分数值（0.27 表示 0.27%），PE 为倍数，市值为 currency 原币绝对金额。指标保留自身快照 `time`／`source`，扩展报价兜底替换现价时不重写指标观察时间；不表示历史蜡烛当时的估值。

富途只在 `equity_valid=true` 时输出正股 TTM PE、普通 PE、TTM 股息率与总市值；不以普通 `pe_ratio`、净资产或 ETF AUM 补造。腾讯沿已有 f39 普通 PE 合同输出 `pe`，不标为 TTM，不把含糊的市值字段或估算字段提升为已核实数据。App 优先 `peTtm`，仅有 `pe` 时显示无 TTM 上标的市盈率；仅旧服务无该对象且明确富途／腾讯来源时可沿原 `pe` 合同显示普通市盈率。Yahoo 缺少该对象时不补造。旧 `pe`／`marketCap` 行为保持兼容；`includeMarketCap` 的 ETF 估值补齐不写入 `detailMetrics`。新 App 只消费该可选对象，旧服务缺失时安静显示未知，无额外上游请求。

数据口径：[富途快照字段](https://openapi.futunn.com/futu-api-doc/quote/get-market-snapshot.html)。


### 持续委托执行（2026-10-26，continuous-v1）

请求头 `X-Alcor-Order-Execution: continuous-v1` 协商 `account_trading.background_execution=true` 和 `continuous_orders.version=1`。无请求头保持旧声明、旧手动观察协议；不改写旧客户端的授权或暗中迁入旧委托。新版提交／改单原子保存确认时的授权连接，已有未绑定委托须重新预览并确认，保留原订单号。内部记账，不向外部券商下单。

生产服务 instrumentation 启动5秒扫描，最多64笔，持久扫描顺序及30秒跨进程租约；读取页面不触发成交。网络后重新核对本人、同一 grant、权限、安全版本、证券身份、订单版本、持仓及资金；失败保留委托并展示原因。新鲜报价不得早于确认时刻，不接收陈旧、未来、未知来源、夜盘或非约定时段，不回溯此前触价。日单按既有交易所日期到期，GTC不跨日过期；无行情同样检查到期。附加单继承授权，触发后的限价继续等待委托价，成交后同事务撤销另一侧。稳定请求UUID与持久回执、状态CAS阻止双进程或手动观察重复成交。

订单项增加可选 `continuousExecution` 与 `executionStatus`，分别表示已绑定持续执行和当前原因；旧接口路径、权限、executionModel字段保持。授权失效不自动换用另一设备grant；需本人重新确认。测试／开发／构建不自动启动金融worker，验收仅调用隔离数据库tick。
