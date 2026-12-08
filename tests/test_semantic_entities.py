"""语义实体通道（entities_vec.npz）的测试。

fake 向量矩阵（单位向量构造 cos），不依赖真实模型与 npz；
真实索引端到端见 test_semantic_real_*（npz 缺失时自动 skip）。
"""
import numpy as np
import pytest

from rag_agent import entities
from rag_agent.game_router import detect_game_detail


def _fake_semantic(monkeypatch, term_vecs, query_vec, shared_index=None):
    """构造 fake 向量索引：term_vecs = {term: vec}，query 返回 query_vec。"""
    terms = list(term_vecs)
    games = ["baldurs_gate3"] * len(terms)
    mat = np.array([term_vecs[t] for t in terms], dtype=np.float32)
    monkeypatch.setattr(entities, "_load_vectors",
                        lambda: (terms, games, mat))

    class _FakeEmb:
        def embed_query(self, q):
            return np.array(query_vec, dtype=np.float32)

    monkeypatch.setattr(entities, "_get_emb", lambda: _FakeEmb())
    monkeypatch.setattr(entities, "_load_index",
                        lambda: shared_index or {})


def _unit(n, i):
    v = np.zeros(n, dtype=np.float32)
    v[i] = 1.0
    return v


def test_semantic_变体命中(monkeypatch):
    """石匠工会→石匠公会：cos 高 + 公共子串 2 字（石匠），应命中。"""
    _fake_semantic(monkeypatch, {"石匠公会": _unit(4, 0)}, _unit(4, 0))
    hits = entities.match_semantic_entities("石匠工会")
    assert hits == {"baldurs_gate3": ["石匠公会"]}


def test_semantic_字符校验过滤零重叠(monkeypatch):
    """cos 再高，公共子串 <2 字也过滤（怎么加点→黏手东多 类误伤）。"""
    _fake_semantic(monkeypatch, {"黏手东多": _unit(4, 0)}, _unit(4, 0))
    assert entities.match_semantic_entities("怎么加点") == {}


def test_semantic_黑名单过滤通用词根(monkeypatch):
    """公共子串只是通用词根（boss）的命中跳过（boss怎么打→bosses）。"""
    _fake_semantic(monkeypatch, {"bosses": _unit(4, 0)}, _unit(4, 0))
    assert entities.match_semantic_entities("boss怎么打") == {}


def test_semantic_共享词不定向(monkeypatch):
    """跨游戏撞词在文本索引里有共享标记，语义通道同样剔除。"""
    _fake_semantic(monkeypatch, {"mushroom": _unit(4, 0)}, _unit(4, 0),
                   shared_index={"mushroom": {"hollow_knight", "terraria"}})
    assert entities.match_semantic_entities("mushroom 蘑菇") == {}


def test_semantic_索引缺失静默(monkeypatch):
    monkeypatch.setattr(entities, "_load_vectors", lambda: None)
    assert entities.match_semantic_entities("石匠工会") == {}


def test_detect_语义弱信号不给exclusive(monkeypatch):
    """detect 集成：语义命中给 W_GENERIC 且 exclusive=False——
    能救冷启动定向（conf cap 0.35 ≥ DETECT_TH），但不构成切换证据。"""
    monkeypatch.setattr(entities, "match_exclusive_entities", lambda q: {})
    monkeypatch.setattr(entities, "match_semantic_entities",
                        lambda q, **kw: {"baldurs_gate3": ["石匠公会"]})
    game, conf, exclusive = detect_game_detail("石匠工会")
    assert game == "baldurs_gate3"
    assert exclusive is False          # 弱信号：拉不走已确认会话
    assert conf <= 0.35                # GEN_ONLY_CAP 封顶


def test_detect_语义通道异常静默(monkeypatch):
    """语义通道抛错不能拖垮 detect。"""
    monkeypatch.setattr(entities, "match_exclusive_entities", lambda q: {})

    def _boom(q, **kw):
        raise RuntimeError("npz 损坏")

    monkeypatch.setattr(entities, "match_semantic_entities", _boom)
    game, conf, exclusive = detect_game_detail("这游戏怎么玩")
    assert game is None and conf == 0


# ══════════════════════════════════════════════
#  真实向量索引端到端（npz + fastembed 缓存齐备才跑）
# ══════════════════════════════════════════════

def _real_ready():
    from pathlib import Path
    return (Path("data/entities_vec.npz").is_file()
            and Path(".cache/fastembed").is_dir())


@pytest.mark.skipif(not _real_ready(), reason="entities_vec.npz 或模型缓存未生成")
def test_semantic_real_变体定向BG3():
    """真实索引：词面匹配漏掉的译名变体靠语义通道救回（弱信号定向）。"""
    game, conf, exclusive = detect_game_detail("石匠工会")
    assert game == "baldurs_gate3"
    assert exclusive is False


@pytest.mark.skipif(not _real_ready(), reason="entities_vec.npz 或模型缓存未生成")
def test_semantic_real_最后之光旅店定向BG3():
    game, conf, exclusive = detect_game_detail("最后之光旅店")
    assert game == "baldurs_gate3"


@pytest.mark.skipif(not _real_ready(), reason="entities_vec.npz 或模型缓存未生成")
def test_semantic_real_通用query不误伤():
    game, conf, exclusive = detect_game_detail("怎么加点")
    assert game is None
