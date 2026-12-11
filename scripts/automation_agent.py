"""The automation agent's harness side: its own simulator or emulator, its orders, runs, review and fixed-defect proof
(brief sections 4, 8 and 9; rules 39, 57 and 63; gate 17).

- `target <run> --platform ios|android [--commit <sha>]`: the agent's own device, never an executor's phone (rule 39): a
  simulator named in `automation.targets.ios.simulator` (not the iOS executor's) or the AVD `automation.targets.android.avd`,
  booted when needed and remembered for cleanup (gate 12), with the harness build of the commit under test installed
  (`build_sim.py`, `build_apk.py`). Recorded in `automation-target-<platform>.json`.
- `order <run> --case L-x [...] --platform p`: `orders/exec-auto-<platform>-b<n>.md` from accepted candidates, queued in
  run.json as an `exec-auto` batch so herdr prompt, wait-any and the drive see it. The order carries the cases with their
  expected results from the plan and the requirements registry (rules 58 and 63: assertions never come from what the app
  shows), the evidence paths of their PASS in this run, the suite's subflows and the app knowledge of their areas.
- `run`, `validate`, `hierarchy` (the agent's commands): one debug run of a flow on the target; three consecutive green
  runs of a flow for a case (gate 17, `automation-validation/<case>-<platform>.json`); the screen hierarchy for selectors.
- `merge <run> results/exec-auto-<platform>-b<n>.json`: the agent's result (schema `config/automation-result.schema.json`),
  the index rebuilt, runner rows into the ledger, candidates marked implemented.
- `review-order <run> --case L-x [...]`: the diff (`automation-diff.patch`), lint, validation, probe and assertion guard
  results in `orders/automation-reviewer-<n>.md` for the reviewer subagent (fresh context, Sonnet), who writes
  `automation-review.md`.
- `defect-check <run> --case L-x --platform p --fix-commit <sha>` (rule 57): builds the commit before the fix (its parent)
  and the fix commit, runs the flow on each and proves a FAIL in an assertion before and a PASS after; `--unbuildable
  "<reason>"` records why the old version cannot run. The build under test goes back on the target afterwards.
- `restart <run> --platform p` (the agent's command): Maestro lost the target (an emulator dropped off adb, a dead
  driver: `infrastructure: true` in a run): the emulator or simulator the run booted is shut down and booted again, the
  app kept (reinstalled from the cache when missing). A device that was running before the run is the tester's.
- Android target settings: `automation.targets.android.emulator_args` (extra boot flags, e.g. `-memory 4096 -gpu host`;
  nothing is written to the AVD) and `min_free_mb` (free space on /data the install needs; below it the target refuses
  with what the tester can do instead of a failed install).
- `release <run>`: shuts down what the run booted (gate 12).
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from scripts import automation_index, execution_ledger, maestro_run, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic, write_text_atomic

EMULATOR_BOOT_TIMEOUT = 240
EMULATOR_STOP_TIMEOUT = 60
DEFAULT_TARGETS = {"ios": {"simulator": None}, "android": {"avd": None}}
DEFAULT_MIN_FREE_MB = 2048
ORDER_SECTIONS = ["Role", "Cases", "Target", "Suite", "App knowledge", "Commands", "Rules", "Output", "Limits"]


def settings(data: dict) -> dict:
    return dict(data.get("automation") or {})


def target_path(run_dir: Path, platform: str) -> Path:
    return Path(run_dir) / f"automation-target-{platform}.json"


def load_target(run_dir: Path, platform: str) -> dict:
    path = target_path(run_dir, platform)
    if not path.is_file():
        raise HarnessError(f"No automation target for {platform}: python3 qa.py automation target <run> --platform {platform}")
    return read_json(path)


def _app_id(data: dict, platform: str) -> str:
    ids = (data.get("platforms", {}).get(platform) or {}).get("app_ids") or {}
    if not ids:
        raise HarnessError(f"platforms.{platform}.app_ids is empty in the profile")
    return next(iter(ids.values()))


def _commit(run_dir: Path, platform: str, commit: str | None) -> str:
    if commit:
        return commit
    path = Path(run_dir) / "build-provenance.json"
    for name in (platform, "ios", "android"):
        entry = ((read_json(path).get("platforms") or {}) if path.is_file() else {}).get(name) or {}
        if entry.get("commit"):
            return entry["commit"]
    earlier = target_path(run_dir, platform)  # the same run's target before a release (mode automation has no phone build)
    if earlier.is_file() and (read_json(earlier).get("build") or {}).get("commit"):
        return read_json(earlier)["build"]["commit"]
    code = Path(run_dir) / "app-code.json"  # the commit the roles read
    if code.is_file() and read_json(code).get("commit"):
        return read_json(code)["commit"]
    raise HarnessError("The commit under test is unknown: give --commit (the automation mode builds the commit you name)")


def _emulator_binary() -> str:
    import os
    for base in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"), str(Path.home() / "Library/Android/sdk")):
        if base and (Path(base) / "emulator/emulator").is_file():
            return str(Path(base) / "emulator/emulator")
    return "emulator"


def _running_emulator(avd: str, runner) -> str | None:
    from scripts import android
    for device in android.list_devices(runner):
        serial = device.get("serial", "")
        if not serial.startswith("emulator-"):
            continue
        name = android.Adb(serial, runner).run("emu", "avd", "name", check=False) or ""
        if name.splitlines() and name.splitlines()[0].strip() == avd:
            return serial
    return None


def _boot_emulator(avd: str, root: Path, runner, popen, clock=time.monotonic, sleep=time.sleep,
                   extra: list[str] | None = None) -> str:
    from scripts import android
    log = Path(root) / ".cache" / "emulator.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as handle:
        popen([_emulator_binary(), "-avd", avd, "-no-snapshot-save", "-no-boot-anim", "-no-audio", *(extra or [])],
              stdout=handle, stderr=subprocess.STDOUT, start_new_session=True)
    deadline = clock() + EMULATOR_BOOT_TIMEOUT
    while clock() < deadline:
        serial = _running_emulator(avd, runner)
        if serial and (android.Adb(serial, runner).shell("getprop", "sys.boot_completed", check=False) or "").strip() == "1":
            return serial
        sleep(3)
    raise HarnessError(f"The emulator {avd} did not finish booting in {EMULATOR_BOOT_TIMEOUT} s (log: .cache/emulator.log)")


SOFTWARE_GPU = re.compile(r"GPU Renderer=.*SwiftShader")


def _log_offset(root: Path) -> int:
    log = Path(root) / ".cache" / "emulator.log"
    return log.stat().st_size if log.is_file() else 0


def render_warning(root: Path, offset: int) -> str | None:
    """A warning when the emulator booted since `offset` renders in software (SwiftShader): every frame costs CPU, the
    emulator's I/O loop stalls and adb drops it (Maestro: device offline, DeviceServerDiedException)."""
    log = Path(root) / ".cache" / "emulator.log"
    if not log.is_file():
        return None
    with log.open("rb") as handle:
        handle.seek(offset)
        text = handle.read().decode("utf-8", "replace")
    if SOFTWARE_GPU.search(text):
        return ("the emulator renders in software (SwiftShader, .cache/emulator.log): slow, and adb may drop it; the tester "
                "can try automation.targets.android.emulator_args such as -gpu host -memory 4096")
    return None


SWAP_WARNING_SHARE = 0.8


def host_memory_warning(runner=subprocess.run) -> str | None:
    """A warning when the Mac's swap is nearly full: the emulator's memory is then compressed or swapped out, the
    emulator stalls on every page it needs again and adb drops it (the first demo: swap 23.6 of 24.5 GB)."""
    try:
        out = runner(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True, timeout=10).stdout or ""
    except (OSError, subprocess.SubprocessError):
        return None
    sizes = dict(re.findall(r"(total|used) = ([0-9.]+)M", out))
    total, used = float(sizes.get("total", 0)), float(sizes.get("used", 0))
    if total and used / total >= SWAP_WARNING_SHARE:
        return (f"the Mac's swap is {used / 1024:.1f} of {total / 1024:.1f} GB: the emulator or simulator will stall and adb "
                "may drop it; close memory-heavy apps (browser tabs, idle build daemons) before the automation runs")
    return None


def _android_cfg(root: Path) -> dict:
    cfg = dict(DEFAULT_TARGETS, **(settings(profile_mod.load(root)).get("targets") or {}))
    return dict(cfg.get("android") or {})


def _emulator_args(cfg: dict) -> list[str]:
    args = [str(a) for a in cfg.get("emulator_args") or []]
    if any(a in {"-avd", "-wipe-data", "-read-only"} or a.startswith("@") for a in args):
        raise HarnessError("automation.targets.android.emulator_args may not name the AVD or wipe its data")
    return args


def free_data_mb(adb) -> int | None:
    """Free space on the device's /data in MB (`df -k /data`), None when it cannot be read."""
    lines = [l.split() for l in (adb.shell("df", "-k", "/data", check=False) or "").splitlines() if l.strip()]
    for parts in reversed(lines[1:]):
        if len(parts) >= 4 and parts[3].isdigit():
            return int(parts[3]) // 1024
    return None


def _check_space(adb, avd: str, cfg: dict) -> None:
    wanted = int(cfg.get("min_free_mb") or DEFAULT_MIN_FREE_MB)
    free = free_data_mb(adb)
    if free is not None and free < wanted:
        raise HarnessError(f"The emulator {avd} has {free} MB free on /data; the install needs at least {wanted} MB "
                           "(automation.targets.android.min_free_mb). The tester wipes its data or enlarges the data "
                           "partition in Android Studio's Device Manager, then the target runs again.")


def target(run_dir: Path, platform: str, root: Path = ROOT, commit: str | None = None, runner=subprocess.run,
           popen=subprocess.Popen, install: bool = True) -> dict:
    """Reserve, boot and install the agent's own device (rule 39: never an executor's phone)."""
    from scripts import build_apk, build_sim, devices, ios, state
    run_dir, root = Path(run_dir).resolve(), Path(root)
    data = profile_mod.load(root)
    cfg = dict(DEFAULT_TARGETS, **(settings(data).get("targets") or {}))
    if platform not in {"ios", "android"}:
        raise HarnessError("The automation agent works on ios (simulator) or android (emulator)")
    run = state.load(run_dir, "run.json", root)
    app_id = _app_id(data, platform)
    sha = _commit(run_dir, platform, commit) if install else None
    if platform == "ios":
        wanted = (cfg.get("ios") or {}).get("simulator")
        executor_sim = None
        if devices.session_path(run_dir, "ios").is_file():
            executor_sim = (devices.load_session(run_dir, "ios", root).get("simulator") or {}).get("udid")
        sims = [s for s in ios.list_simulators(runner) if s["udid"] != executor_sim]
        sim = ios.pick_simulator(sims, wanted)
        if sim is None:
            raise HarnessError("No simulator for the automation agent other than the iOS executor's; set "
                               "automation.targets.ios.simulator in the profile or create one in Xcode")
        booted = sim["state"] != "Booted"
        if booted:
            ios.sim_boot(runner, sim["udid"])
        state.lock_resource(run_dir, f"device:{sim['ref']}", "simulator", "exec-auto", root)
        record = {"platform": "ios", "kind": "simulator", "udid": sim["udid"], "name": sim["name"], "ref": sim["ref"],
                  "booted_by_run": booted, "app_id": app_id}
        if install:
            built = build_sim.build(root, run_dir, sha, runner)
            ios.sim_install(runner, sim["udid"], root / ".cache/builds" / built["commit"] / (built.get("scheme") or "app") / built["app"])
            record["build"] = {"commit": built["commit"], "version": built.get("version"), "build_number": built.get("build_number")}
    elif platform == "android":
        from scripts import android
        avd = (cfg.get("android") or {}).get("avd")
        if not avd:
            raise HarnessError("automation.targets.android.avd is not set in the profile (e.g. an AVD from emulator -list-avds)")
        serial = _running_emulator(avd, runner)
        booted = serial is None
        offset = _log_offset(root)
        if booted:
            serial = _boot_emulator(avd, root, runner, popen, extra=_emulator_args(cfg.get("android") or {}))
        state.lock_resource(run_dir, f"device:{android.device_ref(serial)}", "emulator", "exec-auto", root)
        record = {"platform": "android", "kind": "emulator", "udid": serial, "name": avd, "ref": android.device_ref(serial),
                  "booted_by_run": booted, "app_id": app_id}
        warning = render_warning(root, offset) if booted else None
        if warning:
            record["warnings"] = [warning]
        if install:
            try:
                _check_space(android.Adb(serial, runner), avd, cfg.get("android") or {})
            except HarnessError:
                if booted:
                    android.Adb(serial, runner).run("emu", "kill", check=False)
                state.unlock_resource(run_dir, f"device:{record['ref']}", root)
                raise
            built = build_apk.build(root, run_dir, sha, runner)
            android.Adb(serial, runner).run("install", "-r", str(build_apk.apk_path(root, built)), timeout=600)
            record["build"] = {"commit": built["commit"], "version": None, "build_number": None}
            info = android.build_info(android.Adb(serial, runner), app_id)
            record["build"].update(version=info.get("version_name"), build_number=info.get("version_code"))
    else:
        raise HarnessError("The automation agent works on ios (simulator) or android (emulator)")
    memory = host_memory_warning(runner)
    if memory:
        record["warnings"] = list(record.get("warnings") or []) + [memory]
    record.update(run_id=run["run_id"], reserved_at=iso())
    write_json_atomic(target_path(run_dir, platform), record)
    return record


def release(run_dir: Path, root: Path = ROOT, runner=subprocess.run) -> list[str]:
    """Shut down the simulators and emulators the run booted for the automation agent (gate 12)."""
    from scripts import android, ios, state
    done = []
    for platform in ("ios", "android"):
        path = target_path(run_dir, platform)
        if not path.is_file():
            continue
        record = read_json(path)
        if record.get("released_at"):
            continue
        if record.get("booted_by_run"):
            if platform == "ios":
                ios.sim_shutdown(runner, record["udid"])
            else:
                android.Adb(record["udid"], runner).run("emu", "kill", check=False)
            done.append(f"{platform} {record['kind']} {record['name']} shut down")
        else:
            done.append(f"{platform} {record['kind']} {record['name']} left running (it was running before the run)")
        state.unlock_resource(run_dir, f"device:{record['ref']}", root)
        record["released_at"] = iso()
        write_json_atomic(path, record)
    return done


def restart(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run, popen=subprocess.Popen,
            clock=time.monotonic, sleep=time.sleep) -> dict:
    """The agent's own target again after Maestro lost it (infrastructure, not a result): what the run booted is shut
    down and booted again; the app stays (a cold boot keeps the data partition) or comes back from the build cache."""
    from scripts import android, build_apk, ios, state
    run_dir, root = Path(run_dir).resolve(), Path(root)
    record = load_target(run_dir, platform)
    if record.get("released_at"):
        raise HarnessError(f"The automation target is released: python3 qa.py automation target <run> --platform {platform}")
    if not record.get("booted_by_run"):
        raise HarnessError(f"The {record['kind']} {record['name']} was running before the run: the harness restarts only what "
                           "it booted; report the target as lost in your result (the tester decides)")
    if platform == "ios":
        ios.sim_shutdown(runner, record["udid"])
        ios.sim_boot(runner, record["udid"])
    else:
        cfg = _android_cfg(root)
        android.Adb(record["udid"], runner).run("emu", "kill", check=False)
        deadline = clock() + EMULATOR_STOP_TIMEOUT
        while _running_emulator(record["name"], runner):
            if clock() > deadline:
                raise HarnessError(f"The emulator {record['name']} did not stop in {EMULATOR_STOP_TIMEOUT} s: report the "
                                   "target as lost in your result (the tester closes the emulator)")
            sleep(2)
        offset = _log_offset(root)
        serial = _boot_emulator(record["name"], root, runner, popen, clock, sleep, extra=_emulator_args(cfg))
        warning = render_warning(root, offset)
        record["warnings"] = [warning] if warning else []
        if serial != record["udid"]:
            state.unlock_resource(run_dir, f"device:{record['ref']}", root)
            record.update(udid=serial, ref=android.device_ref(serial))
            state.lock_resource(run_dir, f"device:{record['ref']}", "emulator", "exec-auto", root)
        adb = android.Adb(serial, runner)
        if not (adb.shell("pm", "path", record["app_id"], check=False) or "").strip() and (record.get("build") or {}).get("commit"):
            built = build_apk.build(root, run_dir, record["build"]["commit"], runner)
            adb.run("install", "-r", str(build_apk.apk_path(root, built)), timeout=600)
    record.update(restarts=int(record.get("restarts") or 0) + 1, restarted_at=iso())
    write_json_atomic(target_path(run_dir, platform), record)
    return {"platform": platform, "target": f"{record['kind']} {record['name']}", "udid": record["udid"],
            "restarts": record["restarts"], "warnings": record.get("warnings") or [],
            "next": "run the flow again; a second loss: report the cases blocked"}


def open_targets(run_dir: Path) -> list[str]:
    """Gate 12: automation targets the run booted and has not released."""
    out = []
    for platform in ("ios", "android"):
        path = target_path(run_dir, platform)
        if path.is_file():
            record = read_json(path)
            if record.get("booted_by_run") and not record.get("released_at"):
                out.append(f"automation {record['kind']} {record['name']} ({platform}) is still running: python3 qa.py "
                           "automation release <run>")
    return out


# --- runs ---------------------------------------------------------------------------------------------

def _flow_path(root: Path, flow: str) -> Path:
    path = (Path(root) / flow).resolve()
    suite = (Path(root) / automation_index.SUITE).resolve()
    if not path.is_relative_to(suite) or path.suffix not in {".yaml", ".yml"} or not path.is_file():
        raise HarnessError(f"{flow} is not a flow file under {automation_index.SUITE}/")
    return path


def run_flow(run_dir: Path, flow: Path, platform: str, label: str, root: Path = ROOT, env: dict | None = None,
             runner=subprocess.run, timeout: int = 900, config: Path | None = None) -> dict:
    """One run of a flow on the agent's target; JUnit and debug output under automation-runs/. A flow whose case signs
    in with a test account that has a stored password gets it in its environment, never in the flow (0.7.6)."""
    record = load_target(run_dir, platform)
    stamp = time.strftime("%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    folder = Path(run_dir) / "automation-runs" / f"{Path(flow).stem}-{platform}-{label}-{stamp}"
    junit, debug = folder / "junit.xml", folder / "debug"
    folder.mkdir(parents=True, exist_ok=True)
    variables = {"APP_ID": record["app_id"], **(env or {})}
    config = config if config is not None else Path(root) / automation_index.SUITE / "config.yaml"
    secrets_env = maestro_run.account_secrets(root, maestro_run.flow_account(run_dir, Path(flow), platform))
    outcome = maestro_run.execute(runner, maestro_run.maestro_argv(record["udid"], Path(flow), junit, debug, variables, config),
                                  junit, debug, timeout, flow=Path(flow), secrets_env=secrets_env, root=root)
    outcome.update(junit=junit.relative_to(run_dir).as_posix(), debug_output=debug.relative_to(run_dir).as_posix(),
                   target=record["kind"], build=record.get("build"))
    if outcome.get("infrastructure"):
        outcome["next"] = (f"{maestro_run.INFRASTRUCTURE_NOTE.split(':')[0]}: python3 qa.py automation restart <run> --platform "
                           f"{platform} (once), then the same command again")
    write_json_atomic(folder / "result.json", outcome)
    return outcome


def _build_label(record: dict) -> str:
    build = record.get("build") or {}
    return f"{build.get('version')} ({build.get('build_number')})" if build.get("version") else f"harness {str(build.get('commit'))[:12]}"


def validate(run_dir: Path, case_id: str, platform: str, root: Path = ROOT, runs: int | None = None,
             runner=subprocess.run) -> dict:
    """Gate 17: consecutive green runs of the case's current flow on the agent's target (no re-run: a failure ends the
    validation, a flaky flow is not ready for review)."""
    run_dir, root = Path(run_dir).resolve(), Path(root)
    automation_index.build(root)  # the flow the agent just wrote
    entry = automation_index.lookup(root, case_id)
    if entry is None:
        raise HarnessError(f"No flow declares '# qa-case: {case_id}' under {automation_index.SUITE}/")
    if platform not in entry["platforms"]:
        raise HarnessError(f"The flow of {case_id} does not list {platform} in '# qa-platforms:'")
    runs = runs or int(settings(profile_mod.load(root)).get("validation_runs", 3))
    record = load_target(run_dir, platform)
    results, green, lost = [], 0, False
    for number in range(1, runs + 1):
        outcome = run_flow(run_dir, root / entry["path"], platform, f"validate{number}", root, runner=runner)
        results.append({k: outcome.get(k) for k in ("passed", "started", "ended", "junit", "failure")})
        if outcome.get("infrastructure"):  # no result of the flow: no runner row, the validation starts again
            lost = True
            break
        maestro_run.log_runner_row(run_dir, execution_ledger.runner_row(
            case_id, platform, record["run_id"], _build_label(record), "PASS" if outcome["passed"] else "FAIL", False,
            "validation", record["kind"], entry["path"], entry.get("sha256"), outcome["junit"],
            maestro_run.seconds_between(outcome["started"], outcome["ended"])))
        if not outcome["passed"]:
            break
        green += 1
    data = {"schema_version": 1, "case": case_id, "platform": platform, "flow": entry["path"], "flow_sha": entry.get("sha256"),
            "target": record["kind"], "build": record.get("build"), "runs": results, "consecutive_green": green,
            "passed": green >= runs and not lost, "infrastructure": lost, "checked_at": iso()}
    if lost:
        data["next"] = f"Maestro lost the target: python3 qa.py automation restart <run> --platform {platform}, then validate again"
    path = Path(run_dir) / "automation-validation" / f"{case_id}-{platform}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, data)
    return dict(data, path=path.relative_to(run_dir).as_posix())


def hierarchy(run_dir: Path, platform: str, root: Path = ROOT, runner=subprocess.run) -> dict:
    """The screen hierarchy of the agent's target (ids, accessibility texts) for selectors; the file stays on disk."""
    record = load_target(run_dir, platform)
    proc = runner([maestro_run.MAESTRO, "--udid", record["udid"], "hierarchy"], capture_output=True, text=True, timeout=120)
    text = proc.stdout or ""
    start = text.find("{")
    if proc.returncode != 0 or start < 0:
        detail = (proc.stderr or text)
        lost = maestro_run.INFRASTRUCTURE.search(detail)
        raise HarnessError(f"maestro hierarchy failed: {detail[-300:]}" + (
            f"\nMaestro lost the target ({lost.group(0)}): python3 qa.py automation restart <run> --platform {platform}, "
            "then hierarchy again" if lost else ""))
    tree = json.loads(text[start:])
    found = []

    def walk(node):
        attrs = node.get("attributes") or {}
        ident = attrs.get("resource-id") or attrs.get("identifier") or ""
        label = attrs.get("accessibilityText") or attrs.get("text") or ""
        if ident or label:
            found.append({"id": ident, "text": label[:120], "bounds": attrs.get("bounds")})
        for child in node.get("children") or []:
            walk(child)

    walk(tree)
    path = Path(run_dir) / "automation-runs" / f"hierarchy-{platform}-{time.strftime('%H%M%S')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, {"elements": found})
    return {"path": path.relative_to(run_dir).as_posix(), "elements": len(found),
            "with_id": sum(1 for e in found if e["id"]), "sample": found[:40]}


# --- orders and results ---------------------------------------------------------------------------------

def _evidence(run_dir: Path, case_id: str, platform: str) -> list[str]:
    path = Path(run_dir) / "run-results.json"
    if not path.is_file():
        return []
    for row in read_json(path).get("scenarios", []):
        if row["id"] == case_id and row.get("status") == "PASS":
            return [e if isinstance(e, str) else e.get("path", "") for e in row.get("evidence") or []][:8]
    return []


def _subflows(root: Path) -> list[str]:
    folder = Path(root) / automation_index.SUITE / "subflows"
    out = []
    for path in sorted(folder.glob("*.y*ml")) if folder.is_dir() else []:
        first = next((l[1:].strip() for l in path.read_text(encoding="utf-8").splitlines() if l.startswith("#")), "")
        out.append(f"`{path.relative_to(root).as_posix()}`: {first[:160]}")
    return out


def _case_record(root: Path, run_dir: Path, case_id: str) -> dict:
    from scripts import requirements_registry, testcase_files
    plan = read_json(Path(run_dir) / "plan.json")
    case = next((c for c in plan.get("cases", []) if c["id"] == case_id), None) or testcase_files.load_all(root).get(case_id)
    if case is None:
        raise HarnessError(f"{case_id} is neither in this run's plan nor in testcases/")
    registry = requirements_registry.all_requirements(root)
    basis = re.findall(r"\b[A-Z][A-Z0-9_]*-[1-9][0-9]*-AC[1-9][0-9]*\b|\b[A-Z0-9][A-Z0-9_-]*-R[1-9][0-9]*\b", case.get("basis") or "")
    return dict(case, id=case_id, requirements=[{"id": r, "status": (registry.get(r) or {}).get("status"),
                                                 "text": (registry.get(r) or {}).get("text")} for r in basis])


def order(run_dir: Path, cases: list[str], platform: str, root: Path = ROOT, fix_commit: str | None = None) -> dict:
    """orders/exec-auto-<platform>-b<n>.md, queued as an exec-auto batch (herdr prompt and wait-any use it)."""
    from scripts import app_knowledge, automation_candidates, state
    run_dir, root = Path(run_dir).resolve(), Path(root)
    run = state.load(run_dir, "run.json", root)
    accepted = {c["id"]: c for c in automation_candidates.accepted(run_dir)}
    missing = [c for c in cases if c not in accepted]
    if missing:
        raise HarnessError(f"Not accepted automation candidates of this run: {', '.join(missing)} (python3 qa.py automation "
                           "decide <run> <case> accepted --by <tester> after the tester's word)")
    record = load_target(run_dir, platform)
    batches = run.get("batches", [])
    number = 1 + max([b["number"] for b in batches if b["platform"] == platform] or [0])
    batch_id, stem = f"{platform}-b{number}", f"orders/exec-auto-{platform}-b{number}"
    result_path = f"results/exec-auto-{platform}-b{number}.json"
    limits = dict((settings(profile_mod.load(root)).get("order_limits") or {"minutes": 60, "tool_calls": 250}))
    items = [_case_record(root, run_dir, c) for c in cases]
    areas = app_knowledge.areas_for_suites(sorted({i.get("suite", "") for i in items}), root)
    knowledge = app_knowledge.entries_for(root, areas, platform, app_knowledge.ORDER_LIMIT)
    lines = [f"# Order {batch_id} (exec-auto)", "",
             "## Role", "",
             "You are the automation agent. Read `.claude/skills/qa-automation/SKILL.md` first. Write Maestro flows for the",
             "cases below in the project suite, validate them on your own target and write the result file. Nothing else.", "",
             "## Cases", ""]
    for item in items:
        candidate = accepted[item["id"]]
        lines += [f"### {item['id']}: {item.get('title')}", "",
                  f"- Why automated: {candidate['reason']}; level {candidate.get('level', 'ui')}",
                  f"- Automation now: {candidate.get('current_automation', 'none')}",
                  f"- Setup: {item.get('setup') or '-'}", f"- Preconditions: {item.get('preconditions') or '-'}",
                  f"- Data: {item.get('data') or '-'}", "- Steps:"]
        lines += [f"  {n}. {s}" for n, s in enumerate(item.get("steps") or [], 1)]
        lines += [f"- Expected result (the only source of assertions, rules 58 and 63): {item.get('expected')}"]
        lines += [f"- Requirement {r['id']} ({r['status']}): {r['text']}" for r in item["requirements"]]
        if item.get("execution_notes"):
            lines += [f"- Execution notes (Planner; facts for the way there, never for assertions): {item['execution_notes']}"]
        if candidate.get("fixed_defect"):
            key = candidate["fixed_defect"]["key"]
            header = f"# qa-fixed-defect: {key}" + (f" fix={fix_commit}" if fix_commit else "")
            lines += [f"- Fixed defect {key}: add '{header}'; the flow must fail in its assertion on the build before the fix, "
                      "the superagent runs that before-and-after check (rule 57)"]
        evidence = _evidence(run_dir, item["id"], platform)
        lines += [f"- Evidence of this run's PASS (trees and screenshots for selectors): {', '.join(evidence) or 'none'}", ""]
    build = record.get("build") or {}
    notes = [n for n in run.get("tester_notes") or [] if n.get("platform") in (None, platform)]
    lines += ["## Target", "",
              f"- Platform {platform}, {record['kind']} {record['name']} (your own device; never an executor's phone, rule 39)",
              f"- App ID {record['app_id']}, harness build of {str(build.get('commit'))[:12]} ({build.get('version')} "
              f"({build.get('build_number')}))",
              "- The target is yours alone: a flow may clear the app data (`launchApp` with `clearState: true`) for a "
              "deterministic start state (consent, onboarding, guest); the index marks such a flow and it never runs on the "
              "shared phones (the executors run those cases as the agent)."]
    lines += [f"- Tester's note ({n.get('at', '')[:10]}): {n['text']}" for n in notes[-5:]]
    lines += ["", "## Suite", "", f"Suite root `{automation_index.SUITE}/` (flows under `flows/<feature>/`, screen objects under "
              "`subflows/`). Existing subflows (reuse them):", ""]
    lines += [f"- {s}" for s in _subflows(root)] or ["- none yet"]
    lines += ["", "## App knowledge", ""]
    lines += [f"- {k['id']} [{k['area']}, {k['kind']}]: {k['text']}" for k in knowledge] or ["- none for these areas"]
    run_ref = run_dir.relative_to(root).as_posix() if run_dir.is_relative_to(root) else str(run_dir)
    lines += ["", "## Commands", "",
              f"- `python3 qa.py automation hierarchy {run_ref} --platform {platform}` (ids and texts on screen now)",
              f"- `python3 qa.py automation run {run_ref} --flow <path> --platform {platform}` (one debug run)",
              f"- `python3 qa.py automation lint <paths>` (gate 17 validators; fix every error)",
              f"- `python3 qa.py automation validate {run_ref} --case <id> --platform {platform}` (three consecutive green runs)",
              f"- `python3 qa.py automation restart {run_ref} --platform {platform}` (only when a command printed "
              "`infrastructure: true`, Maestro lost the target: once, then the same command again; a second loss: the cases "
              "are blocked with the failing run's path)",
              f"- `python3 qa.py image prep {run_ref} <screenshot>` (a screenshot reaches you only shrunk, from prepped/)",
              "- Each `python3 qa.py` command alone in its Bash call (no cd, &&, ;, pipes or redirects); files with Write, "
              "never a heredoc. Drafts live where the final flow will (`flows/<feature>/`), never outside "
              f"`{automation_index.SUITE}/`.",
              "- agent-device only with the session the harness names for your target; no other device commands", "",
              "## Rules", "",
              "- Write only under `automation/` and your result file. Never edit test cases, the plan or the registry.",
              "- Assertions come from the expected result and the requirement above, never from what the app shows; when the "
              "app differs, keep the assertion and report the case as `blocked` with `fail_candidate: true` (rules 58, 63).",
              "- Selectors: id first, then the accessibility label, then structure relative to an element with an id, visible "
              "text last; each element without an id goes into a `# qa-selector-gap:` line with path:line@commit and symbol.",
              "- No fixed pauses, no conditional logic beyond a platform branch, secrets and account identifiers only from "
              "environment variables, AAA comments (`# Assert` right before the final assertions: gate 17 needs it), one "
              "goal per flow, setup in subflows.",
              "- Header lines: `# qa-case:`, `# qa-automation: full`, `# qa-platforms:`, `# qa-mutation:` (the Proxyman rule "
              "that must break the assertion) or `# qa-mutation-none: <reason>`; Maestro tags with a suite (regression, "
              "suite-pr, suite-nightly, suite-rc).", "",
              "## Output", "",
              f"- Result: `{run_ref}/{result_path}` (config/automation-result.schema.json): per case `id`, `status` (implemented, blocked, "
              "returned), `flow`, `platforms`, `validation` (paths), `selector_gaps`, `notes`; plus `carry_over` and `usage`.", "",
              "## Limits", "",
              f"- {limits.get('minutes', 60)} minutes, {limits.get('tool_calls', 250)} tool calls; at the limit finish the "
              "current flow, write the result with the rest returned.", ""]
    from scripts import account_mask
    text, _ = account_mask.mask_text("\n".join(lines), account_mask.load(root))  # aliases only (rule 9)
    problems = check_order(text)
    if problems:
        raise HarnessError("Automation order failed its check:\n  " + "\n  ".join(problems))
    write_text_atomic(run_dir / f"{stem}.md", text)
    write_json_atomic(run_dir / f"{stem}.json", {"schema_version": 1, "run_id": run["run_id"], "batch_id": batch_id,
                                                  "platform": platform, "cases": cases, "result_path": result_path,
                                                  "limits": limits, "target": record})
    batch = {"id": batch_id, "platform": platform, "number": number, "executor": "exec-auto", "cases": cases,
             "status": "ordered", "order": f"{stem}.md", "result": result_path, "started_at": None, "finished_at": None,
             "attempts": 0, "limits": {k: v for k, v in limits.items() if k in {"minutes", "tool_calls", "cost_usd"}}}
    state.set_batches(run_dir, list(batches) + [batch], root)
    return {"order": f"{stem}.md", "batch": batch_id, "result": result_path, "cases": cases}


CONVERSATION = re.compile(r"\b(as (we|I) (discussed|agreed)|our conversation|the chat|transcript)\b", re.I)


def check_order(text: str) -> list[str]:
    problems = [f"section '## {s}' is missing" for s in ORDER_SECTIONS if f"\n## {s}\n" not in "\n" + text]
    if CONVERSATION.search(text):
        problems.append("the order quotes the conversation (rule 54)")
    from scripts.automation_lint import JWT
    if JWT.search(text) or re.search(r"\bBearer\s+[A-Za-z0-9._-]{20,}", text):
        problems.append("the order holds a token")
    return problems


def merge(run_dir: Path, result_path: str, root: Path = ROOT) -> dict:
    from scripts import automation_candidates, state
    from scripts.jsonschema_lite import validate as schema_validate
    run_dir, root = Path(run_dir).resolve(), Path(root)
    path = (run_dir / result_path).resolve()
    if not path.is_relative_to(run_dir / "results") or not path.is_file():
        raise HarnessError(f"{result_path} is not a result file in results/")
    result = read_json(path)
    errors = schema_validate(result, read_json(root / "config/automation-result.schema.json"))
    if errors:
        raise HarnessError("automation result is invalid: " + "; ".join(errors[:5]))
    run = state.load(run_dir, "run.json", root)
    batch = next((b for b in run.get("batches", []) if b.get("result") == result_path), None)
    if batch is None or batch["executor"] != "exec-auto":
        raise HarnessError(f"{result_path} is not the result of an exec-auto batch of this run")
    index = automation_index.build(root)
    rows = []
    log = run_dir / "automation-runs.jsonl"
    if log.is_file():
        rows = [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines() if l.strip()]
    appended = execution_ledger.append(root, rows)
    automation_index.refresh_quarantine(root)
    implemented = []
    for item in result["cases"]:
        if item["status"] == "implemented":
            if item["id"] not in index["entries"]:
                raise HarnessError(f"{item['id']} is reported implemented but no flow declares it")
            automation_candidates.mark(run_dir, item["id"], implemented=iso(), flow=index["entries"][item["id"]]["path"])
            implemented.append(item["id"])
    state.update_batch(run_dir, batch["id"], {"status": "done" if not result.get("returned") else "interrupted",
                                              "finished_at": iso()}, root)
    return {"implemented": implemented, "blocked": [i["id"] for i in result["cases"] if i["status"] == "blocked"],
            "returned": [i["id"] for i in result["cases"] if i["status"] == "returned"], "ledger_rows": appended,
            "fail_candidates": [i["id"] for i in result["cases"] if i.get("fail_candidate")]}


# --- review ----------------------------------------------------------------------------------------------

def _git(root: Path, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)


def write_diff(run_dir: Path, root: Path = ROOT) -> Path:
    """The automation diff for the reviewer: tracked changes and new files under automation/ (no model reads the repo)."""
    root = Path(root)
    text = _git(root, "diff", "HEAD", "--", "automation").stdout
    untracked = [l for l in _git(root, "ls-files", "--others", "--exclude-standard", "--", "automation").stdout.splitlines() if l]
    for name in untracked:
        text += _git(root, "diff", "--no-index", "--", "/dev/null", name).stdout
    path = Path(run_dir) / "automation-diff.patch"
    write_text_atomic(path, text)
    return path


def review_order(run_dir: Path, cases: list[str], root: Path = ROOT) -> dict:
    from scripts import assertion_guard, automation_lint
    run_dir, root = Path(run_dir).resolve(), Path(root)
    diff = write_diff(run_dir, root)
    entries = automation_index.load(root, missing_ok=True).get("entries") or {}
    files = sorted({p for c in cases if c in entries for p in [entries[c]["path"]] + list(entries[c].get("prefix") or [])})
    web_tests = [t for t in (automation_lint._run_web_test(run_dir, c) for c in cases) if t is not None]  # build step 7
    files += [str(t) for t in web_tests]
    report = automation_lint.lint(root, files, syntax=False)
    write_json_atomic(run_dir / "automation-lint.json", report)
    guard_diff = _git(root, "diff", "--unified=0", "HEAD", "--", "testcases", "automation", "requirements").stdout
    guard = assertion_guard.findings(guard_diff, lambda p: (root / p).read_text(encoding="utf-8") if (root / p).is_file() else "",
                                     assertion_guard._case_basis(root))
    write_json_atomic(run_dir / "automation-guard.json", guard)
    existing = sorted(int(m.group(1)) for p in (run_dir / "orders").glob("automation-reviewer-*.md")
                      if (m := re.fullmatch(r"automation-reviewer-(\d+)\.md", p.name)))
    number = (existing[-1] if existing else 0) + 1
    def rel(p: Path) -> str:
        return p.relative_to(run_dir).as_posix()
    inputs = [rel(diff), "automation-lint.json", "automation-guard.json"] + [rel(t) for t in web_tests]
    for case in cases:
        inputs += [rel(p) for p in sorted((run_dir / "automation-validation").glob(f"{case}-*.json"))]
        inputs += [rel(p) for p in sorted((run_dir / "automation-probes").glob(f"{case}-*.json"))]
        if (run_dir / f"fixed-defect-{case}.json").is_file():
            inputs.append(f"fixed-defect-{case}.json")
    approvals = run_dir / "automation-approvals.json"
    approved = sorted(set(cases) & set(read_json(approvals))) if approvals.is_file() else []
    if approved:  # the guard still says needs_decision; the tester decided it (rule 63; first project, 2026-12-05)
        inputs.append("automation-approvals.json")
    expected = []
    for case in cases:
        record = _case_record(root, run_dir, case)
        expected.append(f"- {case}: {record.get('title')}. Expected result: {record.get('expected')}")
    lines = [f"# Automation review {number}", "",
             "Your procedure: `.claude/skills/qa-automation-review/SKILL.md`. Read only the files below (fresh context: no "
             "transcript of the author).", "", "## Cases", "", *expected, "", "## Inputs", "",
             *[f"- `{p}`" for p in inputs], "",
             *([(f"An assertion change the guard marks `needs_decision` for {', '.join(approved)} was decided by the "
                 "tester (`automation-approvals.json`, rule 63): not a finding."), ""] if approved else []),
             "## Output", "",
             "- `automation-review.md` in the run folder: at most 15 lines, the cases reviewed, findings (correctness, "
             "flakiness risk, rule violations; no cosmetics) and a last line `Verdict: approve` or `Verdict: changes`.", ""]
    path = run_dir / "orders" / f"automation-reviewer-{number}.md"
    write_text_atomic(path, "\n".join(lines))
    return {"order": rel(path), "inputs": inputs, "lint_errors": len(report["errors"]),
            "guard": [{"file": g["file"], "verdict": g["verdict"]} for g in guard]}


# --- fixed defect (rule 57) -------------------------------------------------------------------------------

def _install(root: Path, run_dir: Path, platform: str, commit: str, runner) -> dict:
    from scripts import android, build_apk, build_sim, ios
    record = load_target(run_dir, platform)
    if platform == "ios":
        built = build_sim.build(root, run_dir, commit, runner)
        ios.sim_install(runner, record["udid"], root / ".cache/builds" / built["commit"] / (built.get("scheme") or "app") / built["app"])
    else:
        built = build_apk.build(root, run_dir, commit, runner)
        adb, apk = android.Adb(record["udid"], runner), str(build_apk.apk_path(root, built))
        try:  # -d: the fix's parent may carry a lower versionCode than the build under test
            adb.run("install", "-r", "-d", apk, timeout=600)
        except HarnessError as exc:
            if "DOWNGRADE" not in str(exc) and "UPDATE_INCOMPATIBLE" not in str(exc):
                raise
            adb.run("uninstall", record["app_id"], check=False)  # the agent's own target: its app data may go
            adb.run("install", apk, timeout=600)
    return built


def defect_check(run_dir: Path, case_id: str, platform: str, fix_commit: str | None = None, root: Path = ROOT,
                 unbuildable: str | None = None, runner=subprocess.run) -> dict:
    from scripts import build_sim
    run_dir, root = Path(run_dir).resolve(), Path(root)
    entry = automation_index.lookup(root, case_id)
    if entry is None:
        raise HarnessError(f"{case_id} has no flow yet")
    path = run_dir / f"fixed-defect-{case_id}.json"
    if unbuildable:
        data = {"schema_version": 1, "case": case_id, "platform": platform, "verdict": "unbuildable", "detail": unbuildable,
                "checked_at": iso()}
        write_json_atomic(path, data)
        return data
    fix = fix_commit or (entry.get("fixed_defect") or {}).get("fix_commit")
    if not fix:
        raise HarnessError("Give --fix-commit <sha> (the linked PR's merge commit) or '# qa-fixed-defect: KEY fix=<sha>'")
    repo = build_sim.app_repo(root)
    fix = build_sim._git(runner, repo, "rev-parse", "--verify", f"{fix}^{{commit}}")
    before = build_sim._git(runner, repo, "rev-parse", "--verify", f"{fix}^")
    record = load_target(run_dir, platform)
    under_test = (record.get("build") or {}).get("commit")
    outcomes = {}
    try:
        for label, commit in (("before", before), ("after", fix)):
            _install(root, run_dir, platform, commit, runner)
            outcome = run_flow(run_dir, root / entry["path"], platform, f"defect-{label}", root, runner=runner)
            outcomes[label] = {"commit": commit, "passed": outcome["passed"], "junit": outcome["junit"],
                               "failure": outcome.get("failure")}
    finally:
        if under_test:
            _install(root, run_dir, platform, under_test, runner)  # the build under test goes back on the target
    before_failure = outcomes.get("before", {}).get("failure") or {}
    lost = [label for label, o in outcomes.items() if (o.get("failure") or {}).get("infrastructure")]
    final = before_failure.get("in_final_assertion")
    proven = (not outcomes["before"]["passed"] and bool(before_failure.get("in_assertion")) and final is not False
              and outcomes["after"]["passed"])
    if lost:
        detail = (f"Maestro lost the target during the {' and '.join(lost)} run (infrastructure, no result): python3 qa.py "
                  f"automation restart <run> --platform {platform}, then check again")
    elif proven:
        detail = f"FAIL in an assertion before the fix ({before_failure.get('command') or before_failure.get('message')}), PASS after"
    elif outcomes["before"]["passed"]:
        detail = "the flow passes on the build before the fix: it does not detect the defect"
    elif final is False:
        detail = (f"the build before the fix failed before the flow's '# Assert' section ({before_failure.get('command')}: "
                  f"{before_failure.get('message')}): the flow does not reach its final assertion on that build")
    elif not before_failure.get("in_assertion"):
        detail = f"the build before the fix failed outside an assertion: {before_failure.get('message') or before_failure.get('command')}"
    else:
        detail = "the flow fails on the fix commit too"
    data = {"schema_version": 1, "case": case_id, "platform": platform, "flow": entry["path"], "flow_sha": entry.get("sha256"),
            "fix_commit": fix, "before_commit": before, "runs": outcomes, "verdict": "proven" if proven else "not_proven",
            "detail": detail, "checked_at": iso()}
    write_json_atomic(path, data)
    return data
