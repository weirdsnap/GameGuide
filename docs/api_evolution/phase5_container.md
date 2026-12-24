# 阶段 5 · 容器化部署（Docker）

状态：待执行（前置阶段 4；契约探针 `/healthz` 来自阶段 1）
预计：1 天
行为变化：无（监听地址、路由、SSE 协议、数据路径都不变，只是部署形态变）

---

## 0. 目标与收益

把「仓库 + 手动 venv + api.sh 后台进程」换成「镜像 + compose 声明式部署」，为了
拿到企业里跑得通的那套工程实践，同时让部署更快：

- **可复现构建**：系统 Python、apt 依赖、环境变量差异全部消失；依赖锁死在
  `requirements.txt`（`fastembed==0.5.1` 钉死更关键——换版本 = 语义空间静默切换）。
  **构建在 CI 完成**（阶段 2 §1 `image` job，构建产物推 GHCR），服务器 2 核不用扛
  pip install 的 5–8 分钟。
- **快速部署**：新机器 / 重装系统只差一份 `.env` + 挂载数据目录，
  `docker compose pull && up -d` 两条命令起服务；不再人工建 venv、装依赖。
- **自愈与开机自启**：`restart: unless-stopped` 接管阶段 2 里 systemd 的角色，
  进程挂了自动拉起、机器重启后自动回来（当前遗留缺口）。
- **声明式运维**：compose 文件就是部署事实来源，升级 = 重建镜像 + `up -d`，
  回滚 = 回到旧提交重建或直接起宿主机 `api.sh`。
- **部署与产物解耦**：向量库、SQLite、fastembed 缓存仍是宿主机目录 + bind mount，
  `vectorstores.sh` 上传流程零改动，重建向量库**不需要**重建镜像。

范围红线：**单容器、单进程**，不做多 worker（内存红线，见总纲 §1）、不引入
K8s / Swarm / 集群编排、不把数据卷换成网络存储、不做镜像仓库（GHCR 留作可选项，不在本阶段）。

## 1. 现状与约束（2026-12-21 实测）

| 项 | 实况 | 对容器方案的影响 |
|---|---|---|
| 宿主 | Ubuntu 24.04，2 vCPU / 3.72G，磁盘 29G 可用 | 镜像约 1.5–2G，盘够 |
| Docker | 29.5.2 + Compose v5.1.4 已装；`snap` 用户在 `docker` 组 | 部署命令**不需要 sudo**（用户自己跑即可） |
| 内存 | API RSS 实测 754MB，available 约 1.8G | 内存上限先不开，观察一周再收紧 |
| 网络 | `api_config.json` 写 `host=127.0.0.1`、`port=8765`；Caddy 8443 反代 | 只能走 `network_mode: host`，见下 |
| 看板闸门 | `dashboard_denied` 要求 `request.remote ∈ (127.0.0.1, ::1)`，否则 404 | 来源 IP 必须是真回环 |
| 客户端 IP | `_client_ip` 只在 remote ∈ `trusted_proxies`（127.0.0.1/::1）时采信 X-Forwarded-For | 同上看板，来源 IP 不能变 |
| 路径假设 | `project_root = Path(__file__).parent`；`data/`、`games/`、`api_config.json`、`.cache/fastembed` 全相对它 | 容器里 `WORKDIR=/app`，挂载点到同名路径 |
| 属主 | `id snap` → uid **1002** / gid **1003** | 容器内用户用同一 uid:gid，bind mount 才能写 |
| 配置 | `api_config.json`、`.env` 都在 `.gitignore` | 不能进镜像，运行期挂载 / `env_file` |

**为什么必须 `network_mode: host`**：Docker 的 `-p 127.0.0.1:8765:8765` 经 docker-proxy
转发后，aiohttp 看到的 `request.remote` 是网桥网关（172.17.0.1），不是 127.0.0.1。
后果有两处且都是静默的：看板的回环闸门把所有请求（包括隧道进来的合法访问）判 404；
`_client_ip` 不再信任网关地址，拿不到真实客户端 IP，turn 记录与限流口径同时失真。
host 网络下容器与宿主共用网络栈，`127.0.0.1:8765` 与现在完全一致，Caddy 也不用改。

## 2. Dockerfile（放仓库根）

```dockerfile
# syntax=docker/dockerfile:1
# 大版本必须与生产解释器一致（当前 3.13，见阶段 2 §1；执行前 .venv/bin/python -V 确认）
FROM python:3.13-slim

# 容器里没有 .git，version 由构建参数注入（见 §5-2）
ARG GAMEGUIDE_VERSION=unknown
ENV GAMEGUIDE_VERSION=${GAMEGUIDE_VERSION}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HUB_OFFLINE=1 \
    FASTEMBED_CACHE_PATH=/app/.cache/fastembed

WORKDIR /app

# 时区数据：额度按天重置与 turns 分桶走 time.localtime()（api_server.py:206/448），
# 容器默认 UTC 会让额度在北京时间早 8 点重置——slim 未必带 tzdata，显式装（见 §9）
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

# 依赖层单独缓存：requirements.txt 没变就不重装（faiss/chromadb/fastembed 占大头）
COPY requirements.txt ./
ARG PIP_INDEX_URL=""
RUN pip install --no-cache-dir ${PIP_INDEX_URL:+-i "$PIP_INDEX_URL"} -r requirements.txt

# 应用代码（api_config.json / .env / data / games 不入镜像，运行期挂载）。
# --chown 顺带完成属主对齐：不要事后 chown -R，那会把前面每层的文件整体复制一遍，
# 镜像白白变胖
COPY --chown=1002:1003 api_server.py ./
COPY --chown=1002:1003 src/ ./src/
COPY --chown=1002:1003 scripts/ ./scripts/
COPY --chown=1002:1003 web/ ./web/

# uid:gid 对齐宿主机 snap（1002:1003），bind mount 的 SQLite/JSONL 才能写。
# slim 里没有 gid 1003，必须先 groupadd 再 useradd——缺了这步构建直接报
# "group '1003' does not exist"（评审 2026-12-23 发现的构建错误，勿回退）
RUN groupadd -g 1003 app && useradd -u 1002 -g 1003 -M -s /usr/sbin/nologin app
USER 1002:1003

EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4).status == 200 else 1)"]

CMD ["python", "api_server.py"]
```

要点：

- **slim 不用 alpine**：faiss-cpu / onnxruntime / chromadb 是 manylinux wheel，
  musl 上没有对应包，装不上或要源码编译（2 核编译必挂）。
- 依赖层与代码层分开 `COPY`，改业务代码不触发重装依赖（否则每次 5–8 分钟）。
- `scripts/` 必须进镜像：`api_server.py` 有 `from scripts.analysis import report`
  与看板统计，缺了直接 import 失败。
- `api_config.json` 不进镜像（gitignore）：挂载缺失时 `load_config()` 会尝试写文件，
  只读挂载下会抛错——所以以读写方式挂宿主机那份，别挂 `:ro`。
- `HEALTHCHECK` 只探存活（阶段 1 的 `/healthz`）；**不要用 `/readyz`**：磁盘满 /
  向量库缺失时 readyz 会 503，容器被反复重启也修不了这两种故障，就绪判断留给人和 Caddy。
  若阶段 1 尚未落地就做本阶段，先临时换成 `/api/status`。
- `HF_HUB_OFFLINE=1` 必须带（否则 fastembed 0.5.1 加载时联网查快照，直连超时等 139 秒）。
- 构建机器没有 huggingface 访问，也不要装任何模型：模型缓存是挂载进来的。

`.dockerignore`（新增）：

```
.git
.venv
.cache
data
games
tests
docs
*.log
*.log.boot
*.pid
*.db
*.db-shm
*.db-wal
__pycache__
.pytest_cache
.env
api_config.json
```

## 3. compose.yaml（放仓库根）

```yaml
services:
  api:
    image: ghcr.io/weirdsnap/gameguide-api:${GAMEGUIDE_TAG:-latest}  # CI 构建推送（阶段 2 §1 image job）
    # 本地构建兜底（GHCR 不可达时）：取消注释并 docker compose build
    # build:
    #   context: .
    #   args:
    #     GAMEGUIDE_VERSION: local
    container_name: gameguide-api
    network_mode: host            # 必须：见 §1，看板闸门与客户端 IP 依赖真回环来源
    restart: unless-stopped       # 自愈 + 开机自启（替代阶段 2 的 systemd unit）
    stop_grace_period: 60s        # 对齐 api.sh 的 30s 优雅等待；默认 10s 会砍断在途流式
    env_file: .env                # DeepSeek key 等，宿主机文件，不入镜像
    environment:
      TZ: Asia/Shanghai        # 必须：配额日期/turns 分桶按本地时区（见 §9）
      FASTEMBED_CACHE_PATH: /app/.cache/fastembed
      HF_HUB_OFFLINE: "1"
      GAMEGUIDE_LOG_FILE: ""      # 留空 → 只写 stdout，交给 docker json-file 轮转
    volumes:
      - ./data:/app/data
      - ./games:/app/games
      - ./.cache/fastembed:/app/.cache/fastembed:ro
      - ./api_config.json:/app/api_config.json
    logging:
      driver: json-file
      options:
        max-size: "8m"            # 与进程自带轮转同档：8MB × 3
        max-file: "3"
    # 内存上限先不开：RSS 实测 754MB，available 约 1.8G，观察一周再定（同阶段 2 §5）。
    # 开时用：
    # deploy:
    #   resources:
    #     limits:
    #       memory: 1600m
```

要点：

- 用了 `network_mode: host` 就**不能**再写 `ports:`（compose 直接报错），这是刻意的硬约束。
- `data/`、`games/` 用 bind mount 而不是 named volume：宿主机上 `vectorstores.sh`
  仍往 `/data/learning/agent/games` 传文件，容器只是读者；数据路径与现有运维脚本零冲突。
- `.cache/fastembed` 只读挂载：运行期不该往模型缓存写东西，只读能提前暴露路径写错。
- `GAMEGUIDE_LOG_FILE` 显式置空：`setup_logging()` 只在这个变量非空时才加
  RotatingFileHandler，空串走 StreamHandler → `docker logs` / json-file 轮转，
  避免同一份日志双写两份。
- `.env` 里若还有 `GAMEGUIDE_*` 开关（SERVER_HISTORY 等），`env_file` 统一带进来，
  `environment` 里只覆盖容器特有的两项。
- 重启策略 `unless-stopped` 而不是 `always`：手工 `docker compose stop` 后，
  机器重启**不会**自作主张拉起——做维护窗口时这点比 `always` 可控。

## 4. 部署 / 升级 / 回滚

首次切换（用户自己执行，docker 组权限，无需 sudo；先停宿主机旧进程再起容器，
避免两个进程抢 8765）：

```bash
# 预检：bind mount 单文件若不存在，Docker 会自动创建同名目录挂进去，
# load_config() 写入时报 IsADirectoryError，排障很迷惑——先确认文件在
test -f /data/learning/agent/api_config.json
kill $(cat /data/learning/agent/api_server.pid)
docker compose -f /data/learning/agent/compose.yaml pull
docker compose -f /data/learning/agent/compose.yaml up -d
```

日常升级（收口偏好：拉运维文件 → 拉镜像 → 起）：

```bash
cd /data/learning/agent && git pull && docker compose pull && docker compose up -d
```

说明：

- **镜像是交付单元**：CI 的 `image` job 在每次 main 合并后构建并推送
  `ghcr.io/weirdsnap/gameguide-api:<short sha>` 与 `:latest` 两个 tag。
  服务器只做 pull（秒级），2 核本地 build 的 5–8 分钟成为历史。
- **`git pull` 在 pull 模式下只为拿 compose.yaml 等运维文件**——代码在镜像里，
  服务器工作区不再参与运行（`data/`、`games/`、`.cache` 仍是 bind mount 的运行资产）。
- **GHCR 可见性**：首次推送后到仓库 Packages 页把 `gameguide-api` 设为 public；
  否则服务器要先 `docker login ghcr.io`（PAT 勾 `read:packages`）。
- 升级完 `docker image prune -f` 清掉悬空旧镜像（盘上 29G 可用但别放任涨）；
  回滚版本留 `GAMEGUIDE_TAG=<short sha>` 指定旧镜像即可。
- **向量库 / SQLite 更新流程不变**：`vectorstores.sh` 传到宿主机 `games/` 后，
  `docker compose restart api` 即可生效（进程启动时加载 FAISS，与现在一样）。
- **回滚**（30 秒内）：`GAMEGUIDE_TAG=<旧 sha> docker compose up -d`——
  镜像 tag 就是提交号，回滚**不需要** revert 代码；
  `docker compose down` 后 `bash scripts/deploy/api.sh` 仍是最后的逃生口，
  宿主机 `.venv` 与 `api.sh` 都保留，不删。
- **systemd 与容器的关系**：做了本阶段就**不装**阶段 2 §5 的 systemd unit，
  容器 `restart` 策略接管守护与自启；阶段 2 的 CI 与 ruff 照做，互不影响。
- 新增 `scripts/deploy/docker.sh` 可选：只做 `pull|up|down|logs|status` 五个子命令的
  壳，一条命令一个动作（给不想记 compose 参数的日常操作用）。

## 5. 需要动的代码/配置（很少）

1. 新增 `Dockerfile`、`.dockerignore`、`compose.yaml`（纯运维文件，不动业务逻辑）。
2. **version 注入**：`/api/status` 的 `_app_version()` 靠 `git describe`，容器里没有
   `.git` → 退回 `config["version"]`（`unknown`）。最小改法：`_app_version()` 开头加
   `os.environ.get("GAMEGUIDE_VERSION")` 优先返回；值由 CI 的 `image` job 用
   build arg 传入（提交 short sha，见阶段 2 §1），本地兜底构建时传
   `GAMEGUIDE_VERSION=local`。一条测试覆盖：
   环境变量存在时 `/api/status` 的 version 等于它。
3. 其余零改动：看板闸门、`_client_ip`、SSE、限额限速、日志轮转逻辑全部复用
   （host 网络 + 环境变量覆盖已覆盖全部差异）。

## 6. 验收

- `docker compose ps` → `Up ... (healthy)`（HEALTHCHECK 转 healthy）。
- `docker compose pull` 秒级完成，`docker images` 里能看到 `ghcr.io/.../gameguide-api:<short sha>`。
- `docker compose exec api date +%Z` 输出 `CST`（时区没漂，见 §9）。
- `curl -s 127.0.0.1:8765/healthz` 200，且 `/api/status` 的 version 不是 unknown。
- 看板闸门三条仍然成立：本机直连 `/dashboard` 200；带 `X-Forwarded-For` 404；
  经 Caddy 的公网请求 404。
- 一次非流式 + 一次流式 ask 正常（看到 `: open`、token、`done`）；
  流式回答途中 `docker compose restart api` 时在途请求能收完（stop_grace_period 生效）。
- 自愈：`docker kill gameguide-api` 后 `restart: unless-stopped` 10 秒内拉起，
  `docker compose ps` 回 healthy，`docker logs --tail 20` 有启动行。
- 机器重启后 API 自己回来（用户选时机做，做完记进 §7）。
- 资源：`docker stats --no-stream gameguide-api` 的 MEM 与宿主机进程对照
  （≈754MB，宿主 `available` 仍 >1G）；`docker logs` 看不到双写。
- 全量 pytest 照旧在宿主机跑（本阶段除 §5-2 的 1 行外不改代码）：
  `.venv/bin/python -m pytest tests/ -q`，数字只增不减；
  新增一条「`GAMEGUIDE_VERSION` 优先」用例与若干部署契约测试（见下）。
- 建议同时落 `tests/test_deploy_contract.py`（纯文本断言，不启容器）：
  `compose.yaml` 含 `network_mode: host` 且无 `ports:`、`stop_grace_period >= 60s`、
  `image` 指向 `ghcr.io/`（防手滑改回本地 build）、
  `Dockerfile` 非 root（有 `USER`）、`requirements.txt` 仍是 `fastembed==0.5.1`、
  `.dockerignore` 排除 `data` 与 `games`。这几条一被改错就是线上静默事故，值得钉成测试。

## 7. 执行记录

| 日期 | 动作 | 结果 |
|---|---|---|
| — | — | 待执行 |

## 8. 风险与不做

- **误改回 bridge + `ports:`**：看板全 404、客户端 IP 变网关地址，且没有报错——
  靠 §6 的契约测试挡住。
- **忘记挂 `.cache/fastembed` 或漏 `HF_HUB_OFFLINE=1`**：启动等 139 秒甚至检索失败。
- **双进程抢端口**：切换前确认旧进程退了（`ss -ltn | grep 8765` 为空或只剩容器）。
- **镜像构建失败**：构建在 CI 跑（内存充足），服务器的 OOM 风险已随构建外移消失；
  CI 构建挂了只会没有新镜像可 pull，线上不受影响——这正是构建/运行分离的容错收益。
- **磁盘增长**：每次 pull 新版本会留旧镜像，定期 `docker image prune -f`；
  json-file 日志上限 8MB × 3，不会像老式 jsonl 一样无限涨。
- **容器里的 git 缺失**：version 变 unknown 会让监控误判；§5-2 必须一起上。
- **GHCR 不可达**：compose.yaml 里保留注释掉的 `build:` 兜底路径，
  临时取消注释 `docker compose build && up -d` 即可，不要因此改回服务器本地构建为主。
- **时区漂移**：漏装 tzdata 或漏设 `TZ` 会让额度重置点与 turns 分桶静默漂到 UTC，
  没有任何报错——靠 §6 的 `date +%Z` 验收项与 §9 说明挡住。
- 不做：K8s、Swarm、多容器拆分（API/前端不拆）、镜像推送 GHCR（可后续单独加）、
  容器内跑 embedding 构建（红线）、把 `data/` 放进 named volume 迁移到 `/var/lib/docker`
  （数据必须留在 `/data/learning/agent/data`，分析脚本与运维脚本都按这个路径读）。

## 9. 设计补强（2026-12-23 评审补充）

**容器时区必须显式钉住（评审新发现的静默漂移点）**

额度按天重置与 turns 落库分桶都走 `time.localtime()`（实证：`api_server.py:206` 的
`_day_key`、`:448`/`:481` 的按日分桶），容器默认时区是 UTC——不设 `TZ` 的话，
每日额度会在北京时间早上 8 点重置、`data/turns/*.jsonl` 按 UTC 日期分文件，
全部静默出错、没有任何报错。所以 Dockerfile 里显式装 `tzdata`、compose 里设
`TZ=Asia/Shanghai` 两处一起钉（`time.localtime` 走 libc 时区库，Python 侧的
`zoneinfo`/pip 版 tzdata 帮不上忙）。验收项：`docker compose exec api date +%Z` → `CST`。

**升级停机窗口是存在的，写明可接受**

host 网络 + 单容器做不了滚动升级：`up -d` 重建容器的几秒里 8765 没人接。
可接受的依据是启动路径上**不加载 FAISS**——`vectorstore._load_vectorstore` 的
lru_cache 在首次检索才触发，停机窗口 ≈ 进程 import + 绑端口（秒级）。
代价转移到了升级后的第一个请求（首个游戏的首次检索要读库，BG3 为数秒）。
运维预期写死：升级瞬间的失败请求重试即可，不追求零停机；若哪天要追求，
那是双容器 + 端口切换的议题，不在本阶段范围。

**构建加速：可选的 pip 镜像 build arg**

服务器在国内，依赖变更时 `pip install` 直连 PyPI 可能拖到十几分钟。Dockerfile 的
`ARG PIP_INDEX_URL` 就是为此留的口子（本地兜底构建用；CI 构建默认走 PyPI）：不传走默认
PyPI（可复现性承诺不变），构建慢时传
`PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple docker compose build`。
依赖集合本身不变，变的只是下载源。

**chromadb 疑似死依赖，移除可明显瘦身（阶段 5 前置小项）**

`requirements.txt:16` 声明了 `chromadb>=0.5.0`，但 2026-12-23 全仓 `.py` grep
零引用（已排除 venv）——它拖着一串传递依赖，是镜像体积与安装时长的大头之一。
做法：单独一个提交移除 + 全量 pytest + 一次 `mac_prepare_build.sh` 建库冒烟，
确认无隐藏引用（动态 import、插件式加载）后再进容器阶段；
若发现隐藏引用则保留，并回来把本条划掉注明原因。
