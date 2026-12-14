"""实体索引（entities.txt）与 detect 实体通道的测试。

fake 索引走 monkeypatch（不依赖真实数据文件）；另有一组用真实导出的
entities.txt 做端到端验证（索引已提交进 git，服务器 pull 即用）。
"""
import pytest

from rag_agent import entities
from rag_agent.entities import match_exclusive_entities
from rag_agent.game_router import detect_game_detail


def _fake_index(monkeypatch, index):
    """替换实体索引（lru_cache 整个换掉，避免缓存干扰）。"""
    monkeypatch.setattr(
        entities, "_load_index",
        lambda: {t: frozenset(g) for t, g in index.items()})


def test_match_独占实体命中(monkeypatch):
    _fake_index(monkeypatch, {"终焉光芒旅店": {"baldurs_gate3"}})
    assert match_exclusive_entities("我卡在终焉光芒旅店怎么办") == \
        {"baldurs_gate3": ["终焉光芒旅店"]}


def test_match_共享词不定向(monkeypatch):
    """跨游戏撞词（water/mushroom 这类）不参与路由——宁可漏不可错。"""
    _fake_index(monkeypatch, {"mushroom": {"hollow_knight", "terraria"}})
    assert match_exclusive_entities("mushroom 怎么获得") == {}


def test_match_英文词边界_不吞部分词(monkeypatch):
    """纯字母词按词边界：shadow 不能命中 shadowheart。"""
    _fake_index(monkeypatch, {"shadow": {"baldurs_gate3"}})
    assert match_exclusive_entities("shadowheart 是谁") == {}
    assert match_exclusive_entities("shadow 是谁") == \
        {"baldurs_gate3": ["shadow"]}


def test_match_索引为空静默(monkeypatch):
    _fake_index(monkeypatch, {})
    assert match_exclusive_entities("随便问点什么") == {}


def test_match_长词不被短query跳过(monkeypatch):
    """len(term) > len(query) 的词直接跳过（小优化，也防误配）。"""
    _fake_index(monkeypatch, {"终焉光芒旅店": {"baldurs_gate3"}})
    assert match_exclusive_entities("旅店") == {}


def test_detect_实体通道冷启动命中(monkeypatch):
    """人工 signals 没覆盖的实体也能定向游戏——这正是索引要消灭的
    「手动补词」场景（塞伦捏事件重演防御）。"""
    _fake_index(monkeypatch, {"石匠公会": {"baldurs_gate3"}})
    game, conf, exclusive = detect_game_detail("石匠公会在哪")
    assert game == "baldurs_gate3"
    assert exclusive is True        # 实体命中算专有词，允许跨游戏切换
    assert conf == 1.0


def test_detect_索引缺失时行为不变(monkeypatch):
    """索引空转时 detect 与旧逻辑一致：无信号词则返回 None。"""
    _fake_index(monkeypatch, {})
    game, conf, exclusive = detect_game_detail("这游戏怎么玩")
    assert game is None and conf == 0 and exclusive is False


# ══════════════════════════════════════════════
#  真实索引端到端（entities.txt 是构建产物，2026-12-11 历史清理后不进 git，
#  靠构建/部署落地——全新 clone 没有它，skipif 降级而非报红）
# ══════════════════════════════════════════════

def _real_entities_ready() -> bool:
    from pathlib import Path
    return any(Path("games").glob("*/data/entities.txt"))


@pytest.mark.skipif(not _real_entities_ready(), reason="entities.txt 未构建/未部署")
def test_real_终焉光芒旅店冷启动定向BG3():
    """真实索引：塞伦捏事件里的同地名（译名变体之一）应命中 BG3。"""
    game, conf, exclusive = detect_game_detail("我卡在终焉光芒旅店")
    assert game == "baldurs_gate3"
    assert exclusive is True


@pytest.mark.skipif(not _real_entities_ready(), reason="entities.txt 未构建/未部署")
def test_real_螳螂爪定向HK():
    game, conf, exclusive = detect_game_detail("螳螂爪怎么获得")
    assert game == "hollow_knight"
    assert exclusive is True
