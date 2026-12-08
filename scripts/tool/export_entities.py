"""导出路由实体索引（entities.txt）——采集/建库产物 → 信号词。

设计见 docs/ROUTING_ENTITY_INDEX_PLAN.md。数据源合并：
  1. FAISS docstore 的 title 集合（建库管线已统一清洗，覆盖全部游戏）
  2. SQLite DB 各表 name 列（有 DB 的游戏；BG3 无 DB 自动跳过）
  3. glossary 的 name_zh + variants（有术语表的游戏，中文实体唯一来源）

过滤：≥2 字、排除游戏名/别名、排除 GENERIC_SIGNALS 通用词、排除纯标点数字。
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
    print(f"✅ {game_key}: {len(clean)} 个实体词 → {out.relative_to(ROOT)}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default="all")
    args = ap.parse_args()

    games = sorted(GAME_REGISTRY) if args.game == "all" else [args.game]
    for g in games:
        cfg = GAME_REGISTRY.get(g)
        if not cfg:
            print(f"跳过未知游戏 {g}")
            continue
        export_one(g, cfg)


if __name__ == "__main__":
    main()
