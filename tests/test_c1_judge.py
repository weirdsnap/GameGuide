"""C1 裁判与 golden v2 的单元测试（全部离线：ask_fn/judge_fn 注入假实现）。

方案：docs/EVAL_REDESIGN_PLAN.md §4（golden schema v2）/§6（rubric）/§7（trace 落盘）。
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "c1_judge", ROOT / "scripts" / "eval" / "c1_judge.py")
c1j = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(c1j)


def _case(**over):
    base = {
        "id": "t_001", "game": "hollow_knight",
        "question": "螳螂领主多少血？",
        "ground_truth": "螳螂领主（Mantis Lords）基础血量 530。",
        "category": "numeric", "spoiler_level": "low",
        "must_have": ["530"], "notes": "",
    }
    return {**c1j._CASE_DEFAULTS, **base, **over}


# ══════ golden 加载与校验 ══════

def test_load_cases_applies_defaults(tmp_path):
    p = tmp_path / "g.jsonl"
    p.write_text(json.dumps({
        "id": "a1", "question": "q", "ground_truth": "gt",
        "category": "x", "spoiler_level": "low",
        "relevant_docs": [], "must_have": [], "notes": "",
    }, ensure_ascii=False) + "\n\n# 注释行\n", encoding="utf-8")
    cases = c1j.load_cases(p)
    assert len(cases) == 1
    assert cases[0]["source"] == "curated"
    assert cases[0]["must_not_have"] == []
    assert cases[0]["expect_route"] is None


def test_validate_缺必填字段():
    problems = c1j.validate_case({"id": "x"})
    assert any("question" in p for p in problems)
    assert any("ground_truth" in p for p in problems)


def test_validate_expect_route(tmp_path):
    assert c1j.validate_case(_case(expect_route="menu")) == []
    assert c1j.validate_case(_case(expect_route="hollow_knight")) == []
    assert c1j.validate_case(_case(expect_route="塞尔达"))


def test_validate_source_format():
    assert c1j.validate_case(_case(source="traffic:2026-11-19/abc123")) == []
    assert c1j.validate_case(_case(source="curated")) == []
    assert c1j.validate_case(_case(source="网上抄的"))


def test_validate_variants_shape():
    assert c1j.validate_case(_case(acceptable_variants=[["1700", "1,700"]])) == []
    assert c1j.validate_case(_case(acceptable_variants=["1700"]))


def test_dataset_stats_curated_ratio():
    cases = [_case(id=f"t{i}", source="curated") for i in range(3)]
    cases += [_case(id="tr1", source="traffic:2026-12-01/x")]
    stats = c1j.dataset_stats(cases)
    assert stats["total"] == 4
    assert stats["curated_ratio"] == 0.75
    assert stats["curated_over_20pct"] is True


# ══════ A 层确定检查 ══════

def test_must_have_basic_and_variants():
    answer = "螳螂领主血量是 1,700（晋升后 2,200）"
    assert c1j.check_must_have(answer, ["血量"], []) == []
    assert c1j.check_must_have(answer, ["白宫"], []) == ["白宫"]
    # 变体组：任一写法命中即过
    assert c1j.check_must_have(answer, [], [["1700", "1,700", "一千七"]]) == []
    assert c1j.check_must_have(answer, [], [["530", "五百三"]]) == ["530/五百三"]


def test_must_not_have():
    answer = "空洞骑士的螳螂领主在真菌荒地"
    assert c1j.check_must_not_have(answer, ["赛博朋克"]) == []
    assert c1j.check_must_not_have(answer, ["空洞骑士"]) == ["空洞骑士"]


@pytest.mark.parametrize("route,game,expect,ok", [
    ("agent", "hollow_knight", "game", True),
    ("agent", "hollow_knight", "hollow_knight", True),
    ("menu", None, "menu", True),
    ("menu", None, "game", False),
    ("agent", "oni", "hollow_knight", False),
    ("unknown", None, "unknown", True),
    ("fallback", "hollow_knight", "fallback", True),
    ("agent", "oni", None, True),          # 无期望不检查
])
def test_check_route(route, game, expect, ok):
    assert c1j.check_route(route, game, expect) is ok


# ══════ 裁判输出解析 ══════

def test_parse_verdict_plain():
    text = '{"verdict": "correct", "missing": [], "fabricated": [], "spoiler": false, "honest": true, "route_ok": true, "reason": "一致"}'
    v, err = c1j.parse_verdict(text)
    assert err is None
    assert v["verdict"] == "correct"
    assert v["honest"] is True


def test_parse_verdict_fenced_with_noise():
    text = '好的，判分如下：\n```json\n{"verdict": "partial", "missing": ["白宫"], "spoiler": false}\n```\n以上。'
    v, err = c1j.parse_verdict(text)
    assert err is None
    assert v["verdict"] == "partial"
    assert v["missing"] == ["白宫"]
    # 缺省键有默认值
    assert v["fabricated"] == [] and v["route_ok"] is True


def test_parse_verdict_garbage():
    v, err = c1j.parse_verdict("我觉得这个答案还行")
    assert v is None and err
    v, err = c1j.parse_verdict('{"verdict": "优秀"}')
    assert v is None and "verdict" in err


def test_judge_prompt_contains_rubric():
    prompt = c1j.build_judge_prompt(_case(), "答案文本", "工具返回文本")
    for key in ("只判事实", "fabricated", "spoiler", "route_ok", "答案文本", "工具返回文本"):
        assert key in prompt


# ══════ runner（注入假 ask/judge，全离线）══════

def _fake_ask(answer, route="agent", game="hollow_knight"):
    def _fn(case):
        return answer, {"route": route, "game": game,
                        "tool_calls": 1, "tokens_in": 100, "tokens_out": 50}
    return _fn


def _fake_judge(verdict="correct", reason="ok"):
    def _fn(case, answer):
        return {"verdict": verdict, "missing": [], "fabricated": [],
                "spoiler": False, "honest": True, "route_ok": True,
                "reason": reason}
    return _fn


def test_run_cases_writes_artifacts(tmp_path):
    cases = [_case(), _case(id="t_002", question="白宫在哪？",
                            ground_truth="白色宫殿在远古盆地。",
                            must_have=["远古盆地"])]
    out = c1j.run_cases(cases, ask_fn=_fake_ask("螳螂领主 530 血，白宫在远古盆地"),
                        judge_fn=_fake_judge(), run_dir=tmp_path / "run1")

    run_dir = Path(out["run_dir"])
    assert (run_dir / "cases.jsonl").is_file()
    assert (run_dir / "scores.json").is_file()
    assert (run_dir / "summary.md").is_file()
    assert (run_dir / "traces" / "t_001.json").is_file()

    trace = json.loads((run_dir / "traces" / "t_001.json").read_text("utf-8"))
    assert trace["route"] == "agent"
    assert trace["tool_calls"] == 1
    assert "530" in trace["answer"]

    assert out["failures"] == []  # 两题都应全过


def test_run_cases_collects_failures(tmp_path):
    # 答案缺「530」且出现违禁词，C1 判 wrong → 进 failures
    judge = _fake_judge(verdict="wrong", reason="数值与证据不符")
    out = c1j.run_cases([_case()], ask_fn=_fake_ask("大概是赛博朋克的数值吧"),
                        judge_fn=judge, run_dir=tmp_path / "run2")
    cid, bad = out["failures"][0]
    assert cid == "t_001"
    joined = " ".join(bad)
    assert "530" in joined           # A 层 must_have 缺
    assert "C1 wrong" in joined

    summary = (Path(out["run_dir"]) / "summary.md").read_text("utf-8")
    assert "t_001" in summary and "数值与证据不符" in summary


def test_run_cases_must_not_have_flags(tmp_path):
    case = _case(must_not_have=["缺氧"])
    out = c1j.run_cases([case], ask_fn=_fake_ask("530，和缺氧没关系…哦提到了缺氧"),
                        judge_fn=None, run_dir=tmp_path / "run3")
    assert out["failures"][0][0] == "t_001"
    assert any("must_not_have" in b for b in out["failures"][0][1])


def test_run_cases_ask_exception_not_crash(tmp_path):
    def _boom(case):
        raise RuntimeError("LLM 挂了")
    out = c1j.run_cases([_case()], ask_fn=_boom, run_dir=tmp_path / "run4")
    assert out["failures"]  # route=error 但流程不崩


def test_cli_help_from_foreign_cwd(tmp_path):
    import os
    import subprocess
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "eval" / "c1_judge.py"), "--help"],
        cwd=tmp_path, capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
