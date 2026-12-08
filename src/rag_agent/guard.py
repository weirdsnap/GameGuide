"""问句护栏（进度轴 S3）：系统主动追问的专名约束。

设计：docs/PROGRESS_AXIS_DESIGN.md §8。一条机械规则 + 槽位限制：

- **机械规则（§8.1）**：候选问句里出现的已知专名，必须已经在用户自己
  的话里出现过；检查词表来自我们自己维护的数据（进度配置 + DB name 列），
  精确、无歧义、可写契约测试。
- **例外（§8.4 L1 有条件级）**：地名未提过也允许（「你进过 X 了吗」只承认
  这个地方存在）。L1 地名认 dag areas、DB 的 areas/locations/maps 表、
  chain 配置的 `anchor_areas` 子集（锚点表混有角色名，必须靠这个显式
  子集标出地名，缺省整表归 L2，宁严勿漏）。
- **槽位限制（§8.2）**：L2+ 专名（角色/Boss/任务/能力）未提过一律拒绝。
  「XXX 死了吗」「你打过 XX 第二场了吗」这类问句泄露的是剧情结构
  （X 有死亡线、她有多场战斗），结构性禁止，不靠词表漏不漏。

运行时形态：方案 C（不主动追问，§8.5）不变，护栏通过 `GUARD_PROMPT_NOTE`
注入提示词约束「真要问」的那一侧；`check_question` 供契约测试与离线审计
（服务器侧可拿它扫线上答案里的问句）。模块共用，不含任何游戏名。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable, Optional, Tuple

from rag_agent.game_registry import AVAILABLE_GAMES
from rag_agent.progress_model import load_chain_model, load_dag_model

# DB 里算 L1 地名（未提过也允许追问）的表名，按各游戏建库命名约定。
_AREA_TABLES = {"areas", "locations", "maps"}


@dataclass(frozen=True)
class GuardVocab:
    """护栏词表：areas=L1 地名（未提可问），restricted=L2+ 专名（未提拒问）。"""

    areas: frozenset
    restricted: frozenset

    @property
    def all_terms(self) -> frozenset:
        return self.areas | self.restricted


@dataclass(frozen=True)
class GuardResult:
    """check_question 的判定结果。"""

    allowed: bool
    violations: Tuple[str, ...]   # 未提过且非 L1 地名的专名
    checked: Tuple[str, ...]      # 问句里命中的全部已知专名（审计用）


@lru_cache(maxsize=8)
def build_vocab(game: str) -> GuardVocab:
    """构建护栏词表。lru_cache：配置/DB 更新后必须重启进程才生效。

    数据源（缺哪个跳哪个，不全就退化，不报错）：
      L1 地名   ← dag areas（name+aliases）+ DB areas/locations/maps 的 name 列
                  + chain 的 anchor_areas 子集
      L2+ 专名  ← chain 其余锚点 + dag abilities + DB 其余表的 name 列
    """
    areas: set = set()
    restricted: set = set()

    chain = load_chain_model(game)
    if chain is not None:
        # anchor_areas 子集是地名（L1，未提可问）；其余锚点（角色/任务/实体）
        # 归 L2（§8.2 槽位限制）。
        l1 = {w.lower() for words in chain.anchor_areas.values()
              for w in words if len(w) >= 2}
        areas |= l1
        restricted.update(
            w.lower() for words in chain.anchors.values()
            for w in words if len(w) >= 2 and w.lower() not in l1)

    dag = load_dag_model(game)
    if dag is not None:
        for area in dag.areas.values():
            for term in (area["name"],) + tuple(area["aliases"]):
                if len(term) >= 2:
                    areas.add(term.lower())
        for ab in dag.abilities.values():
            if len(ab["name"]) >= 2:
                restricted.add(ab["name"].lower())

    cfg = AVAILABLE_GAMES.get(game) or {}
    db_path = cfg.get("db_path", "")
    if db_path:
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")]
            for t in tables:
                try:
                    names = [r[0] for r in conn.execute(f'SELECT name FROM "{t}"')]
                except Exception:
                    continue  # 无 name 列的表跳过
                target = areas if t.lower() in _AREA_TABLES else restricted
                target.update(str(n).strip().lower() for n in names
                              if n and len(str(n).strip()) >= 2)
            conn.close()
        except Exception:
            pass  # DB 缺失/损坏时退化为配置词表，不报错

    # 同名既在 L1 又在 L2 时按 L1 处理（地名豁免优先，宁可放过不可误杀
    # 地名问法——L1 泄露的只是「此地存在」，§8.4 已定口径）。
    restricted -= areas
    return GuardVocab(areas=frozenset(areas), restricted=frozenset(restricted))


def _user_texts(history: Optional[Iterable[dict]]) -> Tuple[str, ...]:
    """只取 user 消息（护栏词表只认用户自己说过的话，不拿 assistant 答案充数）。"""
    out = []
    for m in history or []:
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content", "")
            if isinstance(c, str) and c.strip():
                out.append(c.lower())
    return tuple(out)


def check_question(question: str,
                   history: Optional[Iterable[dict]] = None,
                   vocab: Optional[GuardVocab] = None,
                   game: Optional[str] = None) -> GuardResult:
    """检查一个候选追问是否越界（§8.1 机械规则 + §8.4 L1 豁免）。

    参数二选一：直接给 vocab，或给 game（内部 build_vocab）。
    history 是 user 说过的话的来源；调用方应把用户本轮的提问也放进去
    （用户本轮自己提到的专名，追问当然可以用）。
    """
    if vocab is None:
        if not game:
            raise ValueError("check_question 需要 vocab 或 game 之一")
        vocab = build_vocab(game)
    q = question.lower()
    checked = tuple(sorted(t for t in vocab.all_terms if t in q))
    user_said = set()
    for text in _user_texts(history):
        for t in vocab.all_terms:
            if t in text:
                user_said.add(t)
    violations = tuple(sorted(
        t for t in checked
        if t not in user_said and t not in vocab.areas))
    return GuardResult(allowed=not violations, violations=violations,
                       checked=checked)


# 注入提示词的护栏文案（共用，无游戏名）。方案 C「不主动追问」不动，
# 这段只约束「真要问」时的问法（§8.5）。
GUARD_PROMPT_NOTE = (
    "- 默认不追问进度。如确需了解，只能问进度刻度（第几章/幕/天、完成度），"
    "或就用户自己提过的地点、能力追问；一个会话最多问一次。\n"
    "- 禁止用用户没提过的角色命运、任务名、Boss 名构造问句"
    "（如「XX 死了吗」「你打过 XX 第二场了吗」）：这类问句本身就是剧透，"
    "不管答案说没说。"
)
