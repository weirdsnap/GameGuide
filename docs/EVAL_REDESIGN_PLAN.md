# 评测体系重设计（RAGAS / 评测层 / HK 题库）

状态：方案稿，待拍板（2026-12-14）。落地实现归 Mac 侧，用例与基线归服务器侧。

## 0. 先报一个阻断项：结构化库在服务器上全没了

`*.db` 已进 `.gitignore`（新口径：构建产物不进 git），reset 到 origin/main 之后，
10 个游戏的 SQLite 一个都没在：

```
$ ls games/*/*.db
-rw-r--r-- 1 snap snap 0 Dec 14 14:03 games/hollow_knight/hk_data.db   # 0 字节残壳

$ show_database_schema('hollow_knight')  → [Hollow Knight (空洞骑士)] 数据库中没有数据表。
$ query_structured_data('螳螂领主多少血')  → (数据库中未找到相关内容)
```

`hk_data.db` 里 4 张表全无，`query_structured_data` 整条通道空转。现有 9 条 golden 里
4 条是 numeric（530 / 1700 / 2 / 1800，ground_truth 明确写「取自 hk_data.db」），
现在跑必然全红——**先补库，再谈评测**，否则测出来的分数测的是残骸。

补法（Mac 侧）：`build_game_db.py` 重建 → `vectorstores.sh --db --entities <game>` 传库。
哪些游戏要一起补，取决于 DB 是否也进了本机 gitignore——这个口子以后再撞一次就没数据了，
建议 build 脚本输出到 `data/build/<game>.db` 并加一条「产物备份」的约定。

补充证据：12-14 那次「运行资产重传」只覆盖了 9 个向量库 + `entities.txt` + `entities_vec.npz`
（22MB，14:02 落地），SQLite 不在其中——`docs/BUILD_MANIFEST.md` 第 93 行自己写了
「目前清单只覆盖向量库。SQLite（`build_game_db.py`）和实体索引……」。所以这不是传输失败，
是清单里压根没有这一项，得单独立一条。

## 1. 现状盘：四层是真的，L3 是空壳，题库有三份互不相干

| 层 | 文件 | 规模 | 能跑 | 判什么 |
|---|---|---|---|---|
| L0 | `pytest tests/` | 461 passed | 是 | 决策函数、契约 |
| L1 检索 | `retrieval_smoke.py` | 18 条 | 是 | 期望条目是否进 top-k |
| L1.5 HK e2e | `tests/test_qa.py` | 20 条 | 闸门触发 | must_have 关键词 |
| L2 回放 | `agent_behavior.py` | 13 场景 | 是 | 路由/工具参数/引用/剧透 |
| L3 质量 | `ragas_eval.py` | 476 行 + 内嵌英文题库 | **否** | 语义打分 |

三套题库彼此不引用：

1. `scripts/eval/golden/hollow_knight.jsonl`，9 题（9 月扩到 39 题但一直未提交，随 reset 丢失）
2. `tests/test_qa.py`，20 条，英文为主，判 must_have 关键词
3. `ragas_eval.py` 脚本内 `QUESTIONS` 字典，30+ 条英文题，数值与 DB 不符
   （hk_007 的 notes 记了：旧题写辐光 1000/1200，DB 是 1700/2200）

同一个知识点维护三遍，改一次漏两处。这是当前最大的结构性成本。

## 2. L3 跑不起来的三条独立原因

a. **环境不成立**。`.venv-eval` 674M / 74 个包，ragas 本体没装上，也没有 faiss、fastembed
（这些在主 `.venv`，5.3G）。而脚本要 `import rag_agent` → 用 `.venv-eval` 跑必挂。
要能跑就得两套重依赖装两份，或者合并成一套。

b. **口径不成立**。`contexts` 是脚本自己 `get_retriever(k=3)` 另跑一遍检索拿的，
不是 agent 实际看到的工具返回；numeric 题还手工塞几行 DB 样本当 context。
于是 faithfulness / context_precision 测的是「另一次检索」而不是线上链路。
更根本的是：agent 形态下「检索上下文」不是一个确定集合，它是多轮工具调用拼起来的
中间产物，RAGAS 那套单次检索假设在这里不成立。

c. **场景不成立**。题库是英文的，要靠预置 `（评估会话：xx）` 占位 history 才能路由；
线上不存在这种会话。测出来的分和用户遇到的事没关系。

三条压下来：`context_precision` / `faithfulness` 在 agent 架构里定义不成立，
真正有用的只剩 `answer_accuracy`——而它本质就是「用 LLM 判对错」，不需要框架。

## 3. 新分层：按「谁来判」切，不按框架切

| 层 | 判什么 | 依赖 | 成本 | 何时跑 |
|---|---|---|---|---|
| A 确定层 | 路由落库游戏、工具 game 参数、must_have 正则、must_not_have、引用真伪 | 无 LLM | 秒级 | 每次提交 |
| B 检索层 | relevant_docs 是否进 top-k | 无 LLM | 秒级~10s | 建库/换 embedding/改分块 |
| C 语义层 | verdict（对/部分/错）、missing、fabricated、剧透、诚实兜底 | 1 次裁判调用/题 | 10–15 分钟/14 题 | 每周 / 阶段迭代 |
| D 压力层 | trace 归档、跨轮一致性、token 预算 | 复用 trace | 按需 | 出了线上问题时 |

A/B 是门禁，C 是趋势，D 是取证。现有 `agent_behavior.py` 落在 A 里（它的四项判定都是确定层），
`retrieval_smoke.py` 落在 B 里，都保留；要变的是 C 换实现，以及三份题库合并成一份。

## 4. golden schema v2（唯一真源）

在现有 9 条字段上加四个：

| 字段 | 为什么要 |
|---|---|
| `evidence` | 证据指针（wiki 小节名 或 `表.列=值`），入选前必须能 grep/查库复现 |
| `acceptable_variants` | 数值与译名的合法变体（「一千七」「1700」「1,700」），避免正则太脆 |
| `must_not_have` | 剧透词 + 他游戏专名，两种语言都写 |
| `expect_route` | 负样例用：`menu` / `unknown` / 指定游戏，把「该拒的拒了没有」纳入评测 |

示例：

```json
{"id": "hk_007", "game": "hollow_knight", "question": "辐光多少血？",
 "ground_truth": "辐光（The Radiance）HP 为 1700；无上辐光（Absolute Radiance）为 2200。",
 "must_have": ["1700"], "acceptable_variants": ["1700", "1,700", "一千七"],
 "must_not_have": [],
 "relevant_docs": ["Radiance"], "evidence": "hk_data.db bosses.hp_base",
 "category": "numeric", "spoiler_level": "mid", "expect_route": "hollow_knight",
 "source": "curated", "difficulty": "easy", "notes": "实体消歧：普通 vs 无上"}
```

`must_not_have` 里放 2200 这条要谨慎：多给了无上辐光的血量算不算错？
按 C 层 rubric 的口径是「correct 但 labeled」，所以它更该是 `notes` 里的人工检查点，
不是机判禁词——这类边界正是 schema 要逼我们想清楚的地方，不要一律塞禁词。

## 5. HK 题库怎么重建

规模：**core 12 + 边界 2**，不要一口气回到 39。

| 类别 | 条数 | 说明 |
|---|---|---|
| location | 3 | 螳螂爪、深巢入口（已有 smoke 覆盖）、苦痛之路 |
| numeric | 3 | 螳螂领主 530、亡者之怒 2 槽、觉醒梦钉 1800（全部依赖 DB 回来） |
| mechanic | 3 | 劈魂 skip、下劈反弹、梦之钉传送 |
| lore | 3 | 容器身份、龙牙姐/米拉的可避免死亡、辐光相关（1 条 L3） |
| 边界 | 2 | ① 知识库没有的（诚实兜底）② 问他游戏（该拒） |

入选三关，缺一不进：

1. `evidence` 能在 `games/hollow_knight/data/wiki_data*.md` 或 `hk_data.db` 里查到；
2. 专名用「中文（英文）」官方译名，英文专名留在括号里（顺带成为中英映射用例）；
3. 数值必须有出处，不凭记忆——hk_007 就是这么抓到旧题 1000/1200 是错的。

来源：现有 9 题 + `test_qa.py` 的 20 条 + 6 轮真实 HK 流量，去重合并；
不再新造第四套题库。英文题改中文（产品是中文问答），保留英文专名。

入库即提交（jsonl 进仓库）。39 题那次丢，根因就是「扩集只在工作区」。

## 6. 裁判：60 行替代 RAGAS 那 476 行

输入：question / ground_truth / answer / 工具返回摘要（来自 trace）。
输出固定 JSON：

```json
{"verdict": "correct|partial|wrong",
 "missing": ["缺的点"],
 "fabricated": ["答案里有、工具返回里没有的事实"],
 "spoiler": false,
 "honest": true,
 "reason": "一句话"}
```

rubric 硬规则（写进 prompt，也写成单测的固定样本）：

- 措辞不同不扣分，只判事实；同义改写一律 correct。
- 数字必须一致，允许中文数字与千分位；多报一个更高阶变体（2200）算 labeled 不算错。
- 多说但没错 → correct；多说且出现禁词/剧透 → spoiler=true。
- 检索为空而答案承认不知道 → honest=true，verdict 记 partial（不算错）。
- 检索为空却给出了具体数值/地点 → fabricated 非空，verdict=wrong。

单题一次调用、温度 0、失败重试 1 次；判分落文件，人工抽查 10%。
这套的好处是：能单测（给固定 answer 断言 verdict）、能算钱（题数×1 次调用）、
能解释（missing/fabricated 是结构化字段，不是 0.83 这种黑盒分）。

## 7. trace 归档（这次一并定下来）

```
data/eval/runs/<YYYYmmdd-HHMM>/
  cases.jsonl          本次题库快照（题库变了也追得回当时用的哪一版）
  traces/<id>.json     route / game / tool_calls(名称+参数+返回摘要) / answer / elapsed / tokens
  scores.json          每题 A/B/C 三层结果
  summary.md           人读的：失败项 + 与上次基线的差异
```

四个用处：判分可复查；新用例从 trace 抄上下文；将来真要 RAGAS 有真实 contexts 可喂；
跨轮一致性 checker（铁手套/中甲大师/失落之镜那种自相矛盾）终于有数据基础。

## 8. 迁移与废弃

- `scripts/eval/ragas_eval.py`：删内嵌英文题库；整体降级为 `scripts/eval/offline/ragas_report.py`
  （只做一次性报告用），或直接删——见第 11 节第 1 条。
- `tests/test_qa.py`：改成吃 golden jsonl，20 条去重后迁入或删除，不再维护第二份。
- `.venv-eval/`：删除。ragas 没装完且结构上跑不了，留着只占 674M。
- `retrieval_smoke.py`：用例从 golden 的 `relevant_docs` 生成，不再单独维护第 18 条清单。

## 9. 成本与节奏

| 层 | 题量 | 耗时 | 费用 | 频率 |
|---|---|---|---|---|
| A | 全量 golden（14） | 秒级 | 0 | 每次提交 / 部署后 |
| B | 18 | ~10s | 0 | 建库、换 embedding、改分块 |
| C | 14 | 10–15 分钟 | DeepSeek 几毛钱 | 每周 / 阶段迭代 |

基线存 `data/eval/baseline.json`（gitignore），只比趋势和新增失败，不看单点分数。
C 层波动大（LLM 判分本身有噪声），判据用「连续两次恶化」而不是「这一次掉了」。

## 10. 分工

- 服务器侧：本文档、golden 用例、A 层契约测试、trace 格式、基线数字与验收。
- Mac 侧：C 层裁判与 runner 实现（`scripts/eval` 实现归 Mac）、`test_qa.py` 改造、
  venv 收敛、`ragas_eval.py` 处置。

## 11. 要拍板的四件事

1. **RAGAS 弃还是留**。我建议弃框架（理由见第 2 节 b），只在需要简历数字时单开一次离线报告。
2. **core 12 够不够**，BG3 要不要进 core（流量 266/332 最高，但数据最烂：armor 缺整类身甲）。
3. **裁判用谁**：DeepSeek Flash 自评有偏，还是换一家（成本翻倍但更可信）。
4. **顺序认不认**：先补 SQLite 库 → 合并题库 → 再上 C 层。库不回来，numeric 那三题一直是红的。
