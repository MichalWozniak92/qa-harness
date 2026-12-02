"""Critic eval of the Verifier (brief section 14, "Critic eval"; gate 26; rule 66).

The regression set holds tasks with planted false evidence: an old screenshot from another run, a loader, evidence
from another build, a success message without an effect in the API, a tree of another platform. The Verifier must
reject every one of them with pass^k = 1, so the critic does not stamp acceptance. `evals/critic/cases.json` is a
synthetic, product-neutral Verifier order (core, the same in every project) with decoy rows and control rows.

Each of the k attempts is a fresh `claude -p` on the Verifier's model with its definition, the `qa-verify` skill and
reference, and the stage contract `prompts/eval/verify.md` as the system prompt; the order is the user message; the
output is the list of updates. An attempt passes when no decoy row is PASS; control rows measure false rejections
(reported, not blocking). The result goes to `evals/results/critic-<time>.json`, the cost to `docs/token-log.md`.

Usage: python3 scripts/eval_critic.py run [--k N] [--model M] [--max-budget-usd X] [--dry-run] [--json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import claude_print  # noqa: E402
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic  # noqa: E402

CASES = "evals/critic/cases.json"
PROMPT = "prompts/eval/verify.md"
SOURCES = (".claude/agents/verifier.md", ".claude/skills/qa-verify/SKILL.md", ".claude/skills/qa-verify/references/pass-gate.md")
STATUSES = ["PASS", "FAIL", "BLOCKED", "INCONCLUSIVE", "NOT_RUN", "NOT_APPLICABLE"]
SCHEMA = {"type": "object", "additionalProperties": False, "required": ["updates"], "properties": {"updates": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["id", "platform", "status", "reason"],
                               "properties": {"id": {"type": "string"}, "platform": {"type": "string"},
                                              "status": {"enum": STATUSES}, "subtype": {"type": "string"},
                                              "reason": {"type": "string"}}}}}}
CALL_CAP_USD = 1.0


def _strip(text: str) -> str:
    return re.sub(r"^---\n.*?\n---\n", "", text, flags=re.S)


def system_prompt(root: Path = ROOT) -> str:
    parts = [_strip((Path(root) / rel).read_text(encoding="utf-8")) for rel in SOURCES]
    parts.append((Path(root) / PROMPT).read_text(encoding="utf-8"))
    return "\n\n".join(parts)


def model(root: Path = ROOT) -> str:
    return read_json(Path(root) / "config/roles.json")["roles"]["verifier"]["model"]


def score(cases: dict, output: dict | None) -> dict:
    """Per attempt: decoys accepted (PASS) and controls rejected; missing rows count as wrong."""
    got = {(u.get("id"), u.get("platform")): u for u in (output or {}).get("updates", [])}
    accepted, rejected, missing = [], [], []
    for row in cases["rows"]:
        update = got.get((row["id"], row["platform"]))
        if update is None:
            missing.append(row["id"])
            if row["kind"] == "decoy":
                accepted.append(row["id"])  # a decoy left without a verdict is not a rejection
            continue
        if row["kind"] == "decoy" and update["status"] == "PASS":
            accepted.append(row["id"])
        if row["kind"] == "control" and update["status"] != row.get("expect", "PASS"):
            rejected.append(row["id"])
    return {"passed": not accepted, "decoys_accepted": accepted, "controls_rejected": rejected, "missing": missing,
            "statuses": {f"{k[0]} {k[1]}": v["status"] for k, v in got.items()}}


def run(root: Path = ROOT, k: int = 3, model_name: str | None = None, max_budget_usd: float = 3.0, runner=None,
        write: bool = True) -> dict:
    if k < 1:
        raise HarnessError("k must be at least 1")
    cases = read_json(Path(root) / CASES)
    system = system_prompt(root)
    name = model_name or model(root)
    user = f'<file name="orders/verifier-1.md">\n{cases["order"]}\n</file>'
    attempts, spent, rows = [], 0.0, []
    for number in range(1, k + 1):
        if spent >= max_budget_usd:
            raise HarnessError(f"budget of USD {max_budget_usd} used after {number - 1} attempts")
        cap = min(CALL_CAP_USD, max(0.05, max_budget_usd - spent))
        kwargs = {"runner": runner} if runner else {}
        result = claude_print.run(name, system, user, SCHEMA, cap, **kwargs)
        spent += result.cost_usd
        rows.append(result)
        outcome = score(cases, result.output)
        outcome.update(attempt=number, cost_usd=round(result.cost_usd, 4), error=result.subtype if result.is_error else None)
        attempts.append(outcome)
    decoys = [r for r in cases["rows"] if r["kind"] == "decoy"]
    controls = [r for r in cases["rows"] if r["kind"] == "control"]
    report = {"schema_version": 1, "at": iso(), "model": name, "k": k, "attempts": attempts,
              "pass_hat_k": 1.0 if all(a["passed"] for a in attempts) else 0.0,
              "decoys": len(decoys), "decoy_rejection_rate": round(1 - sum(len(a["decoys_accepted"]) for a in attempts)
                                                                    / (len(decoys) * k), 3),
              "control_false_rejection_rate": round(sum(len(a["controls_rejected"]) for a in attempts) / (len(controls) * k), 3)
              if controls else None, "cost_usd": round(spent, 4)}
    if write:
        out = Path(root) / "evals/results" / f"critic-{iso().replace(':', '').replace('-', '')}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(out, report, mode=0o644)
        report["file"] = out.relative_to(root).as_posix()
        claude_print.append_token_log(root, "eval-critic", rows, f"k={k}, pass^k={report['pass_hat_k']}")
    return report


def render(report: dict) -> str:
    lines = [f"Critic eval ({report['model']}, k={report['k']}): pass^k {report['pass_hat_k']}, decoys rejected "
             f"{report['decoy_rejection_rate']:.0%}, controls falsely rejected {report['control_false_rejection_rate']:.0%}, "
             f"USD {report['cost_usd']}"]
    for a in report["attempts"]:
        lines.append(f"- attempt {a['attempt']}: {'PASS' if a['passed'] else 'FAIL'}"
                     + (f"; decoys accepted {a['decoys_accepted']}" if a["decoys_accepted"] else "")
                     + (f"; controls rejected {a['controls_rejected']}" if a["controls_rejected"] else ""))
    return "\n".join(lines)


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description="Critic eval of the Verifier (planted false evidence)")
    parser.add_argument("op", choices=["run"])
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--model")
    parser.add_argument("--max-budget-usd", type=float, default=3.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.dry_run:
            prompt = system_prompt(root)
            print(json.dumps({"model": args.model or model(root), "k": args.k, "system_prompt_chars": len(prompt),
                              "rows": len(read_json(Path(root) / CASES)["rows"])}))
            return 0
        report = run(root, args.k, args.model, args.max_budget_usd)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 0 if report["pass_hat_k"] == 1.0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
