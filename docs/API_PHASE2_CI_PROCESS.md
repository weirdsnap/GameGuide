# 阶段 2 · CI 与进程管理

状态：待执行
前置：无（可与阶段 0/1 并行；越早越好）
预计：半天
行为变化：无（只是部署与流程变化）

---

## 0. 目标

两件事：每次 push 自动跑测试与 lint；API 有进程守护 + 开机自启 + `systemctl` 管。

## 1. GitHub Actions

仓库是 public（Actions 免费），目前没有 `.github/` 目录。

新建 `.github/workflows/ci.yml`：

```yaml
name: ci

on:
  push:
    branches: [main]
  pull_request:

jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    env:
      HF_HUB_OFFLINE: "1"          # 没有模型缓存，走 skipif 降级
      PYTHONUNBUFFERED: "1"
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
          cache: pip
      - run: pip install -r requirements.txt
      - run: pip install ruff
      - run: ruff check .
      - run: python -m pytest tests/ -q
```

要点：

- **Python 版本必须与生产解释器一致**：本仓库 `.venv` 是 3.13（`pyvenv.cfg` 实证），
  CI 写 3.12 会开出「CI 绿、线上挂」的语法/行为差异窗口。执行前先在服务器跑
  `.venv/bin/python -V` 确认实际版本，CI、Dockerfile（阶段 5）、ruff 的
  `target-version` 三处必须始终是同一个值。
- **不需要 API key**：`ChatOpenAI` 在 `graph.py:325` 才实例化，`src/rag_agent/config.py`
  只用 `os.getenv` 不死取环境变量；`--run-e2e` 默认关，e2e 用例 skip。
- **不需要向量库与 DB**：`games/*/vectorstore`、`*.db` 都在 `.gitignore`，
  相关用例已带 `skipif`（`test_entities.py:78`、`test_guard.py:115`、
  `test_semantic_entities.py:135` 等），没产物就降级跳过而不是报红。
- **首次跑完把 CI 的数字记进本文件**（passed / skipped 会少于本地 585 / 24，
  因为缺 data 的用例改走 skip）。若数字与本地差得多（比如少了 50 条以上），
  逐条看是哪些 `skipif`，**不许为了 CI 绿去删用例**，只允许放宽判据前先跟用户确认。
- `pip install -r requirements.txt` 会装 chromadb / fastembed / faiss-cpu，
  首次可能 5–8 分钟；`cache: pip` 之后会快。超 20 分钟再考虑拆分依赖，不要砍依赖。

## 2. ruff（只 lint，不格式化）

新建 `ruff.toml`：

```toml
target-version = "py313"
line-length = 100

[lint]
select = ["E9", "F"]        # 先只查语法错误与未定义名，不追风格
ignore = ["E501"]
```

- 本阶段**不**启用 E/W/I 全量（现有代码 4000+ 行，一次性上会变成噪声工程）。
- 逐步放宽是后续单独议题，不纳入本阶段。
- 先本地 `ruff check .` 确认存量干净（若有 F 类存量问题，先只修这几处再进 CI，
  修法保持行为不变）。

## 3. systemd 守护

> 若已做阶段 5 容器化（`docs/API_PHASE5_CONTAINER.md`），本节跳过：容器
> `restart: unless-stopped` + `network_mode: host` 已经接管自愈与开机自启，
> 不要再装 unit，避免两套守护抢 8765。

模板文件放仓库：`scripts/deploy/gameguide-api.service`（内容如下，路径都已固定）。

```ini
[Unit]
Description=GameGuide API Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=snap
Group=snap
WorkingDirectory=/data/learning/agent
Environment=FASTEMBED_CACHE_PATH=/data/learning/agent/.cache/fastembed
Environment=HF_HUB_OFFLINE=1
Environment=PYTHONUNBUFFERED=1
Environment=GAMEGUIDE_LOG_FILE=/data/learning/agent/api_server.log
ExecStart=/data/learning/agent/.venv/bin/python api_server.py
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=60
# 内存保护先不开：当前 RSS 实测 754MB（5 天），等观察一周再定。
# 开的时候用 MemoryHigh=1100M + MemoryMax=1400M，触顶只杀本 unit 不拖整机。
# MemoryHigh=1100M
# MemoryMax=1400M

[Install]
WantedBy=multi-user.target
```

与 `api.sh` 对齐的点（别漏）：

- `FASTEMBED_CACHE_PATH` 必须指仓库内持久目录（默认落 `/tmp`，重启机器就没了）。
- `HF_HUB_OFFLINE=1`（否则加载等 139 秒）。
- `GAMEGUIDE_LOG_FILE` 让进程自己轮转（8MB×3）。
- `TimeoutStopSec=60` ≥ `api.sh` 的 30 秒优雅等待，来得及把在途流式请求跑完。

**需要 sudo 的步骤由用户自己执行**（助手不代劳）：

```bash
sudo cp /data/learning/agent/scripts/deploy/gameguide-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now gameguide-api
```

切换前先停掉 `api.sh` 起的旧进程，避免两个进程抢 8765：

```bash
kill $(cat /data/learning/agent/api_server.pid)
```

之后 `api.sh` 的角色从「起进程」改为「重启 unit」（同文件里改一行即可）：

```bash
sudo systemctl restart gameguide-api
```

（若暂时没有 sudo，退化方案是 crontab `@reboot` 拉一次——只能上电拉起，
挂了不会自愈，不推荐。）

## 4. 验收

- push 一次触发 Actions，绿；把 run URL 与 CI 的 passed/skipped 数字记进 §1。
- `ruff check .` 本地 0 错。
- `systemctl is-active gameguide-api` → `active`；`systemctl status gameguide-api` 无告警。
- `curl -s 127.0.0.1:8765/api/status` 正常；`ss -ltnp | grep 8765` 只有 unit 那一个进程。
- 模拟崩溃自愈：`kill -9 <pid>`，5 秒内 `systemctl is-active` 回 `active`，
  `journalctl -u gameguide-api -n 20` 有重启记录。
- 重启机器后 API 自己回来（用户自行选时机做，做完在 §5 记一行）。

## 5. 执行记录

| 日期 | 动作 | 结果 |
|---|---|---|
| — | — | 待执行 |

## 6. 风险

- **两个进程抢端口**：切 unit 前必须先确认旧进程退了（T0 步骤里已写）。
- **`MemoryMax` 开太紧**：触顶会被 OOM-kill，Restart=always 会拉起，但可能循环重启；
  所以先不开，按实测 RSS（754MB）留足余量再开。
- **CI 首次跑挂**：先区分「依赖装不上」与「本地有而 CI 没有的文件」，
  后者走 skipif 属预期；前者把 pip 日志贴出来再定，不改测试。
- 回滚：删掉 workflow 与 unit 文件即可，`api.sh` 仍能起进程。
