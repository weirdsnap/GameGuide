# 备选路线 A · 绞杀者模式迁移（Strangler Fig）

状态：**已启用 2026-12-24**（边学边迁，AI 辅助查漏补缺；收口标准见 §7）。
主线阶段 0 与阶段 4 由本文取代，阶段 2/3/5 与总纲其余部分不变。
来源：`server/main.py` 起手练习引出的分叉讨论；记录于此，供拍板时对照。

---

## 1. 与主线的差异

| | 主线（路线 B：先拆后换） | 本路线（A：绞杀者） |
|---|---|---|
| 顺序 | 拆 aiohttp 成包 → 换壳 FastAPI | aiohttp 继续生产，旁边从零建 FastAPI 新应用 |
| 阶段 0（拆分 1381 行） | 必须做 | **省掉**（新代码第一天就是干净架构） |
| 迁移方式 | 同一套代码原地翻译 | 逐路由移植 + 新旧实现契约对比 |
| 切流 | 合并分支即上线 | 全量 parity 通过后一次性切流（大爆炸式，可回滚） |
| 学习价值 | 搬运旧代码 | 设计一个新服务（更贴企业实践目标） |
| 纪律成本 | 每步小、不易错 | 靠契约测试守住「新旧行为一致」，切流前不许跳步 |

「不双框架并存」指**生产**不并存；开发期新旧并行演进不违反它。

## 2. 目标结构

```
pyproject.toml              # setuptools、src 布局、依赖从 requirements.txt 动态读（已建）
src/
  rag_agent/                # 核心 RAG 库，不动
  server/                   # 新 FastAPI 应用（server/main.py 练习沙箱迁入）
    __init__.py             # 再导出 app、create_app
    main.py                 # app = create_app()；__main__ → uvicorn.run(proxy_headers=False)
    config.py  state.py     # 配置加载 + 可注入运行期状态（替代模块级全局）
    schemas.py errors.py    # 契约先行
    middleware.py           # request_id / CORS / 统一错误 / metrics
    routes/                 # ask sessions feedback stats dashboard blog health
    services/               # quota obs sessions_glue workers
api_server.py               # 旧 aiohttp：迁移期继续生产，切流后删除（先打 tag 留念）
tests/                      # 逐步迁 httpx + ASGITransport；新增新旧实现一致性契约测试
```

约定：

- 包名用 `server`（弃用主线文档里的 `gg_api` 名字）；`pip install -e .` 后
  `from server.xxx import ...` 全仓库通用，`sys.path` hack 全部退役。
- 入口 `python -m server.main`；可选 `[project.scripts] gameguide-api = "server.main:main"`。
- 契约先行：`schemas.py` + 统一错误体 + request_id 是第一批代码（主线阶段 1 内容前移）。
- 可靠性内建：并发信号量、`queue_ms`、额度 refund（主线阶段 3）直接写进
  ask 路由初版，不后补。

## 3. 迁移顺序（绞杀顺序）

1. 骨架：`server` 包 + `/healthz`、`/readyz` + 中间件三件 + schemas/errors。
2. 只读路由：`status` / `quota` / `stats` / `dashboard/*`（无 LLM、无副作用，最好对齐）。
3. `sessions/*`、`feedback/*`（有写库、有软删语义）。
4. `ask`（非流式）。
5. `ask/stream`（SSE 断连语义最难，放最后；`is_disconnected` 实测项见
   `phase4_fastapi_migration.md` §8）。

每迁一批：同一请求打新旧两个实现，响应字段/状态码/错误体必须一致（契约对比测试）；
任何一批对不上就停，不带病进入下一批。

## 4. 切流与回滚

- 切流：全部 19 条 parity 通过 + 冒烟通过 → systemd / compose 的启动命令换成
  `python -m server.main`（端口 8765 不变，Caddy 不动）。
- 回滚：启动命令换回去重启即可（旧代码全程没动过）；切流稳定一周后删
  `api_server.py`，删除前打 tag 留念。

## 5. 解耦边界（两条铁律，任何路线都适用）

1. `server` **只通过 `rag_agent.multi_agent` 的 `ask` / `ask_stream` 两个函数**
   接触 RAG 业务层；`rag_agent` 不得 import `server`。
2. **SSE 事件翻译放在 server 层**：现状 `multi_agent.ask_stream` 吐的是
   `{type: "token"}` 这类传输协议形状的字典，属于边界泄漏——理想接缝是
   RAG 层只吐领域事件，server 层翻译成 SSE 帧。启用本路线时顺手收敛；
   收敛不了就原样照搬，不许更糟。

进程层不拆分（RAG 不独立成服务）：单机 3.6G、单人维护，拆分只有成本没有收益
（单体优先，monolith-first）；接缝保持干净，将来有真实扩展理由时切割点就在
`ask` / `ask_stream` 两个函数签名上。

## 6. 启用条件（2026-12-24 核对）

- [x] 已决定弃用阶段 0（不再拆 aiohttp）；
- [ ] `pyproject.toml` 已建好（setuptools、src 布局），**待提交**；两端
  `pip install -e .` 尚未做（服务器侧切换前完成）；
- [x] `server/` 沙箱已起步（`schemas.py` 契约 + `ask.py` 薄 handler 已通真链路），
  正式迁入 `src/server/` 待第一批路由稳定后进行；
- [x] 本文件状态行已改、总纲分册表已同步。

## 7. 执行方式与收口（边学边迁）

节奏：一次一批路由，每批 = 写代码 + 契约对比 + 全量 pytest 绿，AI 辅助查漏补缺；
不许带病进入下一批。**任何时刻全量 pytest 必须能跑且绿**（当前基线
585 passed / 24 skipped / 1 xfailed，只增不减）——这是「CI 全过」的本地形态，
阶段 2 的 CI 落地后同一标准进流水线。

| 批次 | 内容 | 状态 |
|---|---|---|
| B0 | 沙箱骨架：`server/{schemas,ask,main}.py`、包结构、`python -m server.main` 可跑 | 已完成 2026-12-24 |
| B1 | 错误处理：`RequestValidationError` → 400 统一体、业务异常注册、request_id | 已完成 2026-12-25（三条通道 curl 验证通过；request_id 待中间件批次接入） |
| B2 | 只读路由：status / quota / stats / dashboard/* + 一致性对比 | 待做 |
| B3 | sessions/*、feedback/*（写库、软删语义） | 待做 |
| B4 | ask 完整版（限速/额度/占位/退款/观测，对照 `handle_ask` 十职责归位） | 待做 |
| B5 | ask/stream（SSE：首字节/心跳/断连/partial，对照检查表逐条） | 待做 |
| B6 | 全量 parity + 冒烟 → 切流 → 稳定一周 → 删 `api_server.py`（先打 tag） | 待做 |

每完成一批：更新本表状态列 + `README.md` §9 执行记录记一行 + commit。
学习过程中的概念笔记进 `docs/learning/`（语法进 `fastapi_notes.md`，
架构决策进 `architecture_notes.md`）。
