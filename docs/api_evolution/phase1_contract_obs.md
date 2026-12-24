# 阶段 1 · 契约与可观测

状态：待执行
前置：阶段 0（`src/gg_api/` 包已存在）
预计：1–2 天
行为变化：只增字段、不改旧字段；错误体形状统一；新增路由与日志

---

## 0. 目标

五件事，各自独立可提交：

1. 请求/响应有模型（`schemas.py`，pydantic v2，已在依赖里）。
2. 错误体统一，加全局异常处理器。
3. `request_id` 贯通日志与 turn 记录。
4. `/healthz` 与 `/readyz` 两个探针。
5. `/metrics` Prometheus 指标端点（§5，企业可观测实践）。

## 1. 请求与响应模型

新增 `src/gg_api/schemas.py`。校验失败**仍返回 400 + `{"error": ...}`**（不改 422）：
前端把 `error` 文案当一条回答渲染，改状态码会破兼容。

| 端点 | 请求模型 | 响应模型 |
|---|---|---|
| `POST /api/ask` | `AskRequest`: `question: str`（非空，strip 后）、`history: list[dict] \| None`、`client_id: str \| None`、`session_id: str \| None` | `AskResponse`: `answer, elapsed, quota, turn_id, session_id, client_id` |
| `POST /api/ask/stream` | 同 `AskRequest` | SSE（模型化 `DoneEvent` / `ErrorEvent` / `TokenEvent` / `MetaEvent` / `ProgressEvent` 的 `type` 与字段） |
| `POST /api/feedback` | `FeedbackRequest`: `turn_id`（`TURN_ID_RE`）、`rating ∈ {1,-1}`、可选 `question, game, route, comment` | `{"ok", "turn_id", "rating"}` |
| `GET /api/sessions` | query：`client_id`（必填）、`limit`（1–50，默认 10） | `{"sessions": [...], "degraded"?: true}` |
| `GET /api/sessions/{id}` | query：`limit`（1–200，默认 50） | `{"session_id", "game", "progress", "n_turns", "last_active", "turns"}` |
| `DELETE /api/sessions/{id}` | query：`client_id`（必填） | `{"deleted": bool}` |
| `POST /api/hit` | **保持 text/plain 解析**（博客侧为避开 CORS 预检特意如此）；解析出的 dict 再用模型校验 | 恒 204 |
| `GET /api/quota` | — | `QuotaStatus`: `{date, count, remaining, limit, ...}`（照 `DailyQuota.status()` 现有键） |
| `GET /api/status` | — | `{status, version, uptime, quota}` |

要求：

- 每个 `routes/*.py` 的 handler 里删掉 `try: body = await request.json() except JSONDecodeError`
  与 `body.get(...)` 这类手写解析，改成 `AskRequest.model_validate(payload)`；
  捕获 `ValidationError` → `400 {"error": <第一条错误的人话版本>, "code": "bad_request"}`。
- 响应用 `model_dump()`，字段名与现在逐字一致（前端不动）。
- 模型集中放 `schemas.py`，阶段 4 直接拿来当 FastAPI 的 body 参数。

## 2. 统一错误体与异常处理器

新增 `src/gg_api/errors.py`（或并入 `middleware.py`）：

```
{"error": "人类可读文案", "code": "<机器码>", "request_id": "<12 位 hex>"}
```

错误码沿用现有状态码不动：

| 现状 | 状态码 | code |
|---|---|---|
| 无效 JSON / 问题不能为空 / turn_id 无效 / rating 非法 / 缺 client_id | 400 | `bad_request` |
| session not found（含已隐藏/过期） | 404 | `not_found` |
| 限速触发 | 429 | `rate_limited` |
| 每日额度用尽 | 429 | `quota_exhausted` |
| session store 不可用 | 503 | `store_unavailable` |
| 排队超时（阶段 3） | 503 | `busy` |
| 请求超时 | 504 | `timeout` |
| 未捕获异常 | 500 | `internal` |

- 加一个全局中间件（包住 `cors_middleware`）：`except web.HTTPException: raise`；
  其它异常 → `logger.exception` + 500 统一体；**不得把堆栈或路径回给前端**。
- 保持 CORS 头在两个中间件下都存在（外层顺序要实测）。
- `_store_unavailable()` / `_session_not_found()` 改成调统一的 `error_response(request, ...)`。

## 3. `request_id` 与结构化日志

- 中间件：`request_id = request.headers.get("X-Request-Id") or uuid4().hex[:12]`，
  存 `request["request_id"]`，响应头回 `X-Request-Id`。
- `turn_record` 增字段 `request_id`（**只增**；`scripts/analysis/report.py` 读不到就当无）。
- 访问日志改成一行 JSON（logger 名 `gameguide.access`）：

```json
{"ts":"2026-12-20T12:00:00+08:00","lvl":"info","req":"a1b2c3d4e5f6","turn":"9f8e7d6c5b4a",
 "ip":"203.0.113.0","q_len":12,"route":"agent","game":"baldurs_gate3","status":200,
 "ms":17420,"queue_ms":0,"quota_left":37}
```

- 字段固定：`ts/req/turn/ip(前两段，与 turn_record 同口径)/q_len/route/game/status/ms/quota_left`。
- 流式的 `ms` 记到 `done` 事件写出为止；断连记 `status="client_gone"`。
- 现有 `print` 请求行（`[HH:MM:SS] ip | question | 12.3s`）换成这条 logger 输出；
  `print` 里的 emoji 汇总行可以保留（给人看），但错误路径一律走 logger。
- 不做：不引 structlog/loguru（标准库 `logging` + `json.dumps` 够）；不加日志采样。

## 4. `/healthz` 与 `/readyz`

`routes/health.py`：

- `GET /healthz`：进程活着就 200。

```json
{"ok": true, "version": "<git describe>", "uptime_s": 12345}
```

- `GET /readyz`：检查表见下，全过 200，任一不过 503，body 都是
  `{"ok": bool, "checks": {"store": true, "quota": true, "disk": true, "vectors": true}, "warm": bool}`

| 检查 | 判据 | 失败 |
|---|---|---|
| `store` | `store` 能读（沿用 `init_session_store` 与一次只读查询） | 503 |
| `quota` | 配额文件父目录可写（`os.access(..., os.W_OK)`） | 503 |
| `disk` | `data/` 所在文件系统剩余 > 200MB（`shutil.disk_usage`，与 `sysstat` 同源） | 503 |
| `vectors` | 至少一个 `games/*/vectorstore/` 目录存在；`warm` 表示 `state` 里首次检索已发生过（没有就返回 false，不影响 200） | 200 但 `warm=false` |

- 为什么拆两个探针而不是一个：`/healthz` 是给容器/守护进程做自愈依据的（进程活着
  就 200），`/readyz` 是给人和网关看依赖就绪的。两者必须分开——磁盘满、向量库缺失
  这类故障重启容器治不了，健康检查若探的是 readyz，容器会被反复重启陷入恢复循环
  （阶段 5 §2 的 HEALTHCHECK 因此只用 `/healthz`）。
- 两个端点与 `/api/status` 一样公网可达；只回布尔与版本，**不含路径、磁盘具体字节数、
  用户名**（回给外部的最小信息）。
- 探针本身必须永远不抛异常：任何检查内部 try/except → 记 false。

## 5. Prometheus /metrics（企业可观测实践）

`GET /metrics`：用 `prometheus_client`（新增依赖，纯 Python、单进程、零外部服务）
暴露 RED 指标，先只出四类：

| 指标 | 类型 | 说明 |
|---|---|---|
| `http_requests_total{route,method,status}` | Counter | 请求量（RED 的 R/E） |
| `http_request_duration_seconds{route}` | Histogram | 耗时分布，桶 0.5/1/2/5/10/30/60（LLM 特性决定桶偏大） |
| `ask_in_flight` / `ask_queue_waiting` | Gauge | 阶段 3 的并发计数直接复用，本阶段先恒 0 占位 |
| `llm_call_duration_seconds` | Histogram | 等 `src/rag_agent/` 的 meta 耗时分解到位后接，先不埋 |

约束：

- **路由标签必须用路由模板**（`/api/sessions/{session_id}`），禁止用实际路径——
  否则每个 session id 生成一条时间序列，label 爆炸会把指标内存打爆。
- 与 `/healthz` 同级挂在 8765，公网可达：只含计数与分布，无敏感信息。
- 埋点放进 request_id 中间件顺手做（计时从 request 进来到响应发出），
  不为指标单加一层中间件。
- **先不接 Grafana**：指标本身是资产，攒一周数据后可接 Grafana Cloud 免费档做面板
  （独立小任务，不阻塞本计划）；本地不自建 Grafana（内存红线）。

测试加两条：`/metrics` 返回 200 且含 `http_requests_total`；发过一条
`/api/sessions/abc123` 请求后指标里没有出现 `abc123`（label 用的是路由模板）。

## 6. 测试与验收

新增 `tests/test_api_contract.py`（约 12 条）：

- 字段缺失的 ask 请求 → 400，`code == "bad_request"`，body 有 `request_id`；
- `/api/feedback` rating 非法 → 400 `bad_request`；turn_id 非法 → 400；
- 错误体三键齐全（error / code / request_id）；
- `request_id` 回显在响应头，且写进了 `data/turns/*.jsonl` 的该行；
- 带 `X-Request-Id` 请求时原样回显；
- 未捕获异常路径 → 500 且 body 里没有 traceback 字样；
- `/healthz` → 200；`/readyz` 正常 200；`monkeypatch` 掉 store → 503 且 `checks.store == false`；
- SSE 仍能正常消费（复用 `test_api_handlers.py` 的假 `ask_stream`）。

收口命令：

```bash
cd /data/learning/agent
.venv/bin/python -m pytest tests/ -q       # 585 + 新增，不得少
curl -s 127.0.0.1:8765/healthz; curl -s 127.0.0.1:8765/readyz
```

文档：

- 更新本文件状态行与新增用例数；
- 在 `README.md` §9 执行记录里填一行。

## 7. 不做

不改 SSE 协议（事件类型与字段不动）；不改前端；不给配额/限速加 Redis；
不把 `api_config.json` 换成 env-only（阶段 0 的 `load_config` 保持原样，只补类型校验）；
不接 OpenTelemetry / Prometheus。

## 8. 附：契约先行详解（2026-12-24，配合 server/ 沙箱实践）

**契约** = 接口的形状，精确到字段级：端点、方法、请求参数与类型、响应结构、
错误形状与状态码。它是 server 与 client 之间的「法律文本」。

**为什么先行**

1. **契约是迁移的验收标准**：换掉框架后凭什么说「行为不变」？靠契约固化成代码后，
   新旧实现对同一组请求字段级一致——「协议不变」从口号变成 CI 里能跑的检查。
2. **契约是协作界面**：前端在另一个仓库，不读后端代码，照 `AskResponse` 字段名渲染。
3. **写模型逼你先把数据想清楚**：`question` 允许空吗、`history` 缺省是 `[]` 还是
   `None`——这些决定发生在写逻辑之前，而不是出 bug 之后。

**FastAPI/pydantic：一份模型、三个用途（单一事实来源）**

- `body: AskRequest` → 入站校验：不符合模型的请求到不了 handler；
- `response_model=AskResponse` → 出站校验 + **过滤**：多塞的内部字段会被剥掉，
  实现细节不会意外泄漏出契约边界；
- 两个模型 → 自动生成 OpenAPI（`/docs`），模型变文档跟着变，永不漂移。

校验规则的分层：类型/必填是形状检查，放字段声明；`strip`、拒空白这类带语义的
规则放 `@field_validator`——集中、可测，handler 里不留一行校验代码。

**契约即承诺，默认行为撞上承诺时承诺赢**：FastAPI 对校验失败默认返回 422，
而我们对前端的承诺是 400 + `{"error": ...}`（前端把 error 当回答渲染）。
必须显式注册 `RequestValidationError` 异常处理器把 422 翻译成 400
（落地见 `phase4_fastapi_migration.md` 检查表「校验错误」一条）。

企业语境对应 **contract-first / API-first development**：先评审契约、再写实现、
用契约测试守住实现不偏离。
