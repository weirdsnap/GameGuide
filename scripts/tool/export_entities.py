"""导出路由实体索引（entities.txt）——采集/建库产物 → 信号词。

设计见 docs/ROUTING_ENTITY_INDEX_PLAN.md。数据源合并：
  1. FAISS docstore 的 title 集合（建库管线已统一清洗，覆盖全部游戏）
  2. SQLite DB 各表 name 列（有 DB 的游戏；BG3 无 DB 自动跳过）
  3. glossary 的 name_zh + variants（有术语表的游戏，中文实体唯一来源）

过滤：≥2 字、排除游戏名/别名、排除 GENERIC_SIGNALS 通用词、排除 _GENERIC_TERMS、
排除纯标点数字。
独占性（跨游戏撞词黑名单）不在此处理——运行时由 rag_agent.entities 动态计算，
新增游戏无需重跑老游戏。

用法：python3 scripts/tool/export_entities.py [--game <game>|all]
refetch_wiki.py 等新采集流程抓完后可调用本脚本的 export_one() 顺手刷新。
"""
import argparse
import json
import pickle
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv  # noqa: E402
load_dotenv()  # 必须在 rag_agent 导入前（HF_* 环境变量生效）

from rag_agent.game_registry import GAME_REGISTRY  # noqa: E402
from rag_agent.game_router import GENERIC_SIGNALS  # noqa: E402

# 通用页面/类别名词黑名单（2026-12-08 真实查询扫出）：wiki 分类页或 DB 里
# 的通用概念词混进索引后，词面独占通道给 W_EXCLUSIVE=1.0 硬证据——
# 「新手武器推荐」「这个boss打不过」会被 terraria 的「武器」「boss」拽走。
# 这些词没有路由价值（泛指概念，任何游戏都可能有），导出时剔除。
# 与 entities.py 的 _SEMANTIC_STOP_ROOTS 语义通道黑名单是两个层面：
# 这里是「词面通道的词源清洗」，那里是「公共子串词根过滤」，别合并。
_GENERIC_TERMS = {
    "武器", "武器列表", "装备", "护甲", "防具", "饰品", "道具", "物品", "物品列表",
    "技能", "法术", "怪物", "敌人", "任务", "地图", "角色", "职业", "攻略", "新手",
    "指南", "boss", "bosses", "weapon", "weapons", "armor", "armour", "item", "items",
    "quest", "quests", "skill", "skills", "npc", "enemy", "enemies",
    "character", "characters", "map", "maps",
}


def _titles_from_faiss(vs_dir: Path) -> set:
    """直接从 index.pkl 读 docstore title（不加载 embedding/向量，轻量）。"""
    pkl = vs_dir / "index.pkl"
    if not pkl.is_file():
        return set()
    try:
        with open(pkl, "rb") as f:
            docstore, _id_map = pickle.load(f)
        docs = getattr(docstore, "_dict", None) or {}
        return {(d.metadata or {}).get("title", "").strip()
                for d in docs.values()} - {""}
    except Exception as e:
        print(f"  ⚠️ 读取 FAISS title 失败 {vs_dir}: {e}")
        return set()


def _names_from_db(db_path: Path) -> set:
    if not db_path.is_file():
        return set()
    out = set()
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        for (t,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"):
            try:
                for (n,) in conn.execute(f'SELECT name FROM "{t}"'):
                    if n:
                        out.add(str(n).strip())
            except Exception:
                pass  # 无 name 列的表跳过
        conn.close()
    except Exception as e:
        print(f"  ⚠️ 读取 DB name 失败 {db_path}: {e}")
    return out


def _zh_from_glossary(data_dir: Path) -> set:
    out = set()
    for gp in data_dir.glob("*glossary*.jsonl"):
        try:
            for line in open(gp, encoding="utf-8"):
                d = json.loads(line)
                if d.get("name_zh"):
                    out.add(str(d["name_zh"]).strip())
                for v in d.get("variants", []):
                    out.add(str(v).strip())
        except Exception as e:
            print(f"  ⚠️ 读取 glossary 失败 {gp}: {e}")
    return out


def export_one(game_key: str, cfg: dict) -> Path:
    """合并三类来源，过滤后写 games/<game>/data/entities.txt。返回路径。"""
    game_dir = ROOT / "games" / cfg["dir"]
    data_dir = game_dir / "data"
    terms = set()
    terms |= _titles_from_faiss(game_dir / "vectorstore")
    terms |= _names_from_db(game_dir / cfg["db_file"])
    terms |= _zh_from_glossary(data_dir)

    # 排除集合：游戏名各形态 + aliases + 通用词
    excluded = {cfg["name"].strip().lower()}
    for part in ("name_short",):
        if cfg.get(part):
            excluded.add(cfg[part].strip().lower())
    excluded |= {str(a).strip().lower() for a in cfg.get("aliases", [])}
    excluded |= {s.lower() for s in GENERIC_SIGNALS}
    excluded |= _GENERIC_TERMS
    excluded.discard("")

    clean = set()
    for t in terms:
        tl = t.lower().strip()
        # 长度 ≥2（中文字符计 1）、非纯标点数字、不在排除集合
        if len(tl) < 2 or tl in excluded or not any(c.isalnum() for c in tl):
            continue
        clean.add(tl)

    out = data_dir / "entities.txt"
    out.write_text("\n".join(sorted(clean)) + "\n", encoding="utf-8")
    # 构建清单（docs/BUILD_MANIFEST.md）：sidecar 随 entities.txt 一起 scp，
    # 部署侧据此核对 sha256
    from rag_agent.build_manifest import write_file_manifest
    write_file_manifest(game_key, out, kind="entities", stats={"terms": len(clean)})
    print(f"✅ {game_key}: {len(clean)} 个实体词 → {out.relative_to(ROOT)}")
    return out


def export_vectors() -> Path:
    """把全部游戏的 entities.txt 合并 embed 成全局向量索引
    （data/entities_vec.npz，float16 压缩，进 git 服务器 pull 即用）。

    语义路由用：译名变体（石匠工会→石匠公会）在向量空间天然接近，
    无需维护 variants 表。服务器跑不动 fastembed，所以文件必须进 git。
    """
    import numpy as np
    from rag_agent.vectorstore import get_embeddings

    terms, games = [], []
    for key in sorted(GAME_REGISTRY):
        cfg = GAME_REGISTRY[key]
        p = ROOT / "games" / cfg["dir"] / "data" / "entities.txt"
        if not p.is_file():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            t = line.strip()
            if t:
                terms.append(t)
                games.append(key)

    print(f"共 {len(terms)} 个实体词，开始 embed（fastembed 本地推理）...")
    emb = get_embeddings()
    vecs = np.array(emb.embed_documents(terms), dtype=np.float16)
    out = ROOT / "data" / "entities_vec.npz"
    np.savez_compressed(out, terms=np.array(terms), games=np.array(games),
                        vecs=vecs)
    # 构建清单（docs/BUILD_MANIFEST.md）：向量索引与 embedding 模型同源，
    # 换模型必须重导，模型名必须进清单
    import os
    from rag_agent.build_manifest import write_file_manifest
    from rag_agent.config import FASTEMBED_MODEL
    write_file_manifest(
        "global", out, kind="entities_vec",
        stats={"terms": len(terms)},
        embedding_model=os.environ.get("FASTEMBED_MODEL", FASTEMBED_MODEL),
    )
    print(f"✅ 向量索引 → {out.relative_to(ROOT)} "
          f"({out.stat().st_size/1e6:.1f}MB, {len(terms)} 词)")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default="all")
    ap.add_argument("--vectors", action="store_true",
                    help="额外生成全局向量索引 entities_vec.npz")
    args = ap.parse_args()

    games = sorted(GAME_REGISTRY) if args.game == "all" else [args.game]
    for g in games:
        cfg = GAME_REGISTRY.get(g)
        if not cfg:
            print(f"跳过未知游戏 {g}")
            continue
        export_one(g, cfg)

    if args.vectors:
        export_vectors()


if __name__ == "__main__":
    main()
