# API 层演进计划（分层 → 契约 → 工程化 → 换壳 → 容器化）

状态：方案稿 v1（2026-12-19）；**路线 A 已启用 2026-12-24**（阶段 0/4 由
`alt_strangler_plan.md` 取代，其余阶段不变，详见 §4 注）
关联：`docs/AI_APPLICATION_ENGINEERING_PLAN.md`（Phase 5 生产化外壳）、`docs/SESSION_STORE_IMPL.md`、
`docs/DASHBOARD_PLAN.md`、`docs/BLOG_ANALYTICS_PLAN.md`、`docs/EVAL_REDESIGN_PLAN.md`

分册：

| 阶段 | 文档 |
|---|---|
| 0 分层拆分 | `phase0_layer_split.md` |
| 1 契约与可观测 | `phase1_contract_obs.md` |
| 2 CI 与进程管理 | `phase2_ci_process.md` |
| 3 可靠性细节 | `phase3_reliability.md` |
| 4 FastAPI 迁移 | `phase4_fastapi_migration.md` |
| 5 容器化部署 | `phase5_container.md` |
| 附 SLO 与 runbook | `slo_runbook.md` |
| 附 K8s 学习支线 | `k8s_learning.md` |
| 路线 A 绞杀者迁移 | `alt_strangler_plan.md`（**已启用 2026-12-24**，取代阶段 0/4） |

---

## 1. 目标与不做

目标有两个，同等重要：

1. **工程目标**：把一个 1381 行的单体文件（19 个手写 handler）演进成**有分层、有契约、
   有可观测、有 CI 与进程守护**的服务；FastAPI 只在最后换壳，不作为起点。
   （路线 A 启用后此条时点前移：FastAPI 新应用从第一天就在 `server/` 平行生长，
   理由见 `alt_strangler_plan.md` §1——但「换壳不加新功能、契约先行」的纪律不变。）
2. **学习目标**：借这条演进路径积累企业级工程实践——ADR 决策文档、CI/CD 流水线、
   容器镜像仓库交付、Prometheus 指标、类型检查、供应链安全、SLO/runbook。
   每个实践都落在现有约束内（单台 2C/3.6G 服务器、单进程），不为学习硬上
   收益不成比例的东西（K8s、多服务拆分）。

现在就定死、避免半途摇摆的「不做」：

- **不做多进程 / 多 worker / gunicorn**：每个 worker 各自加载一遍 FAISS 与 embedding 模型，
  3.6G 内存装不下第二份；瓶颈是内存不是 CPU。
- 不引入 Postgres、OpenTelemetry（单服务里分布式追踪收益太小）。
  **生产不引入 K8s**（2C/3.6G 单机，控制面会把服务挤死；且应用有状态、单副本，
  编排无收益），K8s 学习走独立支线 `k8s_learning.md`（Mac 本地 kind，不进生产路径）。
  **指标暴露走 Prometheus `/metrics`**（轻量、单进程，见阶段 1），Grafana 暂不自建，
  后续接 Grafana Cloud 免费档做面板经验。
- **部署形态走单容器 Docker**（阶段 5）：镜像由 CI 构建推 GHCR，服务器只做 pull。
  不做多容器拆分、不引入集群编排（K8s/Swarm）。
- 不双框架并存（FastAPI 迁移一次做完，回滚靠镜像 tag 与分支）。
- 不改 SSE 协议、不改前端协议、不改检索链路与向量库。
- 不为「让测试变快」删任何用例。

## 2. 现状快照（2026-12-19，HEAD e82aac8）

- `api_server.py` 1381 行，19 个路由，七个分区：配置 / 本地存储路径 / 全局额度 /
  限速 / 中间件 / 观测（turn 记录、反馈、剧透） / 19 个 handler / 看板与统计。
- 模块级可变全局（import 时创建）：`config`、`quota`、`rate_limiter`、
  `blog_hit_limiter`、`ask`、`ask_stream`，以及落盘目录 `TURNS_DIR` / `FEEDBACK_DIR` /
  `SESSION_DB` / `METRICS_DIR`。
- 两套配置源：`api_config.json` 10 个键 + 17 个环境变量（16 个 `GAMEGUIDE_*` + `CORS_ORIGIN`），
  合并逻辑在 `load_config()`（`api_server.py:143`），没有类型校验。
- 测试与模块名强耦合：16 个测试文件 import `api_server`，其中 **30 处
  `monkeypatch.setattr(api_server, ...)` + conftest 4 处**。
- 没有 CI（无 `.github/workflows`）、没有 linter 配置、没有 systemd unit；
  启停靠 `scripts/deploy/api.sh`（SIGTERM 后等 30 秒再 `-9`）。
- 仓库是 public（GitHub Actions 免费）。
- 观测：`print` 打请求行 + 零散 `logger.warning`；无 request_id，跨行串不起来。

## 3. 问题清单（证据 → 后果）

| 问题 | 证据 | 后果 |
|---|---|---|
| 单文件混合配置/存储/限流/处理器 | `api_server.py:1-1381` | 改一处要读全文；handler 前置逻辑重复 |
| ask / ask_stream 前置 55 行重复 | `handle_ask:757-767` vs `handle_ask_stream:839-...` | 加一条横切规则要改两处，漏一处就是线上差异 |
| 请求体手写校验 | 每个 handler `await request.json()` + `body.get` | 缺字段/类型错的响应形状不统一 |
| 无 request_id | 访问日志只有 ip 与 question | 一次请求的日志无法串联 |
| 没有就绪探针 | 只有 `/api/status:1032` | 无法判断「向量库加载完了吗、能接请求了吗」 |
| 无 CI | 无 workflows | 每次改完靠人肉在服务器跑 585 条 pytest |
| 无进程守护 | `api.sh` 手动起；crontab 无 API 条目 | 服务器重启后 API 不回来（遗留） |
| 无限流并发上限 | 无 Semaphore | 突发请求同时打 DeepSeek |
| 无接口文档 | 19 个路由只能读代码 | 自测、演示都要手写 curl |

### 3.1 完整盘点（2026-12-24 陪读代码后补充）

总体判断：**这个服务「行为」很成熟，「结构」欠债多**——线上的坑基本都被趟平过
（每段注释都是一次事故的修复），欠的是工程形态。约 20 个问题，一半动代码、
一半靠 CI/守护/文档补上。上表 9 条是主线证据，以下按性质补齐。

**结构性（最值钱的一档，阶段 0/4 解决）**

5. 胖 handler：`ask`/`ask_stream` 各背十种职责（解析/身份/限速/额度/占位/调用/
   退款/观测/响应/异常），只有「调业务」一行是接口存在的意义。
6. 模块级可变全局十几个，测试靠 30 处 monkeypatch 硬换——绑死了演化方式。
7. 边界泄漏：SSE 事件形状（`{type: "token"}`）由业务层 `ask_stream` 定义，
   server 层只是二传手；理想接缝是业务层吐领域事件、server 层翻译协议。
8. 错位住户：`blog_stats`、`sysstat`（以及半个 `store`）是 server 层的活，
   住在 `rag_agent` 包里。

**契约与可观测（阶段 1 解决）**

9. 错误响应形状不统一（手写校验的必然结果）。
10. `print` 与 `logger` 两套并存，访问日志无 `request_id`，跨行串不起来。
11. 无 `/metrics` 实时指标，耗时/错误率只能事后挖 JSONL。

**可靠性（阶段 3 解决）**

12. 限速器纯内存，重启清零，突发防护有个洞（已列为已知限制）。
13. 额度不幂等：断连重试重复扣（标 P2 缓做，见阶段 3 §3）。
14. `log_turn` 在事件循环里同步写文件（观测清单遗留项）。

**工程化（阶段 2/5 解决）**

15. 无类型检查、无 lint 配置。
16. 部署靠手动 venv + `api.sh`，环境可复现性为零。

**已发现的硬伤（文档已定方案）**

17. 时区：容器默认 UTC 会让额度重置点漂移（阶段 5 §9 已修进 Dockerfile/compose）。
18. `stream_timeout`（240s）> 优雅退出（60s）：超时长的在途流部署时仍会被砍，
    见阶段 5 风险节——残余风险，文案不许承诺「都能收完」。
19. `chromadb` 死依赖占镜像体积（阶段 5 §9 前置移除项）。
20. `answer_head` 只存前 200 字，尾部命中词复盘看不到（观测清单遗留项）。

**有意为之的取舍（不是问题，约束没变前保留）**

单进程、文件型额度、无密码 + IP 限速、`/api/hit` 恒 204、看板闸门依赖
「代理必带头」的网络假设。判断标准是**约束变没变**，不是「看起来不企业」。

## 4. 阶段与顺序

```
阶段 0 分层拆分 ──→ 阶段 1 契约与可观测 ──→ 阶段 4 FastAPI 迁移 ──→ 阶段 5 容器化部署
阶段 2 CI 与进程管理（可与 0/1 并行，越早越好）
阶段 3 可靠性细节（阶段 0 之后任意时刻）
```

> **2026-12-24 起执行路线 A（`alt_strangler_plan.md`）**：阶段 0 与阶段 4 不再单独执行
> （新 FastAPI 应用在 `server/` 从零生长，第一天就是干净架构；契约前移进
> `server/schemas.py`，可靠性内建进 ask 路由初版）。阶段 1/2/3/5 的目标与
> 「不做」清单全部不变，只是落点从 `api_server.py` 换成 `server/`。

| 阶段 | 一句话 | 预计 | 行为变化 |
|---|---|---|---|
| 0 | 1381 行拆包，行为零变化 | 1 天 | 无 |
| 1 | 模型、错误体、request_id、探针、`/metrics` | 1–2 天 | 只增字段/端点 |
| 2 | 完整 CI 流水线（测试/ruff/mypy/pip-audit → 构建推 GHCR）+ systemd | 1 天 | 无（交付方式变） |
| 3 | 并发上限、超时归因、额度幂等 | 1 天 | 有（并发与排队） |
| 4 | FastAPI 换壳 | 2–3 天 | 无（协议不变） |
| 5 | Docker 单容器 + compose pull 部署（替代 systemd 守护） | 1 天 | 无（部署形态变，端口/路径/协议不变） |

## 5. 每阶段都守的规矩

- 一次只做一个阶段；每阶段独立分支、独立提交、可单独回滚。
- **重构与行为变更分提交**：阶段 0 只搬不改；阶段 1 只增字段。
- 0–3 阶段路由表、SSE 事件协议、响应字段不变；需要加字段只增不改。
- 每阶段收口必须在服务器上实跑全量 pytest，数字对不上就停手查。
- 完成一个阶段：把该分册的状态行改成「已完成 YYYY-MM-DD」、把偏差与实测数字补进文档，
  再 commit + push（`git -c user.name=herta -c user.email=dlb96@qq.com commit`）。
- 前端（博客仓库的 `htmls/hollow_knight.html`，另仓库）在 0–3 阶段不需要任何改动。

## 6. 本计划范围外的事项（不阻塞）

这些在 `src/rag_agent/`，不在阶段 0–5 范围内，另行排期：

- 单次 LLM 调用超时与重试（`ChatOpenAI(request_timeout=..., max_retries=...)`）。
- `meta` 增加耗时分解 `retrieval_ms` / `llm_first_token_ms` / `llm_total_ms`。
- 工具调用失败回退（`AI_APPLICATION_ENGINEERING_PLAN.md` Phase 4 已有条目）。

阶段 0–5 本身都不依赖这些先行。

## 7. 验收基线（服务器上，每次收口跑）

```bash
cd /data/learning/agent
.venv/bin/python -m pytest tests/ -q
```

- 2026-12-15 实测（97fdcdc）：`585 passed / 24 skipped / 1 xfailed`。
- 各阶段新增用例后数字只增不减，新增数量写进对应分册。
- `src/` 无改动时不跑 `agent_behavior` 与 `retrieval_smoke`。
- 涉及 SSE / 路由的改动后，本机 loopback 做 curl 冒烟（127.0.0.1:8765 可直接 curl）。

## 8. 设计权衡（为什么这样设计）

> 2026-12-23 评审后补写。本节只解释取舍的**理由**，不改变任何阶段的范围；
> 各分册的「不做」清单是边界，本节是动机。

**为什么顺序是 分层 → 契约 → 换框架，而不是先换框架**

FastAPI 迁移的真正风险不是工作量，是「行为漂移」：19 条手写路由换成框架路由时，
任何一条语义变了（状态码、错误体、SSE 时序）都是静默事故，没有报错会提醒你。
先分层（阶段 0）让 handler 变薄、先定契约（阶段 1）让「协议不变」变成可机检的
验收标准，换壳（阶段 4）才剩下纯机械替换，出了回归也能归因到壳而不是业务。
本质是逆向成本不对称：拆分拆错了是便宜的可逆错误，框架换错了是贵的错误，
贵的要放在准备最充分之后。

**为什么契约（pydantic）在 aiohttp 阶段就上，不等 FastAPI**

pydantic 模型不依赖框架。先在旧框架里把手写解析删干净、把模型跑稳，阶段 4 迁移时
`schemas.py` 原样拿来做 FastAPI 的 body 参数——契约前移让换壳工作量减半，
也让「迁移不加新功能」这条纪律守得住（想要的新能力在旧框架里已经加完了）。

**为什么单进程是约束而不是妥协**

这台机器唯一真正的硬资源是内存：BG3 单库常驻 610–860MB，embedding 模型再占一份，
3.6G 装不下第二个 worker；而请求是 IO 密集（大部分时间在等 DeepSeek），单进程
asyncio 的并发能力远没用满。所以扩并发的方式是阶段 3 的信号量排队，不是加 worker。
「不做多 worker」在总纲 §1、阶段 3、阶段 4、阶段 5 反复出现，是同一个约束的
不同投影，不是四条独立的规定。

**为什么兼容策略是「只增不改」**

前端在另一个仓库、没有版本协商机制，而且会把错误文案当一条回答直接渲染。
任何破坏性变更都不会报错，只会静默坏给用户看。所以选择加法演进：新字段、新端点、
新日志可以加；旧字段、状态码、SSE 事件类型一个不动。

**为什么容器化放最后而不是最前**

容器解决的是部署可复现性，不解决代码结构。先容器化等于把单体的混乱烘焙进镜像，
之后每个阶段的重构都要同时动镜像与 compose；反过来代码干净之后，镜像就是一层薄壳
——阶段 5 实际只新增三个运维文件加一行代码。部署形态是结果，不是起点。

**为什么「agent 是 agent，server 是 server」是最高原则**

整条演进路线能成立，靠的是这条接缝：`rag_agent` 只做检索与回答，不知道 HTTP 的
存在；server 层只做协议、配额、会话、观测，只通过 `ask` / `ask_stream` 两个函数
接触业务。守住了，换框架（路线 B）、并行重建（路线 A）、甚至将来拆进程，业务层都
零改动；守不住（比如让业务层吐传输协议形状的数据、或在 handler 里直接碰检索细节），
换壳就变成了重写。所以无论走哪条路线，两条铁律不许破：server 只经
`ask` / `ask_stream` 碰 `rag_agent`；SSE 事件的翻译只发生在 server 层。

**为什么 systemd 与容器编排二选一**

两套守护管同一个端口会互相打架：systemd 拉起的进程 compose 看不见，compose 重启时
systemd 又把它当崩溃拉回来，8765 被抢时连报错都没有。所以阶段 2 §5 与阶段 5
明确互斥，按执行顺序只留一套（做了 5 就跳过 2 的 unit，CI 与 ruff 不受影响）。

**为什么把「不引 Prometheus / 服务器本地 build」反转为「/metrics + CI 构建推 GHCR」**

这两条原方案从纯运维视角定为「不做」，学习目标（§1 目标 2）确立后反转：
`/metrics` 单进程暴露几乎零成本，是企业可观测的事实标准；镜像构建挪进 CI 既是
标准交付流水线，又顺带解决 2 核服务器构建慢的问题。判断标准统一为
「企业通用性 ÷ 在本项目的成本」；OpenTelemetry、K8s 仍因成本不成比例而排除——
知道什么时候不用，本身也是企业经验的一部分。

## 9. 执行记录

| 日期 | 阶段 | 提交 | 结果 |
|---|---|---|---|
| 2026-12-24 | 路线 A 启用 | 8c94389 | `server/` 沙箱骨架（B0）跑通真 RAG 链路；批次与收口标准见 `alt_strangler_plan.md` §7 |
| 2026-12-25 | 路线 A · B1 | 本提交 | 错误处理三通道落地：`server/errors.py`（RequestValidationError→400、StarletteHTTPException 透传、AppError 家族），三条 curl 验证通过 |
