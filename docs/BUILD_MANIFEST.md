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

```json
{
  "schema": 1,
  "kind": "vectorstore",
  "game": "baldurs_gate3",
  "built_at": "2026-12-14T15:30:00+08:00",
  "builder": {"host": "macbook", "python": "3.13.x"},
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

## 流水线位置

```
ingest_game.py / mac_build.py          vectorstores.sh                     服务器
        │                                    │                               │
  构建 FAISS ──► 写 manifest.json ──► scp 到 incoming ──► verify_manifest ──► 原子切换
                                       （目录内含清单）    不符则拒绝上线      （保留 .bak 旧版）
```

- **构建侧**：两个构建脚本在保存+自检后调用
  `rag_agent.build_manifest.write_manifest()`，清单随 vectorstore 目录一起 scp，
  不需要额外传输步骤。
- **部署侧**：`vectorstores.sh` 在原子切换**之前**，用服务器上的
  `python3 -m rag_agent.build_manifest verify <incoming>` 核对清单。
  文件缺失 / 大小不符 / sha256 不符 → 拒绝切换、退出码 1，
  incoming 目录留在服务器上待排查；旧版库（无 manifest）警告放行，
  建议尽快重建出带清单的库。
- **校验模块只用标准库**：服务器不装项目依赖也能跑
  （`sys.path.insert(0, "<repo>/src")` 后直接 import）。

手工查看线上某个库的来源：

```bash
cd /data/learning/agent
python3 -m rag_agent.build_manifest show games/baldurs_gate3/vectorstore
python3 -m rag_agent.build_manifest verify games/baldurs_gate3/vectorstore
```

## 排查 playbook

| 症状 | 用清单怎么查 |
|---|---|
| 检索质量突然退化 | `show` 对比新旧库的 `git.describe` / `chunking` / `stats.chunks`，先确认是不是同参数重建 |
| 怀疑部署传错版本 | `verify` 线上目录；再对比 Mac 本地同名库的 manifest `files.*.sha256` |
| 「这库是哪个模型建的」 | 看 `embedding_model`——换模型必须全量重建（AGENTS.md 血泪教训），清单是唯一能事后证明的地方 |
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

- 目前清单只覆盖**向量库**。SQLite（`build_game_db.py`）和实体索引
  （entities.txt / entities_vec.npz）还没有 manifest，部署时也不校验哈希——
  它们坏掉的表现是查询报错而非静默垃圾结果，风险低一档，后续可按同模式补。
- 清单只校验 `index.faiss` / `index.pkl` 两个文件（`HASHED_FILES`），
  目录里新增其他关键文件时要同步更新这个常量。
