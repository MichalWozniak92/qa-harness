import json

import pytest

from scripts import state, usage_report
from scripts.common import read_json


def assistant(msg_id, model, usage, ts="2026-11-26T10:00:00Z"):
    return json.dumps({"type": "assistant", "timestamp": ts, "message": {"id": msg_id, "model": model, "usage": usage}})


def write_transcript(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\nnot json\n", encoding="utf-8")


def test_message_cost_uses_cache_ttl_and_haiku_long_prompt_rates(deployed):
    table = usage_report.prices(deployed)
    usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000,
             "cache_creation_input_tokens": 2_000_000,
             "cache_creation": {"ephemeral_1h_input_tokens": 1_000_000, "ephemeral_5m_input_tokens": 1_000_000}}
    # opus: 4 + 20 + 0.2 + 4*1.25 + 4*2
    assert usage_report.message_cost("claude-opus-5-5", usage, table) == pytest.approx(37.2)
    assert usage_report.message_cost("sonnet", {"output_tokens": 1_000_000}, table) == pytest.approx(10.0)
    short = {"input_tokens": 1000, "output_tokens": 1000}
    long = {"input_tokens": 200_000, "output_tokens": 1000}
    assert usage_report.message_cost("claude-haiku-5-5", short, table) == pytest.approx((1000 * 0.1 + 1000 * 0.5) / 1e6)
    assert usage_report.message_cost("claude-haiku-5-5", long, table) == pytest.approx((200_000 * 0.5 + 1000 * 2.5) / 1e6)
    assert usage_report.message_cost("gpt-x", short, table) is None


def test_collect_per_role_with_subagents_print_runs_and_budget(run_dir, deployed, tmp_path):
    projects = tmp_path / "projects"
    main = projects / "-slug" / "s-main.jsonl"
    usage = {"input_tokens": 10, "output_tokens": 100, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}
    write_transcript(main, [assistant("s0", "<synthetic>", {"input_tokens": 0, "output_tokens": 0}),  # Claude Code's own
                            assistant("m1", "claude-opus-5-5", usage, "2026-11-26T10:00:00Z"),
                            assistant("m1", "claude-opus-5-5", usage, "2026-11-26T10:00:01Z"),  # streamed duplicate
                            *[assistant("m1", "claude-opus-5-5", usage, f"2026-11-26T10:{m:02d}:00Z") for m in (8, 16, 24)],
                            assistant("m2", "claude-unknown", usage, "2026-11-26T10:30:00Z")])
    sub = projects / "-slug" / "s-main" / "subagents" / "agent-a1.jsonl"
    write_transcript(sub, [assistant("x1", "claude-sonnet-5-5", {"input_tokens": 5, "output_tokens": 5})])
    sub.with_suffix(".meta.json").write_text(json.dumps({"agentType": "verifier"}))
    other = projects / "-slug" / "s-pane.jsonl"
    write_transcript(other, [assistant("p1", "claude-sonnet-5-5", {"input_tokens": 1, "output_tokens": 1})])
    state.add_session(run_dir, "superagent", "s-main", "main", root=deployed)
    state.add_session(run_dir, "exec-ios", "s-pane", "pane", str(other), deployed)
    state.add_session(run_dir, "exec-android", "s-missing", "pane", root=deployed)
    (run_dir / "usage-print.jsonl").write_text(json.dumps({"role": "enrichment", "cost_usd": 0.01, "tokens": 500}) + "\n\n")
    report = usage_report.collect(run_dir, deployed, projects)
    roles = report["roles"]
    assert report["source"] == "transcripts"
    # Decision 2026-11-29: tokens count input, cache writes and output; cache reads are reported apart (they were
    # 13M of the first real run's superagent tokens and cost a tenth).
    assert roles["superagent"]["tokens"] == 2 * 110 and roles["superagent"]["cache_read"] == 2 * 1000
    assert roles["superagent"]["unpriced_models"] == ["claude-unknown"]
    assert roles["superagent"]["minutes"] == pytest.approx(30.0, abs=0.1)
    # Minutes are the time the sessions worked on the run, not the time since the run was created.
    assert report["totals"]["minutes"] == pytest.approx(30.0, abs=0.1) and report["totals"]["cache_read"] == 2000
    assert roles["verifier"]["tokens"] == 10 and roles["exec-ios"]["tokens"] == 2 and roles["enrichment"]["tokens"] == 500
    assert "exec-android" not in roles
    report, exceeded = usage_report.budget_check(run_dir, deployed, projects)
    assert exceeded == [] and read_json(run_dir / "usage.json")["run_id"] == run_dir.name
    run = state.load(run_dir, "run.json", deployed)
    assert run["budget"]["usage"]["tokens"] == report["totals"]["tokens"] and run["budget"]["usage"]["source"] == "transcripts"
    text = usage_report.render(report, ["cost_usd"])
    assert "BUDGET EXCEEDED: cost_usd" in text and "unpriced models" in text


def test_a_retest_does_not_count_in_its_parent_and_a_shared_session_is_split_by_time(run_dir, deployed, tmp_path):
    """Step 5 demo: the retest folder and rows name the parent's run ID, so the parent counted every retest session
    (its panes as "superagent"), and one interactive session that worked on both runs counted twice."""
    run = state.load(run_dir, "run.json", deployed)
    run["created_at"] = "2026-12-02T09:00:00Z"
    (run_dir / "run.json").write_text(json.dumps(run))
    child = run_dir.parent / f"retest_{run['run_id']}_20261202T100000Z-0001"
    child.mkdir()
    (child / "run.json").write_text(json.dumps(dict(run, run_id="20261202T100000Z-0001", created_at="2026-12-02T10:00:00Z",
                                                    parent_run_id=run["run_id"])))
    projects = tmp_path / "projects"
    folder = usage_report.project_slug_dir(str(deployed.resolve()), projects)
    one = {"input_tokens": 100, "output_tokens": 0}
    write_transcript(folder / "s-main.jsonl", [
        assistant("a1", "claude-opus-5-5", one, "2026-12-02T09:30:00Z"),
        assistant("a2", "claude-opus-5-5", one, "2026-12-02T10:30:00Z"),
        json.dumps({"type": "user", "timestamp": "2026-12-02T10:31:00Z", "message": {"content": child.name}})])
    write_transcript(folder / "s-retest-pane.jsonl", [
        assistant("b1", "claude-haiku-5-5", one, "2026-12-02T10:40:00Z"),
        json.dumps({"type": "user", "timestamp": "2026-12-02T10:41:00Z", "message": {"content": run["run_id"]}})])
    (child / "pane-sessions.jsonl").write_text(json.dumps({"session_id": "s-retest-pane", "role": "exec-android"}) + "\n")
    parent = usage_report.collect(run_dir, deployed, projects)
    assert parent["roles"]["superagent"]["tokens"] == 100 and "exec-android" not in parent["roles"]
    assert parent["roles"]["superagent"]["sessions"] == ["s-main"]
    retest = usage_report.collect(child, deployed, projects)
    assert retest["roles"]["superagent"]["tokens"] == 100 and retest["roles"]["exec-android"]["tokens"] == 100


def test_time_only_plan_b_and_exceeded_budget(run_dir, deployed, tmp_path):
    report = usage_report.collect(run_dir, deployed, tmp_path / "none")
    assert report["source"] == "time_only" and report["totals"]["tokens"] == 0
    run = read_json(run_dir / "run.json")
    run["budget"]["limits"]["minutes"] = 1
    run["created_at"] = "2026-01-01T00:00:00Z"
    (run_dir / "run.json").write_text(json.dumps(run))
    _, exceeded = usage_report.budget_check(run_dir, deployed, tmp_path / "none")
    assert exceeded == ["minutes"]
    assert usage_report.project_slug_dir("/a/b.c", tmp_path).name == "-a-b-c"


def test_unregistered_superagent_session_is_found_by_its_run_id(run_dir, deployed, tmp_path):
    """Step 2: the first real /qa-ticket run never registered its session, so the budget ran on time only. A main
    session transcript of the harness folder that names the run is counted as the superagent."""
    projects = tmp_path / "projects"
    slug = usage_report.project_slug_dir(str(deployed), projects)
    usage = {"input_tokens": 10, "output_tokens": 100, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}
    mention = json.dumps({"type": "user", "message": {"content": f"python3 qa.py state show runs/task-X/{run_dir.name}"}})
    write_transcript(slug / "s-found.jsonl", [mention, assistant("m1", "claude-opus-5-5", usage)])
    write_transcript(slug / "s-other.jsonl", [assistant("o1", "claude-opus-5-5", usage)])  # another task: not counted
    sub = slug / "s-found" / "subagents" / "agent-r1.jsonl"
    write_transcript(sub, [assistant("r1", "claude-opus-5-5", {"input_tokens": 1, "output_tokens": 1})])
    sub.with_suffix(".meta.json").write_text(json.dumps({"agentType": "requirements"}))
    report = usage_report.collect(run_dir, deployed, projects)
    assert report["source"] == "transcripts" and report["roles"]["superagent"]["tokens"] == 110
    assert report["roles"]["superagent"]["sessions"] == ["s-found"] and report["roles"]["requirements"]["tokens"] == 2
    state.add_session(run_dir, "superagent", "s-found", "main", root=deployed)  # registered and found: counted once
    assert usage_report.collect(run_dir, deployed, projects)["roles"]["superagent"]["tokens"] == 110


def test_idle_pauses_are_not_work():
    from scripts import usage_report
    times = ["2026-11-30T22:05:00Z", "2026-11-30T22:07:00Z", "2026-12-01T07:23:00Z", "2026-12-01T07:24:30Z"]
    intervals = usage_report.work_intervals(times)
    assert intervals == [("2026-11-30T22:05:00Z", "2026-11-30T22:07:00Z"), ("2026-12-01T07:23:00Z", "2026-12-01T07:24:30Z")]
    assert usage_report.active_minutes(intervals) == 3.5
