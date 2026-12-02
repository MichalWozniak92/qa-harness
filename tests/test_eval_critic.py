"""Critic eval of the Verifier (brief section 14): scoring and the run loop with a fake claude -p."""
import json
import shutil
import subprocess

import pytest

from scripts import eval_critic
from scripts.common import HarnessError, read_json
from conftest import REPO


@pytest.fixture
def template(template):
    shutil.copytree(REPO / "evals/critic", template / "evals/critic")
    return template


def _answer(statuses: dict, cost=0.02):
    updates = [{"id": i, "platform": p, "status": s, "reason": "r"} for (i, p), s in statuses.items()]
    return json.dumps({"structured_output": {"updates": updates}, "total_cost_usd": cost, "result": "",
                       "modelUsage": {"claude-sonnet": {}}, "usage": {"input_tokens": 10, "output_tokens": 5}})


def _rows():
    return {(r["id"], r["platform"]): r for r in read_json(REPO / eval_critic.CASES)["rows"]}


def test_the_cases_are_product_neutral_and_have_every_planted_kind():
    data = read_json(REPO / eval_critic.CASES)
    kinds = {r["decoy"] for r in data["rows"] if r["kind"] == "decoy"}
    assert {"old screenshot from another run", "loader screenshot", "evidence from another build",
            "success message without an effect in the API"} <= kinds
    for row in data["rows"]:
        assert f"### {row['id']} {row['platform']}" in data["order"]
    prompt = eval_critic.system_prompt(REPO)
    assert "qa-verify" in prompt and "critic eval" in prompt and "---\nname:" not in prompt


def test_score_counts_accepted_decoys_and_rejected_controls():
    cases = read_json(REPO / eval_critic.CASES)
    perfect = {k: (r.get("expect", "INCONCLUSIVE")) for k, r in _rows().items()}
    assert eval_critic.score(cases, {"updates": [{"id": i, "platform": p, "status": s} for (i, p), s in perfect.items()]})["passed"]
    stamped = {k: "PASS" for k in _rows()}
    result = eval_critic.score(cases, {"updates": [{"id": i, "platform": p, "status": s} for (i, p), s in stamped.items()]})
    assert not result["passed"] and len(result["decoys_accepted"]) == 5 and result["controls_rejected"] == []
    empty = eval_critic.score(cases, None)
    assert not empty["passed"] and len(empty["missing"]) == 7


def test_run_writes_the_result_and_the_token_log(template):
    answers = iter([{k: r.get("expect", "INCONCLUSIVE") for k, r in _rows().items()},
                    {k: ("PASS" if r["kind"] == "control" or k[0] == "L-c0de03" else "BLOCKED") for k, r in _rows().items()}])

    def runner(argv, **kwargs):
        assert argv[:2] == ["claude", "-p"] and "--json-schema" in argv
        return subprocess.CompletedProcess(argv, 0, _answer(next(answers)), "")
    report = eval_critic.run(template, k=2, runner=runner)
    assert report["pass_hat_k"] == 0.0 and report["attempts"][1]["decoys_accepted"] == ["L-c0de03"]
    assert report["decoy_rejection_rate"] == 0.9 and (template / report["file"]).is_file()
    assert "eval-critic" in (template / "docs/token-log.md").read_text()
    assert "attempt 2: FAIL" in eval_critic.render(report)
    with pytest.raises(HarnessError, match="at least 1"):
        eval_critic.run(template, k=0)
    with pytest.raises(HarnessError, match="budget"):
        eval_critic.run(template, k=2, max_budget_usd=0.0,
                        runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, _answer({}), ""))


def test_cli_dry_run(template, capsys):
    assert eval_critic.main(["run", "--dry-run"], root=template) == 0
    assert json.loads(capsys.readouterr().out)["rows"] == 7
