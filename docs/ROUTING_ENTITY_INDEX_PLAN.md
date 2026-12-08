# 路由实体索引计划（ROUTING_ENTITY_INDEX_PLAN）

> 2026-12-08 讨论结论。目标：消灭「手动补信号词」的被动循环，让新实体随数据管线自动获得路由能力。
>
> **状态（2026-12-08）：✅ 已实施**。`scripts/tool/export_entities.py`（导出）+
> `src/rag_agent/entities.py`（运行时加载/匹配）+ `detect_game_detail` 实体通道。
> 9 个游戏共 30,505 个实体词进 git。routing 回归 12/12（原 10/12 的两条
> 「预期失败」被实体通道消灭）；冷启动实测：终焉光芒旅店/石匠公会/塞伦涅信徒
> 等人工词表外的实体全部命中 BG3。测试 `tests/test_entities.py` 9 条。
>
> **语义通道（同日晚追加，用户拍板「信号词放进 RAG 的 key」）**：
> `entities_vec.npz`（30,505 词 float16 向量，进 git）+ `match_semantic_entities`
> （向量召回 top50 + 公共子串≥2 过滤 + 通用词根黑名单 + 独占过滤）→ 弱信号
> （W_GENERIC、exclusive=False）。实测：石匠工会→石匠公会（0.828 top1）、
> 最后之光旅店→终焉光芒旅店（0.933 top1）；三道防线消灭「怎么加点→黏手东多
> (0.937)」「boss怎么打→bosses(0.911)」类误伤。测试 `tests/test_semantic_entities.py`。
> §5 的 glossary 扩充（译名 variants）已被语义通道替代——变体在向量空间
> 天然接近，无需维护 variants 表。单字错别字（塞伦捏/螳螂抓）在向量空间
> 也不够近，由人工 signals 覆盖，后续可加字符模糊第三路。

## 1. 根因（为什么手动补词不是事）

- `detect_game_detail` 全靠 `GAME_SIGNALS` 人工词表命中——每款游戏几十个词。
- 而每款游戏的实体名有**几百到几千个**（DB name 列 / FAISS title / glossary 中文键）。
  覆盖率差两个数量级，新地名、新译名、DLC 内容永远补不完。
- 失败场景是**新会话冷启动**（history 为空）：用户第一句话带实体名
  （「我卡在最后之光旅店…」）→ 识别不出 → 菜单。持续会话不受影响
  （`graph.py:205` 有历史+已确认时无条件沿用，见 docs/P1-1 与
  docs/ROUTING_FINDINGS.md）。

## 2. 实测数据（2026-12-08）

9 个游戏 SQLite name 列，≥2 字实体名共 6619 个：

- **独占 6593（99.6%）**，跨游戏撞词仅 26（0.4%）。
- 撞词大头是通用词（water/armor/mushroom/weapons/locations）与同系列共享角色
  （hornet / the collector / moss mother——HK 与丝之歌共享世界观，路由到哪个都说得通）。
- 结论：**自动派生的误伤风险极小**，独占性过滤 + 通用词黑名单即可收敛。

中文实体缺口（BG3 无结构化 DB、wiki 库全英文 title）：

- 中文实体唯一来源是 glossary（BG3 4434 条 / KCD2 1407 条）。
- 「影心/养鸡妹/下城区」在 glossary（可救）；「塞伦捏/塞伦涅/最后之光旅店/石匠工会」
  **不在任何数据源**（glossary 生成时只选了 top 高频词，中频词被截断漏掉）。
- 所以实体索引必须与 **glossary 扩充策略**配套（见 §5），否则中文中频实体仍识别不出。

## 3. 方案：实体索引自动派生

### 3.1 构建期离线导出 `games/<g>/data/entities.txt`

每行一个实体名（小写归一），数据源合并：

| 来源 | 覆盖游戏 | 说明 |
|---|---|---|
| SQLite DB 各表 name 列 | 有 DB 的游戏（BG3 除外） | 结构干净，几百~几千条 |
| FAISS docstore title 集合 | 全部 | 最全面，BG3 唯一实体源（英文） |
| glossary `name_zh` + `variants` | BG3 / KCD2 | 中文实体唯一来源 |

过滤规则：

- 长度 ≥2（中文字符计 1）；
- 排除 `GENERIC_SIGNALS` 通用词与游戏名本身（name/name_short/aliases）；
- **独占性标记**：只出现在 1 个游戏 → 独占实体（参与路由）；出现在 ≥2 个游戏
  → 写黑名单段，不参与路由（26 个撞词的全集，含同系列共享角色，宁可漏不可错）。

导出挂在建库管线里（`mac_prepare_build.sh` / `ingest_game.py` 顺手生成），
索引随数据更新自动刷新，永远不需要人工维护词表。

### 3.2 运行时 detect 加实体通道

`detect_game_detail` 在人工 signals 加权之后，扫描 query 是否命中独占实体
（词面匹配，同 I-31 title_pin 的匹配方式）：

- 命中独占实体 → 该游戏 `score += W_EXCLUSIVE`、`has_exclusive = True`
  （与人工专有词同权——实体归属判定即游戏归属判定）；
- 索引加载：启动时读全部 `entities.txt`（KB~MB 级），`lru_cache` 常驻；
  成本远低于 FAISS 扫描（I-31 实测 66k title ~20ms，索引文件更小）。

### 3.3 与现有机制的边界

- 人工 `GAME_SIGNALS` **保留**：游戏名/别名/社区黑话（「丝之鸽」打字错误这类）
  依然靠它，实体索引只负责「库里有名字的实体」。
- 会话内沿用逻辑（graph.py 205 行）不变——实体通道只改善冷启动识别率。
- SWITCH_TH / exclusive 语义不变：命中独占实体算专有命中，允许跨游戏切换
  （「最后之光旅店」在 BG3 会话里命中 BG3 实体，不构成切换证据）。

## 4. 验收

- 新会话冷启动用例（无 history）：「我卡在最后之光旅店，附近的塞伦捏秘密任务怎么做？」
  → route=agent, game=baldurs_gate3（依赖 §5 glossary 扩充后）。
- 现有 routing 测试 13/13 不回退；撞词黑名单生效（「water」不定向任何游戏）。
- `tests/` 新增：独占实体命中、共享实体黑名单、单字不命中、游戏名豁免。

## 5. 配套：glossary 扩充策略（中文中频实体）

- 现状：glossary 生成按 wiki_freq top-N 截断，中频词（最后之光旅店 ~402 次）漏掉。
- 方向：生成管线放宽阈值（wiki_freq ≥ 50~100 全量），或引入第二遍补译。
- 归属：生成管线在服务器侧（`scripts/analysis/` 或专门脚本），需两端对齐；
  索引侧（§3）不依赖它完成——先做英文实体 + glossary 现有词，中文中频词
  随 glossary 扩充自动进入下一轮索引。

## 6. 不做的事

- ~~不用 embedding 做路由~~（2026-12-08 已被 §7 推翻：语义通道上线，
  作为词面空池时的兜底，见下）。
- 不改会话状态机制（history 推断已够用；方案 B 服务端会话落地后再考虑
  `confirmed_game` 显式落 session，替换文本推断）。

## 7. 语义通道（2026-12-08 上线，词面空池兜底）

用户拍板：「把信号词放进 RAG 的 key」——译名变体（工会/公会、之光/光芒）
在向量空间天然接近，不靠人工维护 variants。

- 构建：`export_entities.py --vectors` → `data/entities_vec.npz`（fastembed，
  ~3 万词，进 git；服务器跑不动 fastembed，pull 即用）。
- 运行时：`entities.match_semantic_entities()` 向量召回 top50，四道防线：
  ① min_cos 0.75（正确变体实测最低 0.828；绝对阈值挡不住误伤——
  「怎么加点→黏手东多 cos 0.937」，所以阈值只是第一道）；
  ② 公共子串 ≥2 字；③ 词根黑名单（游戏/骑士/击败 等，见 entities.py）；
  ④ 多游戏时按最长公共子串剪弱者（「暗夜之歌」事件，见 §8）。
- detect 侧只在词面空池时加分（W_GENERIC、非 exclusive）：能救冷启动定向
  （GEN_ONLY_CAP 0.35 ≥ DETECT_TH），但不构成切换证据，也避免稀释强信号。

## 8. 真实查询扫描（2026-12-08，25 条实测 → 4 个真问题）

测试驱动的真实查询扫描：25 条真实感变体（同义/口语/错别字/歧义），
12 条偏差中 5 条是期望写错（塞伦捏已在 signals 命中✓、捕虫网本来就是
Terraria 物品✓、殖民者是 RimWorld 词✓、夜之歌命中反而是对的✓），
剩余 4 个真问题已修复并固化进 tests/test_semantic_entities.py：

1. **通用词污染实体索引**：terraria 的 武器/武器列表/boss/bosses、bg3 的
   bosses 混进索引，词面独占通道 W_EXCLUSIVE=1.0 把「新手武器推荐」
   「这个boss打不过」硬拽去 terraria。→ export_entities.py 加
   `_GENERIC_TERMS` 导出过滤（词面词源清洗）。
2. **动词前缀误伤**：「击败和弦团长」靠公共子串「击败」命中 BG3 任务实体
   「击败地精」。→ `_SEMANTIC_STOP_ROOTS` 补「击败」。
3. **多游戏语义结果一刀切误杀**：「暗夜之歌在哪接」BG3 3 候选（共享 4 字）
   vs terraria 2 候选（共享 2 字），按「多游戏+纯通用词→None」规则误判。
   → 语义通道内部按最长公共子串剪弱者，并列保留。
4. **跨语言盲区（已知限制，未修）**：HK 实体索引是英文（wiki 源语言），
   「泪之城/失落近亲」中文查询向量上接近 City of Tears/Lost Kin，但
   字符校验（防线②）必然过滤——中文 query 与英文实体零公共字符。
   根治方向是 glossary 富化中文实体（§5），不是字符校验放宽
   （放宽会放进来「怎么加点→黏手东多」类误伤）。

其他已知边界（刻意不修）：

- 「星座选哪个好」定向 terraria：星座是 Terraria 真实武器名（Zodiac），
  与星座学同词——真歧义，词面独占按设计工作，会话内由 SWITCH_TH 兜底。
- 单字错别字（塞伦捏/螳螂抓）：向量空间不够近（不进 top50），仍靠人工
  signals；字符模糊第三路（编辑距离≤1）留作后续可选。
