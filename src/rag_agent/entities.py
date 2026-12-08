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
