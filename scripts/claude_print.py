"""One isolated `claude -p` call for model jobs without tools (enrichment, judge, golden evals).

Step 0 (A16): in the default environment a print call loaded user plugins, skills and hooks (a 139k-token
prefix). The isolation flags below keep the prefix small: project/local settings only, no MCP servers, no
slash commands, our own system prompt, no tools, no session file. The call runs in an empty temporary
folder so no CLAUDE.md is picked up, with auto memory off. The cost cap is client-side and may overshoot
(A7), so callers treat the reported cost as the truth and stop when they exceed their budget.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from scripts.common import HarnessError

META_KEYWORDS = {"$schema", "$id", "$comment"}
# Open item after step 2: subscription usage limits paused a role run and broke half of an eval run. A limit answer
# stops the job (UsageLimitError) instead of being recorded as one failed attempt after another.
USAGE_LIMIT = re.compile(r"(usage limit|limit reached|rate[ _-]?limit|out of extra usage|weekly limit|5-hour limit)", re.I)


class UsageLimitError(HarnessError):
    """The subscription limit is reached: stop the job, keep finished work and retry after the reset."""


@dataclass
class PrintResult:
    output: dict | None
    text: str
    cost_usd: float
    model: str
    usage: dict = field(default_factory=dict)
    is_error: bool = False
    subtype: str = ""
    duration_ms: int = 0


def command(model: str, system_prompt: str, schema: dict | None, max_budget_usd: float,
            tools: str = "", permission_mode: str = "dontAsk") -> list[str]:
    cmd = ["claude", "-p", "--model", model, "--output-format", "json", "--max-budget-usd", f"{max_budget_usd:.4f}",
           "--setting-sources", "project,local", "--strict-mcp-config", "--disable-slash-commands",
           "--system-prompt", system_prompt, "--tools", tools, "--no-session-persistence",
           "--permission-mode", permission_mode]
    if schema is not None:
        # The CLI checks --json-schema with a draft-07 validator that rejects a 2020-12 `$schema` (step 2 pilot);
        # the harness files keep their meta keywords and are still validated locally by jsonschema_lite.
        sent = {k: v for k, v in schema.items() if k not in META_KEYWORDS}
        cmd += ["--json-schema", json.dumps(sent)]
    return cmd


def run(model: str, system_prompt: str, user_input: str, schema: dict | None, max_budget_usd: float,
        runner=subprocess.run, timeout: int = 600) -> PrintResult:
    env = dict(os.environ, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", CLAUDE_CODE_FORK_SUBAGENT="0")
    with tempfile.TemporaryDirectory(prefix="qa-print-") as folder:
        proc = runner(command(model, system_prompt, schema, max_budget_usd), input=user_input, capture_output=True,
                      text=True, cwd=folder, env=env, timeout=timeout)
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        _raise_limit(proc.stdout or "", proc.stderr or "")
        raise HarnessError(f"claude -p returned no JSON (exit {proc.returncode}): {(proc.stderr or '')[-300:]}") from None
    if not data:
        _raise_limit("", proc.stderr or "")
        raise HarnessError(f"claude -p failed (exit {proc.returncode}): {(proc.stderr or '')[-300:]}")
    if data.get("is_error"):
        _raise_limit(str(data.get("result") or ""), proc.stderr or "")
    models = list((data.get("modelUsage") or {}).keys())
    usage = data.get("usage") or {}
    return PrintResult(output=data.get("structured_output"), text=data.get("result") or "",
                       cost_usd=float(data.get("total_cost_usd") or 0.0), model=models[0] if models else model,
                       usage={k: usage.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                           "cache_creation_input_tokens")},
                       is_error=bool(data.get("is_error")), subtype=data.get("subtype") or "",
                       duration_ms=int(data.get("duration_ms") or 0))


def _raise_limit(text: str, stderr: str) -> None:
    combined = f"{text} {stderr}"
    if USAGE_LIMIT.search(combined):
        reset = re.search(r"(resets? [^.\n|]{0,40}|\|\d{10})", combined)
        raise UsageLimitError("subscription usage limit reached" + (f" ({reset.group(1).strip('|')})" if reset else "")
                              + "; finished work is kept, run the job again after the reset")


def append_token_log(root: Path, job: str, result_rows: list[PrintResult], note: str = "") -> None:
    """Add one row per job to docs/token-log.md (project file; created on first use)."""
    from scripts.common import iso
    path = Path(root) / "docs/token-log.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        path.write_text("# Token log\n\nModel jobs outside interactive sessions (enrichment, judge, eval) and weekly "
                        "reviews. Costs are list-price estimates on a subscription. Input tokens = uncached input plus cache "
                        "writes.\n\n"
                        "| Date | Job | Model | Calls | Input tokens | Output tokens | Cache read | Cost USD | Note |\n"
                        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n", encoding="utf-8")
    if not result_rows:
        return
    totals = {k: sum(r.usage.get(k, 0) for r in result_rows) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                                        "cache_creation_input_tokens")}
    totals["input_tokens"] += totals.pop("cache_creation_input_tokens")  # an isolated call writes its prompt to the cache
    cost = sum(r.cost_usd for r in result_rows)
    models = ", ".join(sorted({r.model for r in result_rows}))
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"| {iso()[:16]} | {job} | {models} | {len(result_rows)} | {totals['input_tokens']} | "
                     f"{totals['output_tokens']} | {totals['cache_read_input_tokens']} | {cost:.4f} | {note} |\n")
