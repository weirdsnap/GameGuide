"""语义实体通道（entities_vec.npz）的测试。

fake 向量矩阵（单位向量构造 cos），不依赖真实模型与 npz；
真实索引端到端见 test_semantic_real_*（npz 缺失时自动 skip）。
"""
import numpy as np
import pytest

from rag_agent import entities
from rag_agent.game_router import detect_game_detail


def _fake_semantic(monkeypatch, term_vecs, query_vec, shared_index=None):
    """构造 fake 向量索引：term_vecs = {term: vec} 或 {(term, game): vec}。"""
    pairs = [(k if isinstance(k, str) else k[0],
              "baldurs_gate3" if isinstance(k, str) else k[1],
              v) for k, v in term_vecs.items()]
    terms = [t for t, _, _ in pairs]
    games = [g for _, g, _ in pairs]
    mat = np.array([v for _, _, v in pairs], dtype=np.float32)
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


def test_semantic_共享长度剪枝(monkeypatch):
    """多游戏命中时按最长公共子串裁弱者（真实扫出：暗夜之歌事件）。

    BG3 候选共享 4 字「暗夜之歌」，terraria 候选只共享 2 字「暗夜」——
    证据强弱分明，弱者剪掉，否则 detect 的「多游戏+纯通用词→None」
    会误杀真命中。并列不剪（交给 detect 打架规则）。
    """
    _fake_semantic(monkeypatch, {
        ("暗夜之歌长靴", "baldurs_gate3"): _unit(4, 0),
        ("暗夜护符", "terraria"): _unit(4, 0),
    }, _unit(4, 0))
    hits = entities.match_semantic_entities("暗夜之歌在哪接")
    assert hits == {"baldurs_gate3": ["暗夜之歌长靴"]}


def test_semantic_共享长度并列保留(monkeypatch):
    """并列（共享长度相同）不剪，两个游戏都保留。"""
    _fake_semantic(monkeypatch, {
        ("旅店老板", "baldurs_gate3"): _unit(4, 0),
        ("旅店客人", "hollow_knight"): _unit(4, 0),
    }, _unit(4, 0))
    hits = entities.match_semantic_entities("旅店在哪")
    assert set(hits) == {"baldurs_gate3", "hollow_knight"}


def test_semantic_黑名单过滤动词前缀(monkeypatch):
    """「击败和弦团长→击败地精(公共子串=击败)」类动词前缀误伤（真实扫出）。"""
    _fake_semantic(monkeypatch, {"击败地精": _unit(4, 0)}, _unit(4, 0))
    assert entities.match_semantic_entities("击败和弦团长") == {}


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


# ══════════════════════════════════════════════
#  2026-12-08 真实查询扫描发现的四类问题（回归固化）
#  来源：25 条真实感查询实测，12 偏差里剔除 5 条期望写错的，
#  剩余真问题修复后固化如下。扫描记录见 docs/ROUTING_ENTITY_INDEX_PLAN.md。
# ══════════════════════════════════════════════

@pytest.mark.skipif(not _real_ready(), reason="entities_vec.npz 或模型缓存未生成")
def test_semantic_real_暗夜之歌剪枝后定向BG3():
    """BG3 3 候选（共享「暗夜之歌」4字）vs terraria 2 候选（共享「暗夜」2字），
    剪枝后应定向 BG3，而不是按「多游戏打架」判 None。"""
    game, conf, exclusive = detect_game_detail("暗夜之歌在哪接")
    assert game == "baldurs_gate3"


@pytest.mark.skipif(not _real_ready(), reason="entities_vec.npz 或模型缓存未生成")
def test_semantic_real_击败动词前缀不误伤BG3():
    """「击败和弦团长」公共子串只是动词前缀「击败」，不该拽去 BG3。"""
    game, conf, exclusive = detect_game_detail("击败和弦团长")
    assert game != "baldurs_gate3"


def test_real_通用词索引清洗_boss():
    """「boss」「武器」这类通用词不该存在于任何游戏的实体索引里
    （导出时清洗）。词面独占给 W_EXCLUSIVE=1.0，会把泛游戏 query
    硬拽走——「这个boss打不过」曾定向 terraria。
    用真实 entities.txt（已进 git），不依赖 npz。"""
    idx = entities._load_index()
    for bad in ("boss", "bosses", "武器", "武器列表"):
        assert bad not in idx, f"通用词 {bad} 混进了实体索引"


@pytest.mark.skipif(not _real_ready(), reason="entities_vec.npz 或模型缓存未生成")
def test_semantic_real_新手武器推荐不定向():
    """清洗「武器」后，泛游戏 query 不再被 terraria 拽走。"""
    game, conf, exclusive = detect_game_detail("新手武器推荐")
    assert game is None
