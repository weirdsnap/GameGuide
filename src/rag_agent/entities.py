"""路由实体索引（entities.txt）的加载与匹配。

数据由 scripts/tool/export_entities.py 从采集/建库产物（FAISS title +
DB name + glossary 中文键）导出，运行时只读。索引缺失（老部署未导出）
时静默返回空——detect 行为与之前完全一致，不影响现有链路。

独占性在此计算：同一词出现在 ≥2 个游戏的索引里视为共享词，不参与
路由（2026-12-08 实测 6619 词 99.6% 独占，黑名单仅 26 词，且多为
water/armor 这类通用词与 HK↔丝之歌同系列共享角色）。
设计见 docs/ROUTING_ENTITY_INDEX_PLAN.md。
"""
import logging
import re
from functools import lru_cache
from pathlib import Path

from rag_agent.game_registry import GAME_REGISTRY

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent.parent


@lru_cache(maxsize=1)
def _load_index() -> dict:
    """term(小写) -> frozenset(game_keys)。含跨游戏共享词，过滤在匹配时做。"""
    term_games: dict = {}
    for key, cfg in GAME_REGISTRY.items():
        p = _ROOT / "games" / cfg["dir"] / "data" / "entities.txt"
        if not p.is_file():
            continue
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                term = line.strip().lower()
                if term:
                    term_games.setdefault(term, set()).add(key)
        except Exception as e:
            logger.warning("entities 索引读取失败 %s: %s", p, e)
    return {t: frozenset(g) for t, g in term_games.items()}


def match_exclusive_entities(query: str) -> dict:
    """query 词面命中的独占实体 → {game: [命中词...]}。

    匹配口径与 game_router._match_signal 一致：纯字母词按词边界
    （避免 shadow 命中 shadowheart），含中文/空格等直接子串。
    """
    q = query.lower()
    hits: dict = {}
    for term, games in _load_index().items():
        if len(games) > 1 or len(term) > len(q):
            continue
        if term.isascii() and term.replace("'", "").replace(" ", "").isalpha():
            if not re.search(r'(?<![a-zA-Z])' + re.escape(term) +
                             r'(?![a-zA-Z])', q):
                continue
        elif term not in q:
            continue
        game = next(iter(games))
        hits.setdefault(game, []).append(term)
    return hits


# ══════════════════════════════════════════════
#  语义通道：向量召回 + 字符校验（弱信号）
# ══════════════════════════════════════════════

# 通用词根黑名单：命中词与 query 的公共子串若只是这些词根，说明是
# 「boss怎么打→bosses」「武器推荐→灵体武器」这类通用概念误伤，跳过。
# 「游戏/骑士」是 2026-12-08 实测踩出的漏网词根：「换个游戏」「这游戏怎么玩」
# 靠公共子串「游戏」误命中实体词；「空洞骑士」靠「骑士」给 BG3 加分稀释 conf。
# 「击败」同日扫出：「击败和弦团长」靠公共子串「击败」误命中 BG3 任务实体
# 「击败地精」——击败是动词前缀不是实体信号。任务名里含「击败X」的完整
# 公共子串（≥4 字）不受影响，只挡公共部分恰好是「击败」的命中。
# 注意不放地点类词根（旅店/酒馆——它们是实体名的核心部分，黑名单会误杀
# 「终焉光芒旅店」这类正确命中）。
_SEMANTIC_STOP_ROOTS = {
    "boss", "bosses", "weapon", "weapons", "armor", "armour", "item", "items",
    "quest", "quests", "skill", "skills", "npc", "enemy", "enemies",
    "character", "characters", "map", "maps",
    "武器", "装备", "法术", "任务", "技能", "物品", "敌人", "角色", "地图", "加点",
    "游戏", "骑士", "法师", "战士", "牧师", "猎人", "首领", "勇士", "击败",
}


def _common_substr_len(a: str, b: str) -> int:
    """最长公共子串长度（词都很短，DP 开销可忽略）。"""
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        ai = a[i - 1]
        for j in range(1, len(b) + 1):
            if ai == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


@lru_cache(maxsize=1)
def _load_vectors():
    """entities_vec.npz → (terms, games, 归一化矩阵)。文件缺失返回 None。"""
    p = _ROOT / "data" / "entities_vec.npz"
    if not p.is_file():
        return None
    try:
        import numpy as np
        z = np.load(p, allow_pickle=False)
        terms = list(z["terms"])
        games = list(z["games"])
        vecs = z["vecs"].astype(np.float32)
        norms = np.linalg.norm(vecs, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return terms, games, vecs / norms
    except Exception as e:
        logger.warning("entities_vec.npz 读取失败: %s", e)
        return None


@lru_cache(maxsize=1)
def _get_emb():
    from rag_agent.vectorstore import get_embeddings
    return get_embeddings()


def match_semantic_entities(query: str, top_n: int = 50,
                            min_cos: float = 0.75, max_per_game: int = 3) -> dict:
    """语义实体通道：向量召回 top-N + 字符校验 + 黑名单 + 独占过滤。

    解决词面匹配漏掉的译名变体（石匠工会→石匠公会 cos 0.828、
    最后之光旅店→终焉光芒旅店 cos 0.933，2026-12-08 实测 top1 命中）。
    三道防线（同为实测踩出）：
      1. 公共子串 ≥2 字——「怎么加点→黏手东多(cos 0.937)」这类零重叠误伤过滤；
      2. 通用词根黑名单——「boss怎么打→bosses(0.911)」「武器推荐→灵体武器(0.905)」
         这类公共部分只是通用概念词根的跳过；
      3. 独占过滤——与词面通道同一口径，跨游戏词不定向。
      4. 共享长度剪枝——多游戏命中时按「最长公共子串」裁证据弱的游戏：
         「暗夜之歌在哪接」实测命中 BG3 3 词（共享 4 字「暗夜之歌」）+
         terraria 2 词（只共享 2 字「暗夜」），证据强弱分明，若按
         detect 的「多游戏+纯通用词→None」一刀切就误杀了真命中。
         只裁严格弱于胜者的游戏，并列保留（交给 detect 的打架规则判 None）。
    只应作弱信号使用（detect 侧给 W_GENERIC、exclusive=False）：向量相似
    是模糊证据，能救冷启动定向，但不构成跨游戏切换证据。
    索引/模型不可用时静默返回空。
    """
    loaded = _load_vectors()
    if loaded is None:
        return {}
    terms, games, mat = loaded
    try:
        import numpy as np
        vq = np.array(_get_emb().embed_query(query), dtype=np.float32)
        norm = float(np.linalg.norm(vq))
        if norm == 0:
            return {}
        sims = mat @ (vq / norm)
    except Exception as e:
        logger.warning("语义实体匹配失败: %s", e)
        return {}

    top = np.argsort(-sims)[:top_n]
    hits: dict = {}
    best_cs: dict = {}   # 防线 4：每个游戏的最长公共子串长度
    q = query.lower()
    for i in top:
        if float(sims[i]) < min_cos:
            break
        term = str(terms[i]).lower()
        game = str(games[i])
        # 独占过滤（向量索引未做撞词标记，用文本索引的共享信息复核）
        gs = _load_index().get(term)
        if gs is not None and len(gs) > 1:
            continue
        # 字符校验：公共子串 ≥2 字，且公共部分不是通用词根
        cs = _common_substr_len(q, term)
        if cs < 2:
            continue
        root = _longest_common_substr(q, term)
        if root in _SEMANTIC_STOP_ROOTS:
            continue
        lst = hits.setdefault(game, [])
        if len(lst) >= max_per_game:
            continue
        lst.append(str(terms[i]))
        best_cs[game] = max(best_cs.get(game, 0), cs)
    if len(hits) > 1:
        winner = max(best_cs.values())
        hits = {g: t for g, t in hits.items() if best_cs[g] == winner}
    return hits


def _longest_common_substr(a: str, b: str) -> str:
    """最长公共子串本身（供黑名单精确比对）。"""
    best = ""
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        ai = a[i - 1]
        for j in range(1, len(b) + 1):
            if ai == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                if cur[j] > len(best):
                    best = a[i - cur[j]:i]
        prev = cur
    return best

