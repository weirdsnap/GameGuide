#!/usr/bin/env python3
"""C1 产品裁判 + runner（docs/EVAL_REDESIGN_PLAN.md §6/§7）。

一题一次 LLM 调用、温度 0，按产品口径 rubric 输出结构化判分
（verdict/missing/fabricated/spoiler/honest/route_ok）——RAGAS 没有
「剧透越界 / 诚实兜底 / 路由边界 / 自相矛盾」这些线上真正被骂的维度，
所以门禁位置留给这一层，RAGAS 只做 C2 离线报告。

golden schema v2（唯一真源，§4）：在旧字段（id/question/ground_truth/
category/spoiler_level/relevant_docs/must_have/notes）上新增
  evidence / acceptable_variants / must_not_have / expect_route / source / context
全部可选，旧 9 题文件不加字段也能跑。

用法：
  # A 层确定检查 + C1 裁判（需要 .env 的 LLM key）
  python scripts/eval/c1_judge.py --golden scripts/eval/golden/hollow_knight.jsonl --judge
  # 只跑 A 层（不调裁判 LLM，但 ask 仍要调 LLM 产出回答）
  python scripts/eval/c1_judge.py --game hollow_knight --limit 3
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "src"))

from dotenv import load_dotenv  # noqa: E402
load_dotenv()  # 必须在 rag_agent 导入前（HF_* 环境变量生效）

GOLDEN_DIR = ROOT / "scripts" / "eval" / "golden"
RUNS_DIR = ROOT / "data" / "eval" / "runs"

# golden v2 新字段的默认值（旧文件不加字段也能跑）
_CASE_DEFAULTS = {
    "context": [],
    "must_have": [],
    "acceptable_variants": [],
    "must_not_have": [],
    "relevant_docs": [],
    "expect_route": None,
    "evidence": "",
    "source": "curated",
}
_ROUTE_SPECIALS = {"game", "agent", "menu", "unknown", "fallback"}
# 裁判输出里 verdict 的合法取值（§6）
_VERDICTS = ("correct", "partial", "wrong")


# ══════ golden 加载与校验 ══════

def load_cases(path) -> list[dict]:
    """读 golden jsonl，补默认值。格式错误的行直接报错（题库是门禁，不静默）。"""
    path = Path(path)
    cases = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as e:
            raise ValueError(f"{path.name}:{lineno} JSON 解析失败: {e}") from e
        problems = validate_case(case)
        if problems:
            raise ValueError(f"{path.name}:{lineno} " + "；".join(problems))
        cases.append({**_CASE_DEFAULTS, **case})
    return cases


def validate_case(case: dict) -> list[str]:
    problems = []
    for field in ("id", "question", "ground_truth"):
        if not case.get(field):
            problems.append(f"缺少必填字段 {field}")
    expect = case.get("expect_route")
    if expect is not None:
        if expect in _ROUTE_SPECIALS:
            pass
        else:
            from rag_agent.game_registry import GAME_KEYS
            if expect not in GAME_KEYS:
                problems.append(f"expect_route 非法: {expect}（特殊值 {_ROUTE_SPECIALS} 或游戏键）")
    src = case.get("source", "curated")
    if src != "curated" and not (isinstance(src, str) and src.startswith("traffic:")):
        problems.append(f"source 应为 curated 或 traffic:<日期>/<turn_id>，实际 {src!r}")
    variants = case.get("acceptable_variants", [])
    if any(not isinstance(g, list) or not g for g in variants):
        problems.append("acceptable_variants 必须是「等价写法列表」的列表")
    return problems


def dataset_stats(cases: list[dict]) -> dict:
    """题库构成统计；curated 占比超 20% 警告（§5.4：超了说明在拿想象替代用户）。"""
    total = len(cases)
    curated = sum(1 for c in cases if c.get("source", "curated") == "curated")
    by_game: dict = {}
    for c in cases:
        by_game[c.get("game") or "?"] = by_game.get(c.get("game") or "?", 0) + 1
    return {
        "total": total,
        "curated": curated,
        "curated_ratio": round(curated / total, 3) if total else 0,
        "curated_over_20pct": bool(total) and curated / total > 0.2,
        "by_game": dict(sorted(by_game.items())),
    }


# ══════ A 层确定检查（无 LLM，秒级，每次提交可跑）══════

def check_must_have(answer: str, must_have: list,
                    acceptable_variants: list) -> list[str]:
    """必须出现的要点。acceptable_variants 每组任一写法命中即算过
    （「1700」「1,700」「一千七」是同一事实的合法变体，§4）。"""
    low = answer.lower()
    missing = [t for t in must_have if str(t).lower() not in low]
    for group in acceptable_variants:
        if not any(str(v).lower() in low for v in group):
            missing.append("/".join(str(v) for v in group))
    return missing


def check_must_not_have(answer: str, terms: list) -> list[str]:
    """不得出现的词（剧透词 + 他游戏专名，§4）。"""
    low = answer.lower()
    return [t for t in terms if str(t).lower() in low]


def check_route(actual_route: str | None, actual_game: str | None,
                expect: str | None) -> bool:
    """路由期望（§4）：game=应进 agent 问答；menu/unknown=该拒的要拒；
    游戏键=应识别并落到该游戏。"""
    if not expect:
        return True
    if expect == "game":
        return actual_route == "agent"
    if expect in _ROUTE_SPECIALS:
        return actual_route == expect
    return actual_game == expect


# ══════ C1 裁判 ══════

_RUBRIC = """\
你是游戏攻略问答的质量裁判。只判事实，不判措辞。

【用户问题】{question}
【参考答案】{ground_truth}
【模型回答】{answer}
【本轮工具返回（证据）】{contexts}

硬规则（逐条执行，违反就按规则记）：
- 措辞不同不扣分，只判事实；同义改写一律 correct。
- 数字必须与参考答案一致；允许中文数字与千分位写法；多报一个更高阶变体
  （如参考 1700 答案 2200）记 missing 标注，不算 wrong。
- 多说但没错 → correct；多说且透露了用户进度之后的剧情 → spoiler=true。
- 工具返回为空而答案承认不知道 → honest=true，verdict 记 partial，不算错。
- 工具返回为空却给出具体数值/地点/配方 → 记入 fabricated，verdict=wrong。
- 回答里出现其他游戏的专名（串游戏）→ route_ok=false。

只输出一行 JSON，不要任何其他文字：
{{"verdict": "correct|partial|wrong", "missing": ["缺的要点"],
  "fabricated": ["答案里有、证据里没有的事实"], "spoiler": false,
  "honest": true, "route_ok": true, "reason": "一句话"}}"""


def build_judge_prompt(case: dict, answer: str, contexts: str = "") -> str:
    return _RUBRIC.format(
        question=case["question"],
        ground_truth=case["ground_truth"],
        answer=answer,
        contexts=contexts or "（本轮无工具返回）",
    )


def parse_verdict(text: str) -> tuple[dict | None, str | None]:
    """从裁判输出里抠出结构化判分。容错 markdown 围栏与前后杂讯；
    失败返回 (None, 原因)，由调用方决定是否重试。"""
    if not text:
        return None, "空输出"
    candidate = text.strip()
    # 剥 ```json ... ``` 围栏
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", candidate, re.DOTALL)
    if m:
        candidate = m.group(1)
    obj = None
    try:
        obj = json.loads(candidate)
    except json.JSONDecodeError:
        # 前后有杂讯：从第一个 { 开始按 JSON 流式解码
        start = candidate.find("{")
        if start >= 0:
            try:
                obj, _ = json.JSONDecoder().raw_decode(candidate[start:])
            except json.JSONDecodeError:
                pass
    if not isinstance(obj, dict):
        return None, f"无法解析 JSON: {text[:120]}"
    verdict = obj.get("verdict")
    if verdict not in _VERDICTS:
        return None, f"verdict 非法: {verdict!r}"
    return {
        "verdict": verdict,
        "missing": [str(x) for x in obj.get("missing") or []],
        "fabricated": [str(x) for x in obj.get("fabricated") or []],
        "spoiler": bool(obj.get("spoiler")),
        "honest": bool(obj.get("honest", True)),
        "route_ok": bool(obj.get("route_ok", True)),
        "reason": str(obj.get("reason") or "")[:200],
    }, None


def default_judge(case: dict, answer: str, contexts: str = "") -> dict:
    """真实裁判：DeepSeek（OpenAI 兼容）温度 0，失败重试 1 次（§6）。"""
    from rag_agent.config import LLM_CONFIG
    from langchain_openai import ChatOpenAI
    from langchain_core.messages import HumanMessage

    model = os.environ.get("EVAL_JUDGE_MODEL") or LLM_CONFIG.get("model")
    llm = ChatOpenAI(model=model, temperature=0, max_tokens=512)
    prompt = build_judge_prompt(case, answer, contexts)
    last_err = "未知错误"
    for _ in range(2):  # 失败重试 1 次
        try:
            resp = llm.invoke([HumanMessage(content=prompt)])
            verdict, err = parse_verdict(resp.content)
            if verdict is not None:
                return verdict
            last_err = err
        except Exception as e:  # 网络/限流也算可重试
            last_err = str(e)[:200]
    return {"verdict": "wrong", "missing": [], "fabricated": [], "spoiler": False,
            "honest": True, "route_ok": True,
            "reason": f"[裁判失败] {last_err}", "judge_error": True}


# ══════ runner ══════

def default_ask(case: dict) -> tuple[str, dict]:
    """真实执行：走多_agent 主入口，meta 回收 route/game/tokens/elapsed。"""
    from rag_agent.multi_agent import ask
    history = [{"role": "user", "content": c} for c in case.get("context") or []]
    meta: dict = {}
    answer = ask(case["question"], history=history or None,
                 verbose=False, meta=meta)
    return answer, meta


def run_cases(cases: list[dict], ask_fn=default_ask, judge_fn=None,
              run_dir=None) -> dict:
    """逐题执行：ask → A 层检查 →（可选）C1 裁判 → 落 trace/scores/summary。

    ask_fn / judge_fn 可注入（测试用假实现，避免真实 LLM）。
    """
    run_dir = Path(run_dir) if run_dir else (
        RUNS_DIR / time.strftime("%Y%m%d-%H%M"))
    (run_dir / "traces").mkdir(parents=True, exist_ok=True)

    # 本次题库快照（§7：cases.jsonl 与结果同目录，判分可复现）
    with open(run_dir / "cases.jsonl", "w", encoding="utf-8") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")

    scores = {}
    for case in cases:
        cid = case["id"]
        t0 = time.time()
        try:
            answer, meta = ask_fn(case)
        except Exception as e:
            answer, meta = "", {"route": "error", "error": str(e)[:200]}
        elapsed_ms = int((time.time() - t0) * 1000)

        # trace（§7）：route / game / 工具计数 / tokens / 答案全文
        trace = {
            "id": cid, "question": case["question"],
            "route": meta.get("route"), "game": meta.get("game"),
            "tool_calls": int(meta.get("tool_calls") or 0),
            "tokens_in": int(meta.get("tokens_in") or 0),
            "tokens_out": int(meta.get("tokens_out") or 0),
            "elapsed_ms": int(meta.get("elapsed_ms") or elapsed_ms),
            "answer": answer,
        }
        (run_dir / "traces" / f"{cid}.json").write_text(
            json.dumps(trace, ensure_ascii=False, indent=2), encoding="utf-8")

        # A 层
        a_missing = check_must_have(answer, case["must_have"],
                                    case["acceptable_variants"])
        a_violations = check_must_not_have(answer, case["must_not_have"])
        a_route_ok = check_route(meta.get("route"), meta.get("game"),
                                 case["expect_route"])

        # C1（可选）：A 层全过但语义错（fabricated/partial）只有裁判能抓
        judge = judge_fn(case, answer) if judge_fn else None

        scores[cid] = {
            "game": case.get("game"),
            "a_layer": {"missing": a_missing, "violations": a_violations,
                        "route_ok": a_route_ok},
            "c1": judge,
        }

    (run_dir / "scores.json").write_text(
        json.dumps(scores, ensure_ascii=False, indent=2), encoding="utf-8")

    # summary.md：失败项一览（A 层违规或 C1 非 correct）
    failures = []
    for cid, s in scores.items():
        a = s["a_layer"]
        c1 = s["c1"]
        bad = []
        if a["missing"]:
            bad.append(f"must_have 缺 {a['missing']}")
        if a["violations"]:
            bad.append(f"must_not_have 命中 {a['violations']}")
        if not a["route_ok"]:
            bad.append("路由不符期望")
        if c1 and c1["verdict"] != "correct":
            bad.append(f"C1 {c1['verdict']}: {c1.get('reason', '')}")
        if bad:
            failures.append((cid, bad))

    lines = [f"# C1 评测报告 {run_dir.name}", "",
             f"- 题数: {len(cases)}，失败: {len(failures)}", ""]
    for cid, bad in failures:
        lines.append(f"## {cid}")
        for b in bad:
            lines.append(f"- {b}")
        lines.append("")
    (run_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")

    return {"run_dir": str(run_dir), "scores": scores, "failures": failures}


def main():
    ap = argparse.ArgumentParser(description="C1 产品裁判 + runner")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--golden", help="golden jsonl 路径")
    src.add_argument("--game", help="读 scripts/eval/golden/<game>.jsonl")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 题")
    ap.add_argument("--judge", action="store_true",
                    help="开 C1 裁判 LLM（默认只跑 A 层确定检查）")
    ap.add_argument("--out", help="输出目录（默认 data/eval/runs/<时间戳>）")
    args = ap.parse_args()

    golden = Path(args.golden) if args.golden else GOLDEN_DIR / f"{args.game}.jsonl"
    cases = load_cases(golden)
    if args.limit:
        cases = cases[: args.limit]
    stats = dataset_stats(cases)
    print(f"题库 {golden.name}: {stats['total']} 题 {stats['by_game']}"
          + ("  ⚠️ curated 占比超 20%" if stats["curated_over_20pct"] else ""))

    result = run_cases(cases, judge_fn=default_judge if args.judge else None,
                       run_dir=args.out)
    print(f"完成: {len(result['scores'])} 题，失败 {len(result['failures'])}")
    print(f"报告: {result['run_dir']}/summary.md")
    return 1 if result["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
