# 构建清单（Build Manifest）— 产物可追溯与部署校验

> 2026-12-14 引入。动机与设计讨论见本文末尾「为什么不做 Git LFS / DVC」。

## 解决什么问题

向量库、SQLite 这类**构建产物不进 git**（历史重写把它们清出仓库就是这个原因），
但「不进版本控制」不等于「不需要管理」。之前线上出过两类事故，都是缺这份清单：

1. **来源不可考**：BG3 检索全零命中，排查时要回答「线上这个库是哪版代码、
   哪个 embedding 模型、什么参数建的」，只能靠翻聊天记录和猜。
2. **完整性无校验**：scp 直接覆盖线上目录，传一半、传坏、传混版本都直接上线，
   且无法回滚对比。

Manifest 是每次构建落在产物目录里的一份小 JSON（`manifest.json`），
相当于产物的**身份证 + 质检单**，回答三个问题：

- **这是什么**：游戏、产物类型、文档/分块/向量数量；
- **谁建的**：代码 commit（`--dirty` 会留痕）、embedding 模型、切分参数、
  构建时间、构建机；
- **怎么验证**：产物各文件的 size + sha256。

## 清单格式（schema v1）

两类产物，两种布局：

- **目录型**（向量库）：清单是目录里的 `manifest.json`，哈希 `index.faiss` /
  `index.pkl` 两个文件（`HASHED_FILES` 常量）；
- **单文件型**（SQLite、entities.txt、entities_vec.npz）：清单是产物旁的
  **sidecar** `<文件名>.manifest.json`（如 `hk_data.db.manifest.json`），
  哈希产物本身。`kind` 取值：`vectorstore` / `sqlite` / `entities` /
  `entities_vec`；`entities_vec` 依赖 embedding 模型（换模型必须重导），
  清单里必带 `embedding_model`。

```json
{
  "schema": 1,
  "kind": "vectorstore",
  "game": "baldurs_gate3",
  "built_at": "2026-12-14T15:30:00+08:00",
  "builder": {"host": "macbook", "python": "3.13.x", "fastembed": "0.5.1"},
  "git": {"commit": "ce71c75…", "describe": "ce71c75-dirty"},
  "embedding_model": "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
  "chunking": {"chunk_size": 800, "chunk_overlap": 160, "title_prepended": true},
  "stats": {"docs_en": 9342, "docs_zh": 0, "docs_struct": 1200,
            "chunks": 66698, "vectors": 66698},
  "files": {
    "index.faiss": {"size": 102435840, "sha256": "…"},
    "index.pkl":   {"size": 47185920,  "sha256": "…"}
  }
}
```

单文件型的 `stats` 按产物不同：SQLite 是 `{"tables": N, "rows": M}`，
entities 是 `{"terms": N}`；无 `chunking` 段。

## 流水线位置

```
ingest_game.py / mac_build.py          vectorstores.sh                     服务器
build_game_db.py / export_entities.py        │                               │
        │                                    │                               │
  构建产物 ──► 写 (sidecar) manifest ──► scp 产物+清单 ──► verify_manifest ──► 原子切换
                    到产物旁              到 incoming          不符则拒绝上线   （DB/向量库保留 .bak）
```

- **构建侧**：四个构建脚本在产物写盘后自动写清单（向量库在保存+自检后），
  清单随产物一起 scp，不需要额外传输步骤。
- **部署侧**：`vectorstores.sh` 对每类产物都在原子切换**之前**用服务器上的
  `python3 -m rag_agent.build_manifest verify <incoming>` 核对清单。
  文件缺失 / 大小不符 / sha256 不符 → 拒绝切换、退出码 1，
  incoming 留在服务器上待排查；旧版产物（无清单）警告放行，
  并顺手清掉远端可能残留的旧 sidecar，建议尽快重建出带清单的产物。
- **校验模块只用标准库**：服务器不装项目依赖也能跑
  （`sys.path.insert(0, "<repo>/src")` 后直接 import）。
- 清单文件本身 `*.manifest.json` 已入 `.gitignore`：它是本地构建的元数据，
  随产物走部署通道，不进 git。

手工查看/校验线上某个产物的来源（文件或目录都行）：

```bash
cd /data/learning/agent
python3 -m rag_agent.build_manifest show games/baldurs_gate3/vectorstore
python3 -m rag_agent.build_manifest verify games/hollow_knight/hk_data.db
```

## 排查 playbook

| 症状 | 用清单怎么查 |
|---|---|
| 检索质量突然退化 | `show` 对比新旧库的 `git.describe` / `chunking` / `stats.chunks`，先确认是不是同参数重建 |
| 怀疑部署传错版本 | `verify` 线上目录；再对比 Mac 本地同名库的 manifest `files.*.sha256` |
| 「这库是哪个模型建的」 | 看 `embedding_model`——换模型必须全量重建（AGENTS.md 血泪教训），清单是唯一能事后证明的地方 |
| 检索/语义路由集体变差但库没动过 | 看 `builder.fastembed`：fastembed 0.5.1（CLS）与 0.8.0（mean）pooling 不同，向量不同源，两端版本必须一致 |
| dirty 构建混进线上 | `git.describe` 带 `-dirty` 后缀即构建时有未提交改动，追溯时优先怀疑 |

## 为什么不做 Git LFS / DVC

- **Git LFS**：GitHub 免费额度 1GB 存储 + 1GB/月带宽，8 个游戏的向量库
  直接撞配额；服务器还要装 git-lfs。产物本来就**可重建**，纳回 git 工作流
  收益不大。
- **DVC**：需要自己挂远端存储（S3/OSS），对小项目是过度工程。
- 现在的「源码进 git、产物可重建 + manifest 可校验可回滚」覆盖了我们的实际
  需求；等多机构建或 CI 发版时，再考虑把产物 tarball 传对象存储/GitHub
  Releases，届时 manifest 直接复用为 Release 的校验单。

## 已知边界

- 目录型产物只校验 `index.faiss` / `index.pkl` 两个文件（`HASHED_FILES`），
  目录里新增其他关键文件时要同步更新这个常量。
- 构建产物与清单都在 `.gitignore` 里，只走部署通道分发；换一台 Mac 构建，
  产物和清单一起重出即可，无需从别处同步。
- 运行时数据（`data/turns`、feedback、sessions.db）不属于构建产物，
  不适用本机制——它需要的是备份策略（见 docs/SERVER_SIDE_TASKS.md 的
  运行时备份待办）。
