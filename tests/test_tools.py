"""游戏工具契约测试（离线：mock 向量库 + 临时 SQLite，不依赖 LLM / FAISS）。

覆盖：
  - _resolve_game_key 游戏名解析
  - 三个 @tool 的参数校验与核心分支
  - game_registry 注册表数据卫生（signals 重复 / 撞词 lint）
"""

import re
import sqlite3

import pytest
from langchain_core.documents import Document

from rag_agent.game_registry import GAME_REGISTRY
from rag_agent.game_router import AVAILABLE_GAMES
from rag_agent.tools import (
    _resolve_game_key,
    query_structured_data,
    search_knowledge_base,
    show_database_schema,
)


# ══════════════════════════════════════════════
#  _resolve_game_key
# ══════════════════════════════════════════════

def test_resolve_内部键原样命中():
    assert _resolve_game_key("hollow_knight") == "hollow_knight"


def test_resolve_显示名命中且容错大小写空格():
    assert _resolve_game_key("  Hollow Knight ") == "hollow_knight"
    assert _resolve_game_key("oxygen not included") == "oni"
    assert _resolve_game_key("泰拉瑞亚") == "terraria"


def test_resolve_未知游戏返回None():
    assert _resolve_game_key("塞尔达传说") is None
    assert _resolve_game_key("") is None


# ══════════════════════════════════════════════
#  公共 fixture：假游戏 + 临时 SQLite
# ══════════════════════════════════════════════

@pytest.fixture
def fake_game(tmp_path, monkeypatch):
    """注册一个指向临时 SQLite 的假游戏 test_game，返回 db 路径。"""
    db_path = tmp_path / "test_game.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE bosses (name TEXT, hp INTEGER, description TEXT)")
    conn.execute(
        "INSERT INTO bosses VALUES ('螳螂领主', 500, '镇守真菌荒地的领袖')")
    conn.execute(
        "INSERT INTO bosses VALUES ('辐光', 1000, '被遗忘的光')")
    conn.commit()
    conn.close()

    monkeypatch.setitem(AVAILABLE_GAMES, "test_game", {
        "name": "Test Game (测试游戏)",
        "db_path": str(db_path),
        "vectorstore_dir": str(tmp_path / "vs_不存在"),
    })
    return str(db_path)


# ══════════════════════════════════════════════
#  search_knowledge_base
# ══════════════════════════════════════════════

class _FakeVS:
    """模拟向量库：按 language filter 返回预置文档（严格模式——缺 language 的文档必然不中）。"""

    def __init__(self, docs):
        self._docs = docs
        self.queries = []          # 记录实际收到的 query，供断言术语扩展生效

    def similarity_search(self, query, k=8, filter=None, fetch_k=None):
        return [d for d, _s in self.similarity_search_with_score(
            query, k=k, filter=filter, fetch_k=fetch_k)]

    def similarity_search_with_score(self, query, k=8, filter=None, fetch_k=None):
        """分数口径与 FAISS 一致（L2 距离，越小越近）。

        默认用文档在 _docs 里的序号当分数（保序）；测试要表达「某条更相关」时，
        在该文档 metadata 里放 `_score` 显式指定。
        """
        self.queries.append(query)

        def _score(d):
            return float(d.metadata.get("_score", self._docs.index(d)))

        if callable(filter):
            hits = [d for d in self._docs if filter(d.metadata)][:k]
        else:
            lang = (filter or {}).get("language")
            hits = [d for d in self._docs
                    if d.metadata.get("language") == lang][:k]
        return [(d, _score(d)) for d in hits]


def _patch_vs(monkeypatch, docs, cfg_extra=None):
    cfg = {
        "name": "Test Game (测试游戏)",
        "db_path": ":memory:",
        "vectorstore_dir": "/nonexistent/vs",  # 走 load_vectorstore 分支前会被 patch
    }
    if cfg_extra:
        cfg.update(cfg_extra)
    monkeypatch.setitem(AVAILABLE_GAMES, "test_game", cfg)
    # 让 vs_ok 检查通过 + load_vectorstore 返回假库
    monkeypatch.setattr("rag_agent.tools.os.path.isdir", lambda p: True)
    monkeypatch.setattr("rag_agent.tools.os.path.isfile", lambda p: True)
    vs = _FakeVS(docs)
    monkeypatch.setattr(
        "rag_agent.tools.load_vectorstore", lambda save_dir: vs)
    return vs


def test_search_无效游戏返回参数错误():
    out = search_knowledge_base.invoke({"query": "螳螂", "game": "塞尔达"})
    assert out.startswith("[参数错误]")


def test_search_向量库缺失返回不可用(fake_game):
    out = search_knowledge_base.invoke({"query": "螳螂", "game": "test_game"})
    assert "[知识库暂时不可用]" in out


def test_search_合并双语结果并按内容去重(monkeypatch):
    dup = "Mantis Lords guard the Fungal Wastes."
    docs = [
        Document(page_content=dup, metadata={"language": "en", "source": "wiki/bosses"}),
        Document(page_content=dup, metadata={"language": "zh", "source": "wiki/首领"}),
        Document(page_content="螳螂领主镇守真菌荒地。", metadata={"language": "zh"}),
    ]
    _patch_vs(monkeypatch, docs)

    out = search_knowledge_base.invoke({"query": "mantis", "game": "test_game"})

    assert "【参考 1】" in out and "【参考 2】" in out
    assert "【参考 3】" not in out          # 同内容 en/zh 已去重
    assert "[EN] wiki/bosses" in out        # 语言标签 + source 格式


def test_search_空结果给出明确提示(monkeypatch):
    _patch_vs(monkeypatch, [])
    out = search_knowledge_base.invoke({"query": "不存在的东西", "game": "test_game"})
    assert "知识库未找到" in out


def test_search_双语按分数合并_zh更相关时排前(monkeypatch):
    """I-28：不再「en 全量在前、zh 在后」顺序拼接——分数更近的 zh 块应排在 en 前面。"""
    docs = [
        Document(page_content="Mantis Claw: en page.",
                 metadata={"language": "en", "title": "Mantis Claw", "_score": 0.9}),
        Document(page_content="螳螂爪：中文页面。",
                 metadata={"language": "zh", "title": "螳螂爪", "_score": 0.1}),
    ]
    _patch_vs(monkeypatch, docs)

    out = search_knowledge_base.invoke({"query": "怎么拿那个爬墙的爪子", "game": "test_game"})

    zh_pos = out.find("螳螂爪：中文页面。")
    en_pos = out.find("Mantis Claw: en page.")
    assert zh_pos != -1 and en_pos != -1
    assert zh_pos < en_pos          # 分数更近的 zh 块排在前面
    # 注：query 故意不含任何 title 词，避免触发「标题词面命中置顶」把分数顺序盖住


def test_search_严格模式_缺language文档必然不中(monkeypatch):
    """锁住契约：读端无兜底，缺 language 的文档等于不存在（2026-11-12 定）。"""
    docs = [
        Document(page_content="No language tag at all.", metadata={"source": "old_lib"}),
    ]
    _patch_vs(monkeypatch, docs)
    out = search_knowledge_base.invoke({"query": "language", "game": "test_game"})
    assert "知识库未找到" in out


def test_search_术语扩展后query进检索(monkeypatch):
    """命中术语表时，扩展后的 query（追加英文原名）才是真正发给向量库的。"""
    docs = [Document(page_content="Shadowheart is a half-elf cleric.",
                     metadata={"language": "en", "source": "wiki/Shadowheart"})]
    vs = _patch_vs(monkeypatch, docs)
    monkeypatch.setattr("rag_agent.tools.expand_query",
                        lambda q, g: (f"{q} (Shadowheart)", [("影心", "Shadowheart", 0.95, 800)]))

    out = search_knowledge_base.invoke({"query": "影心是谁", "game": "test_game"})

    assert vs.queries and all("Shadowheart" in q for q in vs.queries)
    assert "Shadowheart" in out


def test_search_术语表异常静默回退原query(monkeypatch):
    """术语表坏了（KeyError/JSON 错误等）不能拖垮检索，静默用原 query。"""
    docs = [Document(page_content="mantis", metadata={"language": "en"})]
    vs = _patch_vs(monkeypatch, docs)

    def _boom(q, g):
        raise KeyError("dir")

    monkeypatch.setattr("rag_agent.tools.expand_query", _boom)
    out = search_knowledge_base.invoke({"query": "mantis", "game": "test_game"})
    assert vs.queries == ["mantis", "mantis"]   # en/zh 两路都用原 query
    assert "【参考 1】" in out


def test_search_max_act过滤越界内容(monkeypatch):
    """防剧透：max_act=1 时 act=2/3 的文档被过滤，缺 act 的文档保留。"""
    docs = [
        Document(page_content="Act 1 area.", metadata={"language": "en", "act": 1}),
        Document(page_content="Act 2 spoiler.", metadata={"language": "en", "act": 2}),
        Document(page_content="Act 3 spoiler.", metadata={"language": "en", "act": 3}),
        Document(page_content="设定类词条，无幕归属。", metadata={"language": "en"}),
    ]
    _patch_vs(monkeypatch, docs)
    out = search_knowledge_base.invoke(
        {"query": "area", "game": "test_game", "max_act": 1})
    assert "Act 1 area" in out
    assert "设定类词条" in out            # 缺 act 的放行
    assert "Act 2 spoiler" not in out
    assert "Act 3 spoiler" not in out


def test_search_S5_dag配置反查过滤(monkeypatch):
    """S5 端到端：chunk 无 act 元数据时按标题反查 dag 配置（丝之歌形态）。

    标题命中区域的按区域 act 过滤；标题查不到 act 的（设定/物品类）放行。
    """
    from rag_agent import act_index
    monkeypatch.setattr(act_index, "_progress_area_act",
                        lambda g: {"moss grotto": 1, "citadel": 2, "the abyss": 3})
    act_index._all_act_names.cache_clear()
    act_index._long_names.cache_clear()
    act_index.title_act.cache_clear()
    docs = [
        Document(page_content="开局苔藓区域。",
                 metadata={"language": "en", "title": "Moss Grotto"}),
        Document(page_content="圣堡内部结构，后期剧透。",
                 metadata={"language": "en", "title": "Citadel"}),
        Document(page_content="虚空深渊，结局剧透。",
                 metadata={"language": "en", "title": "The Abyss"}),
        Document(page_content="护符机制说明，无幕归属。",
                 metadata={"language": "en", "title": "Charm Mechanic"}),
    ]
    _patch_vs(monkeypatch, docs)
    out = search_knowledge_base.invoke(
        {"query": "area", "game": "test_game", "max_act": 1})
    assert "开局苔藓区域" in out
    assert "护符机制说明" in out          # 查不到 act 的放行
    assert "后期剧透" not in out
    assert "结局剧透" not in out


# ══════════════════════════════════════════════
#  query_structured_data
# ══════════════════════════════════════════════

def test_query_无效游戏返回参数错误():
    out = query_structured_data.invoke({"query": "查询 X", "game": "塞尔达"})
    assert out.startswith("[参数错误]")


def test_query_查询前缀命中实体(fake_game):
    out = query_structured_data.invoke({"query": "查询 螳螂领主", "game": "test_game"})
    assert "未找到" not in out
    assert "[bosses] 螳螂领主" in out


def test_query_所有列出整表(fake_game):
    out = query_structured_data.invoke({"query": "所有 bosses", "game": "test_game"})
    assert "螳螂领主" in out and "辐光" in out


def test_query_数值筛选分支(fake_game):
    out = query_structured_data.invoke({"query": "hp 800", "game": "test_game"})
    assert "筛选 ≥800" in out
    assert "辐光" in out            # hp=1000 ≥ 800
    assert "螳螂领主" not in out    # hp=500 < 800


@pytest.fixture
def fake_hk_like_game(tmp_path, monkeypatch):
    """仿 HK schema：血量列叫 hp_base（INTEGER），geo 有 0 值（噪声，不该展示）。"""
    db_path = tmp_path / "hk_like.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE bosses (name TEXT, hp_base INTEGER, geo INTEGER, description TEXT)")
    conn.execute(
        "INSERT INTO bosses VALUES ('Mantis Lords', 530, 0, '三姐妹')")
    conn.execute(
        "INSERT INTO bosses VALUES ('Radiance', 1700, 0, '被遗忘的光')")
    conn.commit()
    conn.close()

    monkeypatch.setitem(AVAILABLE_GAMES, "test_game", {
        "name": "Test Game (测试游戏)",
        "db_path": str(db_path),
        "vectorstore_dir": str(tmp_path / "vs_不存在"),
    })
    return str(db_path)


def test_query_实体命中必须带数值列(fake_hk_like_game):
    """§0 修复：「Mantis Lords」曾只回条目名不带 530——INFO_COLS 白名单
    没有数值列。现在命中条目必须直接展示 hp_base。"""
    out = query_structured_data.invoke(
        {"query": "查询 Mantis Lords", "game": "test_game"})
    assert "[bosses] Mantis Lords" in out
    assert "hp_base=530" in out
    # 0 值是噪声（geo=0），不进输出
    assert "geo=0" not in out


def test_query_无数字的数值问法走实体检索(fake_hk_like_game):
    """「多少血」不含数字、永远走不到数值筛选分支；剥掉问法后按实体名检索，
    数值列由 _search_all_tables 直接展示（§0：「螳螂领主多少血」曾未找到）。"""
    out = query_structured_data.invoke(
        {"query": "Mantis Lords 多少血", "game": "test_game"})
    assert "[bosses] Mantis Lords" in out
    assert "hp_base=530" in out


def test_query_数值筛选覆盖hp_base列(fake_hk_like_game):
    """HK bosses 血量在 hp_base，旧候选列只有 hp/health，筛选对 HK 恒空。"""
    out = query_structured_data.invoke({"query": "hp 800", "game": "test_game"})
    assert "筛选 ≥800" in out
    assert "Radiance" in out            # hp_base=1700 ≥ 800
    assert "Mantis Lords" not in out    # hp_base=530 < 800


def test_query_TEXT数值列也展示(tmp_path, monkeypatch):
    """terraria/oni/silksong 的 build_game_db 产物数值列是 TEXT（wikitext 串），
    展示不能只认 int/float。"""
    db_path = tmp_path / "text_game.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE bosses (name TEXT, hp TEXT, description TEXT)")
    conn.execute("INSERT INTO bosses VALUES ('Eye of Cthulhu', '2800', '第一只眼')")
    conn.commit()
    conn.close()

    monkeypatch.setitem(AVAILABLE_GAMES, "test_game", {
        "name": "Test Game (测试游戏)",
        "db_path": str(db_path),
        "vectorstore_dir": str(tmp_path / "vs_不存在"),
    })

    out = query_structured_data.invoke(
        {"query": "查询 Eye of Cthulhu", "game": "test_game"})
    assert "hp=2800" in out


def test_query_未命中返回明确提示(fake_game):
    out = query_structured_data.invoke(
        {"query": "查询 完全不存在的玩意", "game": "test_game"})
    assert "未找到" in out


def test_query_BG3中文名映射为英文(tmp_path, monkeypatch):
    """博德之门3 的「查询 阿斯代伦」应映射为 Astarion 再查库。"""
    db_path = tmp_path / "bg3.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE characters (name TEXT, description TEXT)")
    conn.execute("INSERT INTO characters VALUES ('Astarion', '吸血鬼衍体')")
    conn.commit()
    conn.close()

    monkeypatch.setitem(AVAILABLE_GAMES, "baldurs_gate3", {
        **AVAILABLE_GAMES["baldurs_gate3"], "db_path": str(db_path)})

    out = query_structured_data.invoke(
        {"query": "查询 阿斯代伦", "game": "baldurs_gate3"})
    assert "未找到" not in out
    assert "Astarion" in out


# ══════════════════════════════════════════════
#  query_structured_data — 关系/层级分支
# ══════════════════════════════════════════════

@pytest.fixture
def fake_rel_game(tmp_path, monkeypatch):
    """带关系表的假游戏：quests（KCD2 式任务链）+ levels（BFV 式章节链）。"""
    db_path = tmp_path / "rel_game.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("""CREATE TABLE quests
        (name TEXT, giver TEXT, location TEXT, type TEXT,
         prev_quest TEXT, next_quest TEXT, description TEXT)""")
    conn.execute("""INSERT INTO quests VALUES
        ('Wedding Crashers', '', 'Semine', 'main',
         'Laboratores ; Radovan route: The Hermit', 'For Whom the Bells Tolls',
         '大闹婚礼')""")
    conn.execute("""INSERT INTO quests VALUES
        ('Laboratores', 'Radzig', '', 'main', 'N/A', 'Wedding Crashers', '序章')""")
    conn.execute("""CREATE TABLE levels
        (name TEXT, prev TEXT, next TEXT, place TEXT, date TEXT,
         sub_chapters TEXT, description TEXT)""")
    conn.execute("""INSERT INTO levels VALUES
        ('Under No Flag', 'My Country Calling', 'Nordlys', 'North Africa',
         '1942', 'Crossing Lines,Butcher and Bolt,Onslaught', '北非战役')""")
    conn.commit()
    conn.close()

    monkeypatch.setitem(AVAILABLE_GAMES, "rel_game", {
        "name": "Rel Game (关系游戏)",
        "db_path": str(db_path),
        "vectorstore_dir": str(tmp_path / "vs_不存在"),
    })
    return str(db_path)


def test_rel_前置任务(fake_rel_game):
    out = query_structured_data.invoke(
        {"query": "Wedding Crashers 的前置任务", "game": "rel_game"})
    assert "前置任务" in out
    assert "Laboratores" in out
    assert "Radovan route: The Hermit" in out


def test_rel_后续任务(fake_rel_game):
    out = query_structured_data.invoke(
        {"query": "Wedding Crashers 之后是什么", "game": "rel_game"})
    assert "For Whom the Bells Tolls" in out


def test_rel_子章节(fake_rel_game):
    out = query_structured_data.invoke(
        {"query": "Under No Flag 有哪些小节", "game": "rel_game"})
    assert "Crossing Lines" in out
    assert "Onslaught" in out


def test_rel_链上首位明确告知无前置(fake_rel_game):
    out = query_structured_data.invoke(
        {"query": "Laboratores 的前置任务", "game": "rel_game"})
    assert "找到了 Laboratores" in out
    assert "没有记录" in out


def test_rel_无关系列的老库分支静默跳过(fake_game):
    """fake_game 的 bosses 表没有链式列——关系分支应跳过不报错，
    落到既有兜底分支（未找到提示）。"""
    out = query_structured_data.invoke(
        {"query": "螳螂领主的前置任务", "game": "test_game"})
    assert isinstance(out, str) and out


# ══════════════════════════════════════════════
#  show_database_schema
# ══════════════════════════════════════════════

def test_schema_无效游戏返回参数错误():
    out = show_database_schema.invoke({"game": "塞尔达"})
    assert out.startswith("[参数错误]")


def test_schema_列出表名列名行数(fake_game):
    out = show_database_schema.invoke({"game": "test_game"})
    assert "bosses" in out
    assert "2 rows" in out
    assert "Columns:" in out and "hp" in out


# ══════════════════════════════════════════════
#  注册表 lint（新增游戏时的数据卫生防线）
# ══════════════════════════════════════════════

# 有意的跨游戏共享信号词：黄蜂（Hornet）是空洞骑士与丝之歌两作共有角色。
# 新增撞词不在此列即 fail——加游戏时请检查是否有意共享。
KNOWN_SHARED_SIGNALS = {"hornet"}


def test_registry_游戏内signals无重复():
    for key, cfg in GAME_REGISTRY.items():
        seen, dups = set(), set()
        for s in cfg["signals"]:
            sl = s.lower()
            if sl in seen:
                dups.add(s)
            seen.add(sl)
        assert not dups, f"{key} 的 signals 有重复项：{sorted(dups)}"


def test_registry_跨游戏signals无意外撞词():
    owners = {}
    for key, cfg in GAME_REGISTRY.items():
        for s in cfg["signals"]:
            owners.setdefault(s.lower(), set()).add(key)
    collisions = {
        sig: keys for sig, keys in owners.items()
        if len(keys) > 1 and sig not in KNOWN_SHARED_SIGNALS
    }
    assert not collisions, (
        f"跨游戏撞词（若属有意共享请加入 KNOWN_SHARED_SIGNALS）：{collisions}")


def test_registry_exact_patterns均可编译():
    for key, cfg in GAME_REGISTRY.items():
        for pat in cfg["exact_patterns"]:
            re.compile(pat)  # 不抛异常即通过


def test_registry_必备字段齐全():
    for key in GAME_REGISTRY:
        entry = AVAILABLE_GAMES[key]
        for field in ("name", "db_path", "vectorstore_dir"):
            assert entry.get(field), f"{key} 缺少 AVAILABLE_GAMES 字段 {field}"


def test_search_标题词面命中置顶(monkeypatch):
    """向量排序对实体名不稳（带撇号的 Lae'zel 实测被压到 rank 4），
    title 出现在 query 里的块必须置顶；组内保持原语义顺序。"""
    docs = [
        Document(page_content="语义更近的别的角色", metadata={"language": "en", "title": "Lorroakan"}),
        Document(page_content="目标条目", metadata={"language": "en", "title": "Lae'zel"}),
    ]
    _patch_vs(monkeypatch, docs)
    monkeypatch.setattr("rag_agent.tools.expand_query",
                        lambda q, g: ("Lae'zel 养鸡妹好用吗", []))
    out = search_knowledge_base.invoke({"query": "养鸡妹好用吗", "game": "test_game"})
    assert out.index("Lae'zel") < out.index("Lorroakan")


def test_search_术语命中标题直通置顶(monkeypatch):
    """术语扩展命中的英文名在库里有同标题文档时，即使语义检索没捞到也直通置顶。"""
    target = Document(page_content="Lae'zel 条目正文", metadata={"language": "en", "title": "Lae'zel"})
    other = Document(page_content="无关条目", metadata={"language": "en", "title": "Lorroakan"})
    vs = _patch_vs(monkeypatch, [other])       # 语义检索只返回无关条目
    vs.docstore = type("DS", (), {"_dict": {"1": target, "2": other}})()
    monkeypatch.setattr("rag_agent.tools.expand_query",
                        lambda q, g: ("Lae'zel 养鸡妹", [("养鸡妹", "Lae'zel", 0.98, 1003)]))

    out = search_knowledge_base.invoke({"query": "养鸡妹好用吗", "game": "test_game"})
    assert "【参考 1】[EN] Lae'zel" in out


# ══════════════════════════════════════════════
#  I-31 title_pin 词面补位
# ══════════════════════════════════════════════

def test_pin_词面命中补位_向量召回够不着也能救回(monkeypatch):
    """I-31 核心场景：中英混合库里 zh 块全局排名低（HK 螳螂爪块排 532/1960），
    fetch_k 截断后向量召回取不到，但 query 里有它的 title——词面补位救回并置顶。"""
    far = Document(page_content="螳螂爪：爬墙必备。",
                   metadata={"language": "zh", "title": "螳螂爪"})
    near = Document(page_content="Longnail: a charm.",
                    metadata={"language": "en", "title": "Longnail"})
    vs = _patch_vs(monkeypatch, [near])     # 向量召回里没有 far（模拟排名 532 够不着）
    vs.docstore = type("DS", (), {"_dict": {"1": far, "2": near}})()

    out = search_knowledge_base.invoke({"query": "螳螂爪怎么获得", "game": "test_game"})

    assert "螳螂爪：爬墙必备。" in out
    assert out.index("螳螂爪：爬墙必备。") < out.index("Longnail")


def test_pin_排除游戏名与别名_不霸屏(monkeypatch):
    """护栏 1：query 里的游戏名/别名不该 pin 同标题块（否则「空洞骑士护符推荐」
    被 title=空洞骑士 的 4 条块霸屏，比不改更糟——服务器实测）。"""
    game_page = Document(page_content="测试游戏百科首页", metadata={"language": "zh", "title": "测试游戏"})
    charm_page = Document(page_content="护符大全", metadata={"language": "zh", "title": "护符"})
    vs = _patch_vs(monkeypatch, [], cfg_extra={
        "name_short": "Test Game", "aliases": ["测游", "tg"]})
    vs.docstore = type("DS", (), {"_dict": {"1": game_page, "2": charm_page}})()

    out = search_knowledge_base.invoke({"query": "测试游戏护符推荐", "game": "test_game"})

    assert "护符大全" in out                      # title=护符 正常补位
    assert "测试游戏百科首页" not in out          # title=测试游戏 被排除


def test_pin_同一title只补一条(monkeypatch):
    """护栏 3：同 title 多块最多补 1 条（va11halla 的 5 条 Julianne 块曾占满 top-4）。"""
    a = Document(page_content="螳螂爪概述。", metadata={"language": "zh", "title": "螳螂爪"})
    b = Document(page_content="螳螂爪获取路线。", metadata={"language": "zh", "title": "螳螂爪"})
    vs = _patch_vs(monkeypatch, [])
    vs.docstore = type("DS", (), {"_dict": {"1": a, "2": b}})()

    out = search_knowledge_base.invoke({"query": "螳螂爪怎么获得", "game": "test_game"})

    assert out.count("【参考") == 1               # 只补 1 条
    assert "螳螂爪概述。" in out or "螳螂爪获取路线。" in out


def test_pin_act越界不补(monkeypatch):
    """title_pin 与向量检索遵守同一 act 过滤：越界章节内容不被补位。"""
    far = Document(page_content="Act 3 章节的螳螂爪剧情。",
                   metadata={"language": "zh", "title": "螳螂爪", "act": 3})
    vs = _patch_vs(monkeypatch, [])
    vs.docstore = type("DS", (), {"_dict": {"1": far}})()

    out = search_knowledge_base.invoke(
        {"query": "螳螂爪怎么获得", "game": "test_game", "max_act": 1})

    assert "螳螂爪剧情" not in out


def test_pin_单字title不补(monkeypatch):
    """单字 title 误命中风险大（title「水」会被「怎么获得水资源」命中），跳过。"""
    d = Document(page_content="水：常见资源。", metadata={"language": "zh", "title": "水"})
    vs = _patch_vs(monkeypatch, [])
    vs.docstore = type("DS", (), {"_dict": {"1": d}})()

    out = search_knowledge_base.invoke({"query": "怎么获得水资源", "game": "test_game"})

    assert "水：常见资源。" not in out


def test_search_去重键含title_同文不同title不互吞(monkeypatch):
    """护栏 2：HK 库里一批 3–8 字残块正文完全相同、title 不同，
    只按正文去重会吞掉正常页（「螳螂领主打法」曾因此丢 Mantis Lords）。"""
    same = "同文残块"
    docs = [
        Document(page_content=same, metadata={"language": "zh", "title": "螳螂爪", "_score": 0.1}),
        Document(page_content=same, metadata={"language": "zh", "title": "螳螂领主", "_score": 0.2}),
    ]
    _patch_vs(monkeypatch, docs)
    # query 故意不含任何 title 词，避免 title_pin 干扰去重测试
    out = search_knowledge_base.invoke({"query": "怎么打那个 boss", "game": "test_game"})
    assert "【参考 1】" in out and "【参考 2】" in out
