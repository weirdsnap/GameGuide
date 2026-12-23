# 阶段 0 · API 层分层拆分（只搬不改）

状态：待执行
前置：无
预计：1 个工作日
行为变化：无（路由、响应体、错误码、日志输出、环境变量语义全部不变）

---

## 0. 目标

`api_server.py`（1381 行）拆成 `src/gg_api/` 包 + 一层薄入口；把「可被测试替换的运行期依赖」
集中到一个模块，为阶段 1/4 铺路。本阶段**只搬代码**，不修 bug、不改逻辑、不改路由。

## 1. 目标结构

```
src/gg_api/
  __init__.py        再导出 create_app、main
  config.py          DEFAULT_CONFIG / CONFIG_FILE / load_config()；纯静态常量（TURN_ID_RE 等）
  state.py           运行期可变状态 + 可注入依赖（唯一允许被 monkeypatch 的模块）
  quota.py           DailyQuota、RateLimiter、quota_exceeded_message
  obs.py             SPOILER_TERMS、spoiler_hits、spoiler_over、turn_record、log_turn、
                     feedback_record、log_feedback、feedback_summary、new_turn_id
  sessions_glue.py   init_session_store、_store_unavailable、_session_not_found、_int_query、
                     resolve_session、assemble_history、begin_turn_safe、
                     finish_turn_safe、discard_turn_safe
  workers.py         cleanup_loop、metrics_loop
  middleware.py      cors_middleware、_client_ip、dashboard_denied、DASHBOARD_* 守卫常量
  routes/
    __init__.py       register(app)：集中注册 19 条路由
    ask.py           handle_ask、handle_ask_stream、handle_login、handle_quota、handle_status +
                     NON_LLM_ROUTES / DISCARD_ROUTES
    sessions.py      handle_sessions、handle_session_detail、handle_session_reset、
                     handle_session_delete
    feedback.py      handle_feedback、handle_feedback_stats
    stats.py         handle_stats、_load_turns、_load_feedback、_pct
    dashboard.py     handle_dashboard_page、_system_snapshot、handle_dashboard_summary、
                     handle_dashboard_system、handle_dashboard_turns、
                     handle_dashboard_feedback
    blog.py          handle_blog_hit
  app.py             create_app()（含 on_startup/on_cleanup）、setup_logging()、main()

api_server.py        ≤ 40 行：re-export 旧名字 + `if __name__ == "__main__": main()`
```

`src/gg_api/` 放 `src/` 下（与 `rag_agent` 同级），`api_server.py` 已把 `src` 插进 `sys.path`。
包内取项目根用 `Path(__file__).resolve().parents[2]`（`src/gg_api/app.py` → 仓库根）。

## 2. 唯一的硬约束：可注入依赖一律走 `state`

现在测试通过 `monkeypatch.setattr(api_server, "quota", ...)` 换实现，**import 时的
`from .state import quota` 会把绑定锁死在旧对象上，patch 失效**。规则：

- 所有「运行期可能被替换 / 从环境读一次」的名字，定义在 `gg_api/state.py`：
  `config`、`quota`、`rate_limiter`、`blog_hit_limiter`、`ask`、`ask_stream`、
  `TURNS_DIR`、`FEEDBACK_DIR`、`SESSION_DB`、`METRICS_DIR`、
  `SERVER_HISTORY`、`METRICS_INTERVAL_S`、`METRICS_DAYS`、
  `DASHBOARD_ENABLED`、`DASHBOARD_ALLOW_PROXIED`、`start_time`。
- 其它模块**只用 `from . import state`** 再写 `state.quota` / `state.ask(...)`；
  禁止 `from .state import quota`（`app.py`、`state.py` 自身例外）。
- review 检查项：
  `grep -rn "from \.state import\|from gg_api\.state import" src/gg_api/` 应只出现在
  `app.py`；其余模块命中即算违规。

`state.py` 不 import `obs` / `routes` / `app`（避免循环依赖）。

## 3. 符号去向表

| 现有符号（行号） | 新位置 |
|---|---|
| `DEFAULT_CONFIG:39`、`CONFIG_FILE:37`、`load_config:143` | `config.py` |
| `config:155` | `state.py`（内部调 `config.load_config()`） |
| `TURNS_DIR:55`、`FEEDBACK_DIR:58`、`SESSION_DB:64`、`SERVER_HISTORY:66`、`METRICS_*:78-80`、`DASHBOARD_ENABLED:88`、`DASHBOARD_ALLOW_PROXIED:89` | `state.py` |
| `SESSION_MAX_TURNS:67`、`SESSION_MAX_CHARS:68`、`RETENTION_*:72-73`、`BLOG_HITS_ENABLED:115`、`BLOG_HIT_MAX_BYTES:116`、`PROXY_HEADERS:91`、`LOOPBACK_HOSTS:92`、`DASHBOARD_HTML:90`、`APP_VERSION:175`、`_app_version:158`、`start_time:1340` | `config.py`（`start_time` 放 `state.py`） |
| `new_turn_id:129`、`TURN_ID_RE:122` | `obs.py` |
| `SPOILER_TERMS:338`、`spoiler_hits:361`、`spoiler_over:371` | `obs.py` |
| `turn_record:376`、`log_turn:438`、`feedback_record:459`、`log_feedback:475`、`feedback_summary:488` | `obs.py` |
| `DailyQuota:189`、`RateLimiter:276`、`quota_exceeded_message:138`、`QUOTA_EXCEEDED_TMPL:135` | `quota.py` |
| `init_session_store:519`、`_store_unavailable:528`、`_session_not_found:532`、`_int_query:536`、`resolve_session:545`、`assemble_history:576`、`begin_turn_safe:591`、`finish_turn_safe:605`、`discard_turn_safe:626` | `sessions_glue.py` |
| `cleanup_loop:636`、`metrics_loop:662` | `workers.py` |
| `cors_middleware:309`、`_client_ip:178`、`dashboard_denied:95` | `middleware.py` |
| `NON_LLM_ROUTES:268`、`DISCARD_ROUTES:270`、`handle_ask:757`、`handle_ask_stream:839`、`handle_login:743`、`handle_quota:752`、`handle_status:1032` | `routes/ask.py` |
| `handle_sessions:676`、`handle_session_detail:688`、`handle_session_reset:709`、`handle_session_delete:721` | `routes/sessions.py` |
| `handle_feedback:1245`、`handle_feedback_stats:1281` | `routes/feedback.py` |
| `_load_turns:1042`、`_load_feedback:1051`、`_pct:1055`、`handle_stats:1062` | `routes/stats.py` |
| `handle_dashboard_page:1077`、`_system_snapshot:1089`、`handle_dashboard_summary:1096`、`handle_dashboard_system:1117`、`handle_dashboard_turns:1139`、`handle_dashboard_feedback:1229` | `routes/dashboard.py` |
| `handle_blog_hit:1168` | `routes/blog.py` |
| `create_app:1293`、`setup_logging:1345`、`__main__:1355-1381` | `app.py` |
| `CLEANUP_TASK_KEY:125`、`METRICS_TASK_KEY:126` | `app.py` |
| `logger:34` | 每模块 `logging.getLogger("gameguide.api")`（同名） |

## 4. 测试侧改动（限定范围）

断言与用例一条不改，只改 monkeypatch 的**目标模块**（30 处 + conftest 4 处）：

| 现有写法 | 新写法 |
|---|---|
| `monkeypatch.setattr(api_server, X, ...)`（X ∈ `quota`/`rate_limiter`/`blog_hit_limiter`/`ask`/`ask_stream`/`TURNS_DIR`/`FEEDBACK_DIR`/`SESSION_DB`/`METRICS_DIR`/`SERVER_HISTORY`/`METRICS_INTERVAL_S`/`DASHBOARD_ENABLED`/`DASHBOARD_ALLOW_PROXIED`/`config`） | `monkeypatch.setattr(state, X, ...)` |
| `monkeypatch.setattr(api_server, "log_turn", ...)` / `"log_feedback"` | `monkeypatch.setattr(obs, "log_turn", ...)`（handler 里写 `obs.log_turn(...)`） |
| `tests/conftest.py` 的 4 处目录隔离 | 目标改 `state.TURNS_DIR` 等 |

`tests/api_helpers.py` 的 `isolate_app_state()` 是集中点（3 处），先改它，其余散点跟着改。
`from api_server import SPOILER_TERMS, spoiler_hits, DailyQuota, ...` 的用法**不用改**——
`api_server.py` 继续 re-export 这些名字（见 §5）。

受影响文件：`api_helpers.py`、`test_api_handlers.py`、`test_blog_stats.py`、
`test_dashboard_api.py`、`test_feedback.py`、`test_session_api.py`、`test_sysstat.py`、
`test_turn_placeholder.py`、`conftest.py`。

## 5. `api_server.py` 保留的兼容面

薄入口只做两件事：re-export + `main()`。必须保留的名字（测试与脚本在用）：
`create_app`、`config`、`quota`、`rate_limiter`、`blog_hit_limiter`、`store`、`logger`、
`TURNS_DIR`、`FEEDBACK_DIR`、`SESSION_DB`、`METRICS_DIR`、`METRICS_INTERVAL_S`、
`SERVER_HISTORY`、`DASHBOARD_ENABLED`、`DASHBOARD_ALLOW_PROXIED`、`dashboard_denied`、
`_client_ip`、`TURN_ID_RE`、`DailyQuota`、`RateLimiter`、`quota_exceeded_message`、
`turn_record`、`log_turn`、`log_feedback`、`feedback_record`、`feedback_summary`、
`SPOILER_TERMS`、`spoiler_hits`、`spoiler_over`、`handle_ask_stream`。

注意：re-export 出来的 `config`/`quota` 等只是**值引用**，patch 它们不再影响行为（改用 `state`）。
保留只为不破坏 `from api_server import X` 这类只读用法。

## 6. 任务清单

- [ ] T0-1 建 `src/gg_api/` 骨架；搬 `config.py`、`state.py`（照抄，不改逻辑）
- [ ] T0-2 搬 `obs.py`（含 `SPOILER_TERMS` 整张词表）
- [ ] T0-3 搬 `quota.py`、`sessions_glue.py`
- [ ] T0-4 搬 `workers.py`、`middleware.py`
- [ ] T0-5 搬 `routes/*`（按 §3 分组），`routes/__init__.py` 的 `register(app)` 按原顺序注册 19 条路由
- [ ] T0-6 写 `app.py`：`create_app()` 内 `register(app)` + on_startup/on_cleanup；`main()` 调 `web.run_app`
- [ ] T0-7 `api_server.py` 改薄入口（§5 名单）
- [ ] T0-8 改 30 处 monkeypatch + conftest 4 处（§4）
- [ ] T0-9 全量 pytest + 路由表对比 + 本机 loopback 冒烟
- [ ] T0-10 同步 AGENTS.md：分工一节把 `api_server.py` / `tests/` / `src/gg_api/` 明确归
  服务器侧（现行文本把 `tests/` 写在 Mac 侧核心代码里，不同步的话两端 agent 下轮还会
  抢文件）；代码组织一节补 `gg_api` 包结构
- [ ] T0-11 更新本文件状态行 + 总纲执行记录；commit + push

## 7. 验收

```bash
cd /data/learning/agent
wc -l api_server.py                      # ≤ 40
.venv/bin/python -m pytest tests/ -q     # 585 passed / 24 skipped / 1 xfailed（数字不变）
```

路由表前后一致（拆之前先跑一次存底，拆完再跑一次 diff；过滤掉 aiohttp 自动生成的 HEAD，
应为 19 行）：

```bash
.venv/bin/python -c "import api_server as a;print('\n'.join(sorted(f'{r.method} {r.resource.canonical}' for r in a.create_app().router.routes() if r.method!='HEAD')))" > /tmp/routes_after.txt
```

（实测 2026-12-19 输出 19 行：GET ×12 = /dashboard + /api/dashboard/* 五条 +
/api/feedback/stats + /api/quota + /api/sessions ×2 + /api/stats + /api/status；
POST ×6 = /api/ask、/api/ask/stream、/api/feedback、/api/hit、/api/login、
/api/sessions/{session_id}/reset；DELETE ×1 = /api/sessions/{session_id}。）

本机冒烟（API 在跑时）：

```bash
curl -s 127.0.0.1:8765/api/status; curl -s 127.0.0.1:8765/api/quota; curl -s -H 'X-Forwarded-For: 1.2.3.4' -o /dev/null -w '%{http_code}\n' 127.0.0.1:8765/dashboard
```

第三条须为 `404`（看板闸门没被拆坏）。部署后确认 SSE 仍通（`curl -N -X POST -H 'Content-Type: application/json' -d '{"question":"空洞骑士 螳螂爪怎么拿"}' 127.0.0.1:8765/api/ask/stream` 应看到 `: open` 与 `data: {"type": "token" ...}`）。

## 8. 风险与回滚

- 循环 import：规则是 `state.py` 不 import 任何 `gg_api` 内部模块；出问题先查这条。
  `_app_version()` 原本回退读 `config.get("version")`——搬进 `config.py` 后改成
  `_app_version(fallback_version)` 由调用方传入，别让 `config.py` 反向 import `state`。
  `obs.py` 的 `log_turn` 等读目录也走 `state.TURNS_DIR`，不要 `from .state import TURNS_DIR`。
- monkeypatch 失效导致「测试绿但行为变了」：T0-8 之后全量 pytest 必须与拆分前同样的数字。
- 回滚：分支 `feat/api-layer-split`，一个提交即可 revert；线上用 `systemctl restart`（或 `api.sh`）回到旧进程。

## 9. 明确不做

不改任何 handler 内部逻辑、不改配置加载方式、不引入 pydantic、不动路由与响应。
`GET /api/status` 的 `version`、`/dashboard` 的闸门判断一律照搬。
