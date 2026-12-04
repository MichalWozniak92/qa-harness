"""build_sim.py: the iOS simulator build of the commit under test, built by the harness (brief section 8, rule 12, gate 2).

A simulator does not run TestFlight or Firebase builds, so the harness builds the app itself from the application
repository, without touching its working copy:

1. The commit comes from `build-provenance.json` (platform ios, or `--commit`). Without a known commit the iOS automation
   result is context, not evidence (rules 5 and 12), and the agent runs those cases on the physical iPhone.
2. A detached worktree of that commit in `.cache/worktrees/<commit>` (ignored, readable by roles).
3. Ignored environment files the build needs (`simulator_build.env_files`): the tester's file from the application's
   working copy when it exists (removed from the worktree after the build), otherwise a copy of its committed template
   with placeholder values (decision 2026-12-01), recorded in the result.
4. `simulator_build.prepare` commands (e.g. dependency fetch and code generation), then `simulator_build.build_command`
   or `xcodebuild` with the workspace or project, scheme, configuration and the simulator destination.
5. The `.app` is kept in `.cache/builds/<commit>/<scheme>/` with `build.json`; a second call for the same commit reuses it.

`--install` installs it on the simulator reserved in the iOS device session and records the simulator build in
`build-provenance.json` (`simulator_build`) and in the session. The build runs in preparation, in the background, next
to the other preparation work. Its log stays on disk (`build.log`); only a summary reaches a model (rule 51).
"""
from __future__ import annotations

import plistlib
import shutil
import subprocess
import time
from pathlib import Path

from scripts import devices, ios, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic
from scripts.jsonschema_lite import validate

BUILD_TIMEOUT = 3600


def app_repo(root: Path = ROOT) -> Path:
    """The harness lives in `<app repo>/qa/`, so the application repository is its parent (brief section 1)."""
    repo = Path(root).resolve().parent
    if not (repo / ".git").exists():
        raise HarnessError(f"No application repository at {repo} (the harness folder must sit inside it)")
    return repo


def _git(runner, repo: Path, *args, check: bool = True) -> str:
    proc = runner(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=120)
    if check and proc.returncode != 0:
        raise HarnessError(f"git {' '.join(args[:2])} failed: {(proc.stderr or proc.stdout).strip()[:300]}")
    return (proc.stdout or "").strip()


def config(data: dict) -> dict:
    cfg = dict((data.get("platforms", {}).get("ios") or {}).get("simulator_build") or {})
    if not (cfg.get("build_command") or (cfg.get("scheme") and (cfg.get("workspace") or cfg.get("project")))):
        raise HarnessError("platforms.ios.simulator_build needs a scheme with a workspace or project, or a build_command "
                           "(project profile)")
    return cfg


def commit_under_test(run_dir: Path | None, commit: str | None) -> str:
    if commit:
        return commit
    if run_dir is None:
        raise HarnessError("Give --commit or a run folder whose build-provenance.json names the iOS commit")
    path = Path(run_dir) / "build-provenance.json"
    entry = (read_json(path).get("platforms", {}) if path.is_file() else {}).get("ios") or {}
    if not entry.get("commit"):
        raise HarnessError("The commit of the iOS build under test is unknown (gate 2): python3 qa.py provenance <run> "
                           "--platform ios --commit <sha>; without it iOS automation is context only and the agent runs "
                           "those cases on the iPhone (rules 5 and 12)")
    return entry["commit"]


def _run_logged(runner, argv: list[str], cwd: Path, log: Path, timeout: float, env: dict | None = None) -> None:
    started = time.time()
    try:
        extra = {"env": env} if env is not None else {}
        proc = runner([str(a) for a in argv], cwd=str(cwd), capture_output=True, text=True, timeout=timeout, **extra)
    except FileNotFoundError:
        raise HarnessError(f"{argv[0]} is not installed or not on PATH") from None
    except subprocess.TimeoutExpired:
        raise HarnessError(f"{' '.join(map(str, argv[:4]))} timed out after {timeout:.0f} s") from None
    with log.open("a", encoding="utf-8") as handle:
        handle.write(f"\n$ {' '.join(map(str, argv))}  ({time.time() - started:.0f} s, exit {proc.returncode})\n")
        handle.write((proc.stdout or "") + (proc.stderr or ""))
    if proc.returncode != 0:
        tail = [line for line in ((proc.stdout or "") + (proc.stderr or "")).splitlines() if line.strip()][-8:]
        raise HarnessError(f"{' '.join(map(str, argv[:4]))} failed (exit {proc.returncode}); log {log}:\n  " + "\n  ".join(tail))


def _env_files(cfg: dict, repo: Path, tree: Path, runner=subprocess.run) -> tuple[list[dict], list[Path]]:
    records, secrets = [], []
    for item in cfg.get("env_files", []):
        target = tree / item["path"]
        if target.exists():
            tracked = runner(["git", "-C", str(tree), "ls-files", "--error-unmatch", item["path"]], capture_output=True,
                             text=True, timeout=30).returncode == 0
            if tracked:
                records.append({"path": item["path"], "source": "committed in the worktree"})
                continue
            target.unlink()  # left by an earlier attempt: made again, so the record says where it came from
        own = repo / item["path"]
        if own.is_file():
            shutil.copyfile(own, target)
            target.chmod(0o600)
            secrets.append(target)
            records.append({"path": item["path"], "source": "application working copy"})
        elif item.get("template") and (tree / item["template"]).is_file():
            shutil.copyfile(tree / item["template"], target)
            records.append({"path": item["path"], "source": f"template {item['template']} (placeholder values)"})
        elif item.get("template") and (repo / item["template"]).is_file():
            # an older commit (a fixed-defect proof builds the fix's parent) predates the template: today's copy
            shutil.copyfile(repo / item["template"], target)
            records.append({"path": item["path"], "source": f"template {item['template']} of the application working copy "
                                                            "(the commit has none; placeholder values)"})
        else:
            raise HarnessError(f"{item['path']} is missing and has no template; the tester adds it to the application "
                               "repository (ignored) or the profile names a template")
    return records, secrets


def _find_app(cfg: dict, tree: Path, derived: Path) -> Path:
    patterns = [cfg["app_glob"]] if cfg.get("app_glob") else []
    candidates = [p for pattern in patterns for p in tree.glob(pattern)]
    candidates += list(derived.glob("Build/Products/*-iphonesimulator/*.app"))
    apps = [p for p in candidates if p.suffix == ".app" and p.is_dir()]
    if not apps:
        raise HarnessError("The build finished but no simulator .app was found (simulator_build.app_glob)")
    return sorted(apps, key=lambda p: p.stat().st_mtime)[-1]


def _xcodebuild(cfg: dict, derived: Path) -> list[str]:
    argv = ["xcodebuild"]
    argv += ["-workspace", cfg["workspace"]] if cfg.get("workspace") else ["-project", cfg["project"]]
    argv += ["-scheme", cfg["scheme"]]
    if cfg.get("configuration"):
        argv += ["-configuration", cfg["configuration"]]
    return argv + ["-destination", cfg.get("destination") or "generic/platform=iOS Simulator", "-derivedDataPath", str(derived),
                   "CODE_SIGNING_ALLOWED=NO", "build"]


def build(root: Path = ROOT, run_dir: Path | None = None, commit: str | None = None, runner=subprocess.run,
          rebuild: bool = False) -> dict:
    root = Path(root)
    data = profile_mod.load(root)
    cfg = config(data)
    repo = app_repo(root)
    sha = _git(runner, repo, "rev-parse", "--verify", f"{commit_under_test(run_dir, commit)}^{{commit}}")
    out = root / ".cache" / "builds" / sha / (cfg.get("scheme") or "app")
    meta = out / "build.json"
    if meta.is_file() and not rebuild and (out / read_json(meta)["app"]).is_dir():
        return dict(read_json(meta), reused=True)
    tree = root / ".cache" / "worktrees" / sha
    if not tree.exists():
        tree.parent.mkdir(parents=True, exist_ok=True)
        _git(runner, repo, "worktree", "add", "--detach", str(tree), sha)
    out.mkdir(parents=True, exist_ok=True)
    log = out / "build.log"
    log.write_text(f"simulator build of {sha} at {iso()}\n", encoding="utf-8")
    started = time.time()
    env_records, secrets = _env_files(cfg, repo, tree, runner)
    try:
        for argv in cfg.get("prepare", []):
            _run_logged(runner, argv, tree, log, BUILD_TIMEOUT)
        derived = out / "DerivedData"
        command = cfg.get("build_command") or _xcodebuild(cfg, derived)
        _run_logged(runner, command, tree, log, BUILD_TIMEOUT)
        app = _find_app(cfg, tree, derived)
    finally:
        for path in secrets:
            path.unlink(missing_ok=True)  # the tester's secrets never stay in the readable worktree
    target = out / app.name
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(app, target, symlinks=True)
    info = plistlib.loads((target / "Info.plist").read_bytes()) if (target / "Info.plist").is_file() else {}
    result = {"schema_version": 1, "commit": sha, "scheme": cfg.get("scheme"), "configuration": cfg.get("configuration"),
              "built_at": iso(), "seconds": round(time.time() - started), "app": target.name,
              "bundle_id": info.get("CFBundleIdentifier"), "version": info.get("CFBundleShortVersionString"),
              "build_number": str(info.get("CFBundleVersion")) if info.get("CFBundleVersion") is not None else None,
              "env_files": env_records, "command": [str(a) for a in command], "log": str(log.relative_to(root))}
    write_json_atomic(meta, result)
    return dict(result, reused=False)


def install(run_dir: Path, result: dict, root: Path = ROOT, runner=subprocess.run) -> dict:
    """Install the build on the run's simulator and record it (gate 2): same commit as the build under test."""
    from scripts import provenance
    run_dir, root = Path(run_dir), Path(root)
    session = devices.load_session(run_dir, "ios", root)
    sim = session.get("simulator") or devices.reserve_simulator(run_dir, root, runner)
    app = root / ".cache" / "builds" / result["commit"] / (result.get("scheme") or "app") / result["app"]
    ios.sim_install(runner, sim["udid"], app)
    build = ios.sim_build_info(runner, sim["udid"], session["build"]["app_id"])
    build.pop("path", None)
    build["read_at"] = iso()
    session = devices.load_session(run_dir, "ios", root)
    session["simulator"].update(build=build, build_source=f"harness build of {result['commit'][:12]}")
    devices.save_session(run_dir, "ios", session, root)
    phone = session["build"]
    entry = {"commit": result["commit"], "built_at": result["built_at"], "version": build.get("version_name"),
             "build_number": build.get("version_code"), "env_files": result["env_files"],
             "matches_installed": (build.get("version_name"), build.get("version_code")) == (phone.get("version_name"), phone.get("version_code")),
             "status": "installed"}
    placeholders = [e["path"] for e in result["env_files"] if e["source"].startswith("template")]
    if placeholders:
        entry["note"] = (f"{', '.join(placeholders)} from the committed template (placeholder values): cases that depend on "
                         "those values run on the physical iPhone")
    provenance.record_simulator_build(run_dir, entry, root)
    return entry


def summary(result: dict) -> str:
    env = "; ".join(f"{e['path']}: {e['source']}" for e in result.get("env_files", [])) or "none"
    return (f"simulator build {result['commit'][:12]} {result.get('version')} ({result.get('build_number')}) "
            f"{'reused' if result.get('reused') else f'built in {result.get('seconds')} s'}; env files: {env}")
