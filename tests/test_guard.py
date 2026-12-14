"""问句护栏（guard.py）的契约测试。

契约来源：docs/PROGRESS_AXIS_DESIGN.md §11.3——
  - 历史无 Citadel，候选问句「你进过 Citadel 了吗」→ 允许（L1 换精度）；
  - 候选问句「XXX 死了没有」→ 一律拒绝（槽位限制）；
  - 候选问句里出现用户未提过的 L2 名词 → 拒绝。

fake vocab 直接构造 GuardVocab（不依赖真实配置/DB）；
真实数据冒烟（build_vocab 各游戏形态）放在文件末尾——DB 是构建产物
（不进 git），依赖它的用例带 skipif 降级。
"""
from pathlib import Path

import pytest

from rag_agent.guard import (GuardVocab, build_vocab, check_question)
from rag_agent.game_router import build_common_rules

# L1 地名 + L2 专名的最小词表
VOCAB = GuardVocab(
    areas=frozenset({"citadel", "终焉光芒旅店"}),
    restricted=frozenset({"龙牙姐", "lace", "戈塔什"}),
)


def _hist(*texts):
    return [{"role": "user", "content": t} for t in texts]


# ══════════════════════════════════════════════
#  §11.3 契约三条
# ══════════════════════════════════════════════

def test_契约_未提过的地名允许问():
    """L1 换精度：「你进过 Citadel 了吗」只承认此地存在，允许。"""
    r = check_question("你进过 Citadel 了吗", _hist("我刚到圣堡"), vocab=VOCAB)
    assert r.allowed
    assert r.checked == ("citadel",)


def test_契约_角色命运问句一律拒绝():
    """「XXX 死了没有」：龙牙姐未在用户话里出现过，结构性拒绝。"""
    r = check_question("龙牙姐最后死了吗", _hist("我在钟心镇卡住"), vocab=VOCAB)
    assert not r.allowed
    assert r.violations == ("龙牙姐",)


def test_契约_未提过的L2名词拒绝():
    r = check_question("你见过戈塔什了吗", _hist("我刚进第二章"), vocab=VOCAB)
    assert not r.allowed
    assert "戈塔什" in r.violations


# ══════════════════════════════════════════════
#  机械规则边界
# ══════════════════════════════════════════════

def test_用户提过的L2词允许追问():
    """专名已在用户自己的话里出现 → 追问不构成新泄露（§8.1 通过）。"""
    r = check_question("你说的龙牙姐，那场打过了吗",
                       _hist("龙牙姐怎么打"), vocab=VOCAB)
    assert r.allowed


def test_只认user消息_assistant提过不算():
    """assistant 答案里出现的专名不能充数（防止模型自己把词塞进白名单）。"""
    hist = [{"role": "assistant", "content": "戈塔什是第二章的关键人物"}]
    r = check_question("你见过戈塔什了吗", hist, vocab=VOCAB)
    assert not r.allowed


def test_同名地名豁免优先():
    """同名既在 areas 又在别处时按 L1 处理（build_vocab 的 restricted -= areas）。"""
    v = GuardVocab(areas=frozenset({"圣堡"}), restricted=frozenset())
    r = check_question("你进过圣堡了吗", _hist("开局迷路"), vocab=v)
    assert r.allowed


def test_空历史空问句不炸():
    r = check_question("你现在打到哪了", [], vocab=VOCAB)
    assert r.allowed and r.checked == ()


def test_check_question_需要vocab或game():
    with pytest.raises(ValueError):
        check_question("随便问句")


# ══════════════════════════════════════════════
#  真实数据冒烟（config/progress + DB，已进 git）
# ══════════════════════════════════════════════

def test_real_silksong_vocab_dag来源():
    """丝之歌：dag areas 进 L1，abilities 进 L2。"""
    v = build_vocab("silksong")
    assert len(v.areas) > 0
    assert "lace" in v.restricted or len(v.restricted) > 0


def test_real_bg3_vocab_anchor_areas子集进L1():
    """BG3：anchor_areas 标注的地名进 L1，未标注的角色锚点仍归 L2。"""
    v = build_vocab("baldurs_gate3")
    assert "最后之光旅店" in v.areas          # anchor_areas 标的地名
    assert "月出之塔" in v.areas
    assert "戈塔什" in v.restricted           # 角色锚点保持 L2
    assert "凯瑟里克" in v.restricted
    # L1 的实战含义：未提过旅店也允许问「你到旅店了吗」（只承认此地存在）
    r = check_question("你到最后之光旅店了吗", _hist("刚开始玩"), vocab=v)
    assert r.allowed
    # L2 角色依旧挡
    r2 = check_question("戈塔什最后死了吗", _hist("刚开始玩"), vocab=v)
    assert not r2.allowed


@pytest.mark.skipif(not Path("games/hollow_knight/hk_data.db").is_file(),
                    reason="hk_data.db 是构建产物（不进 git），未构建/未部署")
def test_real_hk_vocab_db来源():
    """HK：DB 的 areas 表进 L1，bosses 表进 L2。"""
    v = build_vocab("hollow_knight")
    assert len(v.areas) > 0          # areas 表
    assert len(v.restricted) > 0     # bosses/characters 等
    assert not (v.areas & v.restricted)  # 同名按 L1，两集不交


# ══════════════════════════════════════════════
#  prompt 接线
# ══════════════════════════════════════════════

def test_prompt_进度敏感游戏带护栏文案():
    rules = build_common_rules("baldurs_gate3")
    assert "禁止用用户没提过的角色命运" in rules


def test_prompt_none轴游戏不带护栏文案():
    rules = build_common_rules("oni")
    assert "禁止用用户没提过的角色命运" not in rules
