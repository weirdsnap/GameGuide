# 阶段 4 · FastAPI 迁移

状态：待执行（前置阶段 0 与阶段 1）
预计：2–3 天
行为变化：无（协议不变，唯一目标是换壳）

---

## 0. 为什么放在最后

阶段 0 把 handler 变薄、阶段 1 把请求响应模型化之后，迁移只剩三层替换：
路由注册、依赖注入、测试客户端。先做那两步再迁，工作量减半，且能用「协议不变」
当验收标准。**本阶段不加新功能、不修旧 bug**（发现的问题单独立项）。

## 1. 依赖与入口

为什么是 FastAPI 而不是别的壳：ASGI 原生，SSE/流式是一等支持（aiohttp 的写法能
平移）；pydantic 是其一等公民，阶段 1 的 `schemas.py` 直接当 body 参数用，契约零改写；
`/docs` 自动生成接口文档，补上现状「19 个路由只能读代码」的缺口。

- `requirements.txt` 增：`fastapi>=0.115,<1.0`、`uvicorn>=0.30,<1.0`；
  测试侧 `asgi-lifespan>=2.1`（见 §3，ASGITransport 不跑 lifespan）。
- 入口保持 `python api_server.py`（`api_server.py` 薄入口不变），
  `main()` 里改成 `uvicorn.run(app, host=..., port=...)`；systemd 的 `ExecStart` 不用动。
- `create_app() -> FastAPI`，`sys.path` 处理沿用现状（`src/` 已在路径里）。

## 2. 逐条对齐检查表（迁移时逐项打勾）

路由（19 条，路径与方法一字不改）：

```
POST /api/login            POST /api/ask              POST /api/ask/stream
GET  /api/status           GET  /api/quota            GET  /api/stats
POST /api/feedback         GET  /api/feedback/stats
GET  /dashboard            GET  /api/dashboard/summary   GET /api/dashboard/turns
GET  /api/dashboard/feedback  GET /api/dashboard/blog    GET /api/dashboard/system
POST /api/hit
GET  /api/sessions         GET  /api/sessions/{session_id}
POST /api/sessions/{session_id}/reset      DELETE /api/sessions/{session_id}
```

- [ ] **SSE 协议不变**：先写 `: open\n\n`；无事件时每 `keepalive_s`（8s）写
      `: keepalive\n\n`；事件类型与字段照搬 —— `token{content}`、
      `progress{phase,tool,round,elapsed}`、`meta{...}`、`error{content, quota?}`、
      `done{elapsed,quota,turn_id,session_id,client_id}`。
- [ ] **断连**：aiohttp 靠写入抛 `ConnectionResetError`；FastAPI 里改成
      每轮循环检查 `await request.is_disconnected()` → 取消上游 task，并保持
      「断连后不 refund、标 partial 落库」的现有语义。
- [ ] **总超时**：`stream_timeout`（240s）包住整个生成器；`keepalive_s` 的
      `asyncio.wait_for` 取事件写法照搬。
- [ ] **429 语义**：限速 `rate_limited`、额度用尽 `quota_exhausted` 都是 429 + JSON
      （流式也不开 SSE）；错误体三键（阶段 1 契约）。
- [ ] **校验错误**：覆盖 `RequestValidationError` → 400 + `{"error","code":"bad_request","request_id"}`，
      默认 422 形状不能漏到前端。
- [ ] **CORS**：以现有 `cors_middleware` 为准改成 FastAPI 中间件
      （`CORS_ORIGIN` 环境变量、`*` 默认）；不要再叠 Starlette 的 `CORSMiddleware`
      （两层会重复响应头）。
- [ ] **看板闸门**：`dashboard_denied` 照搬（`request.client.host` 在回环 + 三组代理头
      皆无 + 总开关）；经 Caddy 的请求仍须 404 而不是 403（不暴露存在）。
- [ ] **客户端 IP**：`trusted_proxies` 逻辑照搬（`request.client.host` 替代 `request.remote`）。
- [ ] **uvicorn 参数**：`proxy_headers=False`（X-Forwarded-For 的信任与解析只由应用层
      `_client_ip` 做，不允许 uvicorn 再改写一层，理由见 §8）。
- [ ] **后台任务**：`cleanup_loop` / `metrics_loop` 用 `lifespan`（asynccontextmanager）
      启动与取消，等价于现在 `on_startup/on_cleanup`。
- [ ] **`/api/hit`**：仍读 `text/plain` 原始 body、恒 204、限速器照旧。
- [ ] **500**：全局异常处理器，日志给堆栈、响应不给。
- [ ] **`/docs` 与 `/openapi.json`**：默认只许回环访问（复用看板闸门），
      经代理的请求 404 —— 接口清单不要变成公开面；本地演示可用。
- [ ] **依赖注入的边界**：只把纯函数做成 `Depends`（client_ip、request_id、body 校验）；
      额度消耗与退款**保持显式写在 handler 里**（退款与 route 语义耦合，塞进依赖反而难读）。

## 3. 测试改造

- 7 个用到 `create_app` 的文件 + `tests/api_helpers.py`：`TestServer` →
  `httpx.AsyncClient(transport=ASGITransport(app=...), base_url="http://test")`。
- ASGITransport 不跑 lifespan：用 `asgi_lifespan.LifespanManager`（或测试里手动调
  `app.router.startup()`），保证 cleanup/metrics 两个任务照常起停。
- `conftest.py` 的隔离 fixture 目标仍是 `gg_api.state`（阶段 0 定的约定，沿用）。
- 585 条一条不许删；改完数字与迁移前一致（加新增用例）。

## 4. 发布与回滚

- 分支 `feat/api-fastapi`；全绿后一次合并，不双框架并存。
- 部署前在本机 loopback 冒烟（新增 `scripts/deploy/smoke_api.sh`，一次跑完）：
  `/api/status`、`/api/quota`、`/healthz`、`/readyz`、`/api/sessions?client_id=test`、
  `/dashboard` 本机 200、带 `X-Forwarded-For` 的 `/dashboard` 与 `/docs` 均 404、
  一次非流式 ask、一次流式 ask（看 `: open` 与 `done`）；
  外加一次**流式中途断连**（curl 收到若干 token 后 Ctrl-C），确认上游 task 被取消、
  turn 记录按「断连后不 refund、标 partial」的现有语义落库——
  `request.is_disconnected()` 在 Starlette 下对静默断连的探测不如 aiohttp 写抛异常
  直接，必须实测过才算数。
- 回滚：`git revert` 合并提交 + `systemctl restart gameguide-api`，30 秒内回到旧版本。
- 上线后盯 24 小时：`GET /api/dashboard/summary`（错误比例、p90 耗时）与
  `data/turns/*.jsonl` 里有无异常字段缺失。

## 5. 验收

```bash
cd /data/learning/agent
.venv/bin/python -m pytest tests/ -q          # 全绿，数字只增不减
bash scripts/deploy/smoke_api.sh 127.0.0.1:8765
```

外加：`/docs` 能打开（本机）、19 条路由与文档 §2 完全一致、CI 转绿。

## 6. 做完之后的收尾

- 更新 `README.md` 的架构段（单进程 aiohttp → FastAPI + 依赖注入的分层描述）。
- 迁移稳定后评估从 `requirements.txt` 移除 `aiohttp`（先全仓 grep 确认无残留引用，
  包括 `tests/` 与 `scripts/`）——镜像里不该背着一个不再用的框架。
- 更新 `docs/AI_APPLICATION_ENGINEERING_PLAN.md` Phase 5 勾选与本计划总纲 §9。
- 博客素材：ch14 生产化外壳可以写这一路的取舍（为什么不先换框架、为什么单进程、
  为什么 SSE 不能省账），比「我换了个框架」有内容。

## 7. 明确不做

多 worker（内存限制）、gunicorn、uvicorn `--reload`（生产）、
把 SQLite 换成网络数据库、给 `/docs` 开公网、改检索链路。

## 8. 关键实现决策（2026-12-23 评审补充）

**uvicorn 运行参数**

```python
uvicorn.run(app, host=..., port=..., proxy_headers=False)
```

- `proxy_headers=False` 是刻意的：uvicorn 默认对来自 127.0.0.1 的对端采信
  `X-Forwarded-For` 并改写 `request.client.host`。我们自己的 `_client_ip` /
  `trusted_proxies` 已经在做这件事，两层同时解析 XFF 必然漂移（uvicorn 只认
  X-Forwarded-For/Proto 两个头，信任口径写死在 `forwarded_allow_ips`，语义跟我们
  的 `trusted_proxies` + 三组代理头不完全一样）。关掉它，`request.client.host`
  永远是对端真实地址（经 Caddy 即 127.0.0.1），与 aiohttp 现状逐字节对齐，
  看板闸门与限流口径零改动。
- uvicorn 不对响应总时长设限，`timeout_keep_alive` 只管空闲长连接复用、与 SSE
  无关（SSE 是响应流），默认值即可；`stream_timeout` 仍由应用层自己包住生成器。
- 不开 `--reload`、不启用 ws（无 WebSocket 路由）。

**线程模型：handler 保持 `async def` + `asyncio.to_thread`**

FastAPI 允许把同步 handler 定义成 `def` 由 starlette 自动丢线程池——不走这条路，
保持现状写法 `async def` + `await asyncio.to_thread(state.ask, ...)`
（现状见 `api_server.py:795`）。理由：阶段 3 的信号量必须在事件循环里 `await`
获取，`def` 路由会把「取信号量 → 跑 ask」拆进不同执行上下文，排队语义变复杂；
显式 to_thread 与 aiohttp 逐行同构，回归时可直接对照。

**SSE 的实现映射**

aiohttp 的「写一行 flush 一行」对应 starlette 的 `StreamingResponse(async_gen)`：
产出端仍是独立 task + `asyncio.Queue`，消费端
`asyncio.wait_for(queue.get(), keepalive_s)` 超时写 `: keepalive`。
断连在 FastAPI 侧没有「写入抛 ConnectionResetError」的等价物，要每轮循环显式
`await request.is_disconnected()`，为真则取消上游 task、按 partial 落库。
注意它依赖 ASGI 层收到断开事件，对移动网络/NAT 的「静默消失」探测可能滞后——
§4 冒烟里的中途断连实测就是钉这个行为的，不能省。

**`request.client` 可能为 `None`**

ASGI scope 不保证 client 字段（lifespan/传输层差异），直接 `request.client.host`
有 AttributeError 风险。入口统一封装一个 `client_host(request) -> str`
（为 None 时按 `127.0.0.1` 兜底并记 warning——能走到这的请求只可能来自本机
传输层），所有闸门与限流只调这个函数，不散落直取。
