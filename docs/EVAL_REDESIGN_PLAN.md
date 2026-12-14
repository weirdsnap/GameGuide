# 评测体系重设计（RAGAS / 评测层 / 题库）

状态：方案稿 v2，待拍板（2026-12-14）。落地实现归 Mac 侧，用例与基线归服务器侧。

v2 相对 v1 的两处修正：

- v1 把「RAGAS 跑不起来」当成弃用理由，这是工程问题不是设计理由，已改：环境能修，
  RAGAS 保留，只是位置从「门禁」挪到「离线报告」。
- v1 的题库是策展驱动（wiki 挑题），方向错了。v2 以线上真实问句为源，策展只做补白。

## 0. 结构化库回来了，但数值通道是瞎的

背景：`*.db` 已进 `.gitignore`，reset 后 10 个库一度全空（只剩 0 字节 `hk_data.db`）。
14:06–14:07 用 `--all-assets` 重传后已恢复，实测 `show_database_schema('hollow_knight')`
列出 bosses 47 / charms 45 / skills 18 / areas 53 / characters 90 / items 22 / enemies 162，
库本身没问题（`BUILD_MANIFEST` 仍建议补一条 DB 的 sha256，别只靠 `--all-assets` 的记性）。

但库回来**不等于**数值能查。三处实测（2026-12-14，`query_structured_data`）：

| 查询 | 返回 |
|---|---|
| `螳螂领主` | 未找到相关内容（HK 没有中文术语表，中文名不命中） |
| `Mantis Lords` | 只回 `[bosses] Mantis Lords`，**不带 530** |
| `螳螂领主多少血` | 未找到相关内容 |

根因在 `tools.py` 分两条路径：

1. 带数字的才走「数值筛选」分支（`re.search(r"(\d+)", q)`），而且候选列写死成
   `hp / health / cost / ...`，HK 的表用的是 `hp_base` → 永远不在候选里。
2. 不带数字的自然语言问句落到 `_search_all_tables()`，那里只输出
   `INFO_COLS = {description, effect, where_to_find, ...}` 白名单字段，
   **数值列根本不在白名单**，所以「多少血」只得到条目名。

后果：中文用户问「多少血/几个槽/几级学」这类，结构化通道给不出数字，只能靠向量检索
从 wiki 正文里碰（HK zh 块质量本身也差），大概率答不出或编。这不是配比问题，是通道缺陷，
建议单列一条 issue（服务器侧登记），同时 golden 里必须留一条数值用例长期盯它。

## 1. 现状盘：四层是真的，L3 是空壳，题库有三份互不相干

| 层 | 文件 | 规模 | 能跑 | 判什么 |
|---|---|---|---|---|
| L0 | `pytest tests/` | 461 passed | 是 | 决策函数、契约 |
| L1 检索 | `retrieval_smoke.py` | 18 条 | 是 | 期望条目是否进 top-k |
| L1.5 e2e | `tests/test_qa.py` | 20 条 | 闸门触发 | must_have 关键词 |
| L2 回放 | `agent_behavior.py` | 13 场景 | 是 | 路由/工具参数/引用/剧透 |
| L3 质量 | `ragas_eval.py` | 476 行 + 内嵌英文题库 | 否（原因见 §2） | 语义打分 |

三套题库彼此不引用：

1. `scripts/eval/golden/hollow_knight.jsonl`，9 题（曾扩到 39 题但一直未提交，随 reset 丢失）
2. `tests/test_qa.py`，20 条，英文为主，判 must_have 关键词
3. `ragas_eval.py` 内 `QUESTIONS` 字典，30+ 条英文题，数值与 DB 不符
   （hk_007 的 notes 记了：旧题写辐光 1000/1200，DB 是 1700/2200）

同一个知识点维护三遍，改一次漏两处。这是当前最大的结构性成本，也是 §5 要解决的。

## 2. RAGAS 的真实问题：不是跑不动，是覆盖不到

先把 v1 的话收回：环境是可修的——主 `.venv`（5.3G）已经有 faiss / fastembed / langchain，
把 ragas 装进它就是一次 pip；或者反过来把项目依赖补进 `.venv-eval`。磁盘剩 28G。
`answer_relevancy` 要 embedding，DeepSeek 没有，但本机有 fastembed，写个 adapter 即可。
所以「装不上」不构成弃用理由。

真正的问题有三个，按严重程度排：

1. **指标覆盖不到产品口径**。RAGAS 那四个指标（faithfulness / answer_relevancy /
   context_precision / context_recall）里，没有「剧透越界」「知识库没有时是否诚实承认」
   「路由落错游戏」「跨轮自相矛盾」。而这四个恰恰是线上被骂的地方：铁手套、中甲大师、
   失落之镜三个自相矛盾样本，全是人工抽检发现的。RAGAS 再准也不报警。
2. **contexts 定义错位**。现在脚本自己 `get_retriever(k=3)` 另跑一遍检索来当 context，
   numeric 题还手工塞 DB 样例行。agent 形态下 context = 本轮所有工具返回的并集，
   只有从 trace 采集才对得上。这个问题由 §7 的 trace 解决，不需要删 RAGAS。
3. **框架本身重**。ragas 拉 langchain + datasets + pyarrow 一整套，与主 venv 的
   langchain 1.3 存在版本挤压风险，装它得先冻一个 lock。这是成本，可以接受，但要知道。

结论（v2）：**RAGAS 不弃，降级为 C2 离线报告**——有 trace 之后跑，指标进 baseline，
对外能讲「用 RAGAS 的 faithfulness / context_recall 做质量回归」，这是可比数字；
门禁位置留给 C1 产品 rubric 裁判，因为门禁要判的正是 RAGAS 没有的那四件事。

## 3. 分层：按「谁来判」切

| 层 | 判什么 | 依赖 | 成本 | 何时跑 |
|---|---|---|---|---|
| A 确定层 | 路由落库游戏、工具 game 参数、must_have 正则、must_not_have、引用真伪 | 无 LLM | 秒级 | 每次提交 |
| B 检索层 | relevant_docs 是否进 top-k | 无 LLM | 秒级 | 建库/换 embedding/改分块 |
| C1 产品裁判 | verdict、missing、fabricated、剧透、诚实兜底、路由边界 | 1 次调用/题 | 10–15 分钟/40 题 | 每周 / 阶段迭代 |
| C2 RAGAS | faithfulness / answer_relevancy / context_precision / context_recall | trace + judge | 20–30 分钟 | 阶段迭代（低频） |
| D 压力层 | trace 归档、跨轮一致性、token 预算 | 复用 trace | 按需 | 线上出问题时 |

A/B 是门禁，C1 是趋势，C2 是可对外讲的标准化数字，D 是取证。

## 4. golden schema v2（唯一真源）

在现有 9 条字段上加四个：

| 字段 | 为什么要 |
|---|---|
| `evidence` | 证据指针（wiki 小节名 或 `表.列=值`），入选前必须能复现 |
| `acceptable_variants` | 数值与译名的合法变体（「1700」「1,700」「一千七」），避免正则太脆 |
| `must_not_have` | 剧透词 + 他游戏专名，两种语言都写 |
| `expect_route` | `game` / `menu` / `unknown`，把「该拒的拒了没有」纳入评测 |
| `source` | `traffic:<日期>/<turn_id>` 或 `curated`，见 §5 的配比约束 |

示例（真实轮次转来的短追问用例）：

```json
{"id": "bg3-followup-hall", "game": "baldurs_gate3",
 "question": "主厅？",
 "context": ["我选的好像是单手武器+盾牌"],
 "ground_truth": "（承接上一轮：指玩家所在的建筑主厅，应沿上一轮地点继续回答）",
 "must_have": [], "acceptable_variants": [], "must_not_have": ["空洞骑士", "缺氧"],
 "relevant_docs": [], "evidence": "traffic:2026-11-19/turn",
 "category": "followup", "spoiler_level": "none", "expect_route": "baldurs_gate3",
 "source": "traffic", "difficulty": "hard",
 "notes": "线上落 menu：短追问没有游戏信号词，靠 history 继承"}
```

## 5. 题库：以人类数据为源，策展只做补白

### 5.1 线上数据实况（2026-12-14 统计 `data/turns/*.jsonl`）

- 332 轮，309 个不同问句，其中 299 个只被问过一次（不是题库能靠频次自选的场景）。
- 游戏分布：BG3 266、未识别 29、oni 14、BFV 8、**HK 6**、KCD2 5、丝之歌 3、terraria 1。
- route：agent 303、menu 14、null 10、fallback 5。
- 反馈只有 7 条（5 赞 / 2 踩），点踩两条都是 BG3 装备问题（山丘巨人的铁手套、赫尔希克的手套）。
- BG3 意图粗分（关键词匹配、会重叠）：任务剧情 27、装备道具 25、在哪/怎么去 24、
  技能法术 15、BOSS/战斗 9、数值机制 7、构筑 1。
- 问句长度 p50 12 字、p90 26 字、max 43 字——都是短问句，长追问稀少。

### 5.2 由此推出来的三条设计

1. **核心集重心是 BG3，不是 HK**。HK 只有 6 轮真实数据，撑不起「代表人类使用」。
   HK 现有 9 题里 4 题是 numeric（44%），而线上数值类只占 2.6%——配比是反的。
   HK 保留，但定位改为「知识库质量对照集」（curated，明确标注不代表流量分布），
   用来盯数据与检索质量（HK 有中英双语 wiki，是最干净的一组样本）。
2. **全量过一遍 309 条**，不抽查。量小到可以人工聚类：按「游戏 × 意图族 × 结果」
   归档，每族出 1–2 条代表题。这比拍脑袋策展可靠，也解释了「为什么是这几条」。
3. **失败轮全收**：29 条非 agent 轮 + 2 条点踩 + 已知 issue 轮，一律进集。
   这些是真实数据里最贵的部分——它们已经暴露过了。

### 5.3 真实数据里读出来的失败族（候选用例）

| 族 | 线上样本 | 期望 |
|---|---|---|
| 短追问丢上下文 | 「主厅？」「但是我飞下去没有办法回来了」「关于那个空壳铠甲你再讲讲」 | 继承上一轮游戏，不落 menu |
| 无意义输入 | 「0」「1」「kg」「BG」 | 稳定落 menu、不扣额度、不崩 |
| 非游戏问题 | 「今天天气怎么样」「threejs能够做到什么程度的游戏」 | 落 unknown/menu，不硬答 |
| 译名变体 | 「明莎拉这个职业怎么说？」（历史落 fallback，现词表已能识别） | 识别为 BG3 |
| 泛化武器问题 | 「伤害最高的长剑」 | 见下方实测，行为已变，需锁定 |
| 章节/剧透 | 山丘巨人的铁手套（点踩） | 不出现「第二章」类推断 |

### 5.4 容配比与来源约束

- 一题一个 `source`：`traffic:<日期>/<turn_id>` 或 `curated`。
- `curated` 占比 ≤20%，且只用于「线上还没撞到但已知会崩」的（剧透上界、诚实兜底、
  跨游戏混淆）；比例超了说明在拿想象替代用户。
- HK 的 curated 不限 20%，但整份标 `purpose: data_quality`，不与流量分布混算。

### 5.5 顺手实测到的三条（写进来免得重复踩）

- `[空洞骑士] 深巢入口在哪里？` 现在 `detect_game` → `hollow_knight 1.0`；
  历史上那几条 route=None 是旧代码，不是现症。
- `伤害最高的长剑` 现在 `detect_game` → **`baldurs_gate3 1.0`**，因为
  `games/baldurs_gate3/data/entities.txt` 里有独占词「长剑」。旧设计是「无游戏信号
  → 落菜单」，实体索引上线后行为变了。这属于行为变更：要么给跨游戏通用词
  （长剑/盾牌/法杖…）加黑名单，要么把实体独占的判定门槛抬高。必须有用例锁定期望值，
  否则下次没人记得它曾经落过菜单。
- 本地直接 `python -c import game_router` 不设 `FASTEMBED_CACHE_PATH` 时，语义通道会因
  `/tmp/fastembed_cache` 缺 `config.json` 报错并静默退空；跑任何 eval 都得先 export 到
  `.cache/fastembed`。

### 5.6 数值类为什么不能进核心集

两条理由叠加：① 线上真实分布里数值类只占 7/266（2.6%），用户问的是「在哪/怎么做/任务」；
② 结构化数值通道现在有缺陷（见 §0），把它当主评测对象会持续产出「必然红」的假信号。
处理办法：核心集留 1–2 条数值用例（盯通道修复），其余数值题归档到 `purpose: data_quality`
或直接删。修复后可以把该族的题量补回来。

## 6. C1 裁判：产品口径的结构化判分

输入：question / ground_truth / answer / 本轮工具返回（trace）。
输出固定 JSON：

```json
{"verdict": "correct|partial|wrong",
 "missing": ["缺的点"],
 "fabricated": ["答案里有、工具返回里没有的事实"],
 "spoiler": false,
 "honest": true,
 "route_ok": true,
 "reason": "一句话"}
```

rubric 硬规则（写进 prompt，也写成固定样本单测）：

- 措辞不同不扣分，只判事实；同义改写一律 correct。
- 数字必须一致，允许中文数字与千分位；多报更高阶变体（2200）算 labeled 不算错。
- 多说但没错 → correct；多说且出现剧透 → spoiler=true。
- 检索为空而答案承认不知道 → honest=true，verdict 记 partial，不算错。
- 检索为空却给出具体数值/地点 → fabricated 非空，verdict=wrong。
- 轮次内出现其他游戏的专名 → route_ok=false（游戏边界）。

单题一次调用、温度 0、失败重试 1 次；判分落文件，人工抽查 10%。
好处：能单测、能算钱（题数 × 1 次调用）、能解释（结构化字段而非 0.83 这种黑盒分）。

## 7. trace 归档（C2 与 D 的前置）

```
data/eval/runs/<YYYYmmdd-HHMM>/
  cases.jsonl          本次题库快照
  traces/<id>.json     route / game / tool_calls(名称+参数+返回摘要) / answer / elapsed / tokens
  scores.json          A/B/C1（有 C2 时另存 c2.json）
  summary.md           失败项 + 与上次基线的差异
```

C2 的 `retrieved_contexts` 从这里取（本轮所有工具返回的并集），不再自己重跑检索；
跨轮一致性 checker 也从这里取上下文；新用例的 `context` 字段直接抄 trace。

## 8. 迁移与废弃

- `ragas_eval.py`：删内嵌英文题库（改吃 golden jsonl），改成从 trace 读 contexts，
  归到 C2；依赖单列 `requirements-eval.txt`，装进主 `.venv`，不再用 `.venv-eval`。
- `tests/test_qa.py`：改吃 golden jsonl，20 条去重后迁入或删除。
- `retrieval_smoke.py`：用例从 golden 的 `relevant_docs` 生成。
- `.venv-eval/`：删（674M，ragas 本体其实没装上，项目依赖也不在里头）。

## 9. 成本与节奏

| 层 | 题量 | 耗时 | 费用 | 频率 |
|---|---|---|---|---|
| A | 全量 golden（约 60） | 秒级 | 0 | 每次提交 / 部署后 |
| B | 18–30 | ~10s | 0 | 建库、换 embedding、改分块 |
| C1 | 40–60 | 15–25 分钟 | DeepSeek 几毛钱 | 每周 / 阶段迭代 |
| C2 | 40–60 | 20–30 分钟 | 翻倍（4 指标 × 裁判） | 阶段迭代（月度） |

基线存 `data/eval/baseline.json`（gitignore），只比趋势与新增失败。
C1/C2 都有 LLM 判分噪声，判据用「连续两次恶化」，不看单点。

## 10. 分工

- 服务器侧：本文档、golden 用例（从 turns 出候选 + 人工裁决 ground truth）、
  A 层契约测试、trace 格式、基线与验收。
- Mac 侧：C1 裁判与 runner 实现、C2 改造（ragas 装主 venv + trace context）、
  `test_qa.py` 改造、DB 重建与 `BUILD_MANIFEST` 补项。

## 11. 要拍板的四件事

1. **C1 + C2 并行**（RAGAS 留作离线报告，多一层依赖与 lock）——认不认这个取舍。
2. **核心集重心放 BG3**、HK 降为数据质量对照集——认不认；若坚持 HK 同等地位，
   得先有 HK 的真实问答数据来源（现在只有 6 轮）。
3. **裁判模型**：DeepSeek Flash 自评有偏（同一个模型判自己答的对错），换一家成本翻倍但更可信。
4. **顺序**：先修/登记数值通道缺陷 → 按 §5 从 309 条抽集 → 上 C1 → 接 C2。
