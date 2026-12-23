# 阶段 3 · 可靠性细节

状态：待执行
前置：阶段 0（`src/gg_api/` 已拆分）
预计：1 天
行为变化：有——突发并发会排队；新增 503 busy；turn 记录多 `queue_ms`

---

## 0. 目标

三件事：给 LLM 调用加全局并发上限；超时能按层归因；额度不被重复扣。

## 1. 全局 LLM 并发上限（本阶段主项）

现状：完全没有并发控制，10 个请求同时进来就 10 路打 DeepSeek（会 429 与拖慢全部）。

做法：

- `api_config.json` 增 `max_concurrent_asks`（默认 4），可被环境变量
  `GAMEGUIDE_MAX_CONCURRENT` 覆盖（`state.py` 里读一次）。
- 信号量挂在 app 上（沿用现有 `web.AppKey` 写法，`app.py`）：
  `SEM_KEY = web.AppKey("ask_semaphore", asyncio.Semaphore)`，
  在 `create_app()` 里 `asyncio.Semaphore(max_concurrent_asks)` 建好。
  测试每个请求新建 app → 每个 app 拿自己的信号量，互不串。
- 获取位置：`handle_ask` 与 `handle_ask_stream` 在 `quota.consume()` 之后、
  调 `state.ask` / `state.ask_stream` 之前 `await`：
  - 非流式：**必须在事件循环里 `await sem.acquire()`，再 `asyncio.to_thread(ask, ...)`**
    （不能在线程里取信号量——那样阻塞的是线程池）。
  - 排队超时：`queue_timeout`（新配置项，默认 30s）到点没拿到 →
    `quota.refund()` + `503 {"error": "当前排队较多，请稍后重试", "code": "busy"}`；
    流式则先回 429 类 JSON 不开 SSE（与额度用尽同一处理方式）。
  - 等待时长写进 turn 记录：`queue_ms`（整数，未排队为 0）。
- 可观测：`/api/status` 增 `concurrency: {"max": 4, "waiting": N}`（等待队列长度用
  计数变量维护，`finally` 里减回去，异常路径也要减）。
- 不做：不拒绝超限（排队而不是拒服务）；不做按 IP 的并发配额。

设计取舍（为什么排队、为什么先扣额度再排队）：

- 线上突发主要来自手机端断连重试与少数同时在线，峰值是秒级的——30s 内能消化的
  突发不该变成用户可见失败，所以默认排队，只有排队也消化不了才回 503 busy。
- 「先 `quota.consume()` 后 `acquire()`」是为了让超额用户**快速失败**：若先排队再扣
  额度，已超限的用户要白等 30s 才收到 429；先扣额度则超额立即返回，不占队列位置。
  代价是排队超时需要 `quota.refund()` 兜底，这条路径由 §4 测试第三条钉住。

## 2. 超时分层

API 层现在有的：`request_timeout`（120s，非流式）、`stream_timeout`（240s，流式）、
`keepalive_s`（8s）。本阶段补：

| 层 | 现有 | 本阶段 |
|---|---|---|
| 排队 | 无 | `queue_timeout`（30s）→ 503 busy（§1） |
| 检索 | 无 | 归 Mac 侧（见下） |
| 单次 LLM 调用 | 无 | 归 Mac 侧（见下） |
| 单轮总时长 | `request_timeout` / `stream_timeout` | 不动 |

**Mac 侧待办**（不阻塞本阶段，写进 `docs/MAC_SIDE_TASKS.md`，原文如下）：

```
### API 层演进 Phase 3 配套（服务器侧 2026-12-19 提出）
- ChatOpenAI 传 request_timeout 与 max_retries（graph.py:325 附近），避免单次调用无限等
- meta 增耗时分解：retrieval_ms / llm_first_token_ms / llm_total_ms（AgentState 要声明 key，
  否则透传会被静默丢弃——有前车之鉴）
- 工具调用报错时的重试与降级路径（AI_APPLICATION_ENGINEERING_PLAN.md Phase 4 条目）
```

API 层预留：`turn_record` 增 `queue_ms`（本阶段写入）；`retrieval_ms` / `llm_ms`
等 Mac 侧 meta 到位后再透传，`report.py` 读到就聚合、读不到不算。

## 3. 额度幂等（P2，可选，先不做）

目标：前端断连重试不重复扣额度。做法（若做）：

- `AskRequest` 允许客户端带 `turn_id`（仍按 `TURN_ID_RE` 校验）。
- 服务端查 `sessions.turns`：同 `(client_id, turn_id)` 已有行 →
  - 已有 `answer` → 直接回已存答案，不扣额度；
  - `answer` 为空（在途）→ `409 {"error": "该请求正在处理", "code": "in_flight"}`。
- 不带 `turn_id` 时行为完全不变（现有前端不受影响）。

评估：收益发生在断连重试场景（线上有，但比例小），成本是并发去重与状态判断的边界，
建议等阶段 1 的契约落地后单独排期，**不要与 §1 混在一个提交里**。

## 4. 测试与验收

新增 `tests/test_concurrency.py`（用假 `ask` + sleep，不调真 LLM）：

- 并发 6 个请求、上限 4：观测到的最大同时在跑数 ≤ 4；
- 排队时长 > 0 且写进了 turn 记录的 `queue_ms`；
- `queue_timeout` 到点 → 503、`code == "busy"`、额度已退回（quota 计数不变）；
- `/api/status` 的 `concurrency.waiting` 在请求结束后回到 0；
- 异常路径（假 ask 抛异常）也不泄漏信号量和 waiting 计数。

收口：

```bash
cd /data/learning/agent
.venv/bin/python -m pytest tests/ -q      # 全绿，数字只增不减
```

本机真实冒烟（配 1 并发上限 + 5 个并发真请求，最省额度）：

```bash
for i in 1 2 3 4 5; do curl -s -o /dev/null -w "%{http_code} %{time_total}\n" -X POST -H 'Content-Type: application/json' -d '{"question":"空洞骑士 螳螂爪怎么拿"}' 127.0.0.1:8765/api/ask & done; wait
```

结果（省不省钱、多久）记进本文件 §5。这一跑会消耗 5 次额度，确认额度够再跑。

## 5. 执行记录

| 日期 | 项 | 结果 |
|---|---|---|
| — | — | 待执行 |

## 6. 不做

不做多进程限流共享（内存限速重启清零，写进已知限制）；不做额度预占/租约；
不做 LLM 重试（属 Mac 侧）；不改前端。
