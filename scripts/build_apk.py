"""build_apk.py: an Android APK of a commit, built by the harness for the emulator (brief sections 8 and 9).

The automation agent validates flows on an emulator, and the fixed-defect check (rule 57) builds the commit before the
fix and the fix commit. Like `build_sim.py` it works in a detached worktree of the application repository
(`.cache/worktrees/<commit>`, shared with the iOS builds), takes the ignored environment files the same way, runs
`platforms.android.emulator_build.prepare` and `build_command` (e.g. a cross-platform framework's APK build) and keeps
the APK in `.cache/builds/<commit>/android/` with `build.json`; a second call for the same commit reuses it.

Gradle runs without a daemon and Kotlin compiles in process (`GRADLE_OPTS`): a daemon left behind after the build
held 5 GB of the Mac's memory through the first demo, and the emulator stalled for lack of it. The project's build
should be the variant testers get (a QA or release build), not a debug build: a debug build of a cross-platform
framework compiles at run time and makes every cold start of the emulator heavy.

Usage: python3 qa.py build-apk [--commit <sha>] [<run>] [--rebuild]
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import time
from pathlib import Path

from scripts import build_sim, profile as profile_mod
from scripts.common import ROOT, HarnessError, iso, read_json, write_json_atomic

BUILD_TIMEOUT = 3600
NO_DAEMON = "-Dorg.gradle.daemon=false -Dkotlin.compiler.execution.strategy=in-process"


def build_env(base: dict | None = None) -> dict:
    env = dict(os.environ if base is None else base)
    env["GRADLE_OPTS"] = f"{env.get('GRADLE_OPTS', '')} {NO_DAEMON}".strip()
    return env


def config(data: dict) -> dict:
    cfg = dict((data.get("platforms", {}).get("android") or {}).get("emulator_build") or {})
    if not cfg.get("build_command") or not cfg.get("apk_glob"):
        raise HarnessError("platforms.android.emulator_build needs build_command and apk_glob (project profile)")
    return cfg


def commit_under_test(run_dir: Path | None, commit: str | None) -> str:
    if commit:
        return commit
    if run_dir is None:
        raise HarnessError("Give --commit or a run folder whose build-provenance.json names the Android commit")
    path = Path(run_dir) / "build-provenance.json"
    entry = (read_json(path).get("platforms", {}) if path.is_file() else {}).get("android") or {}
    if not entry.get("commit"):
        raise HarnessError("The commit of the Android build under test is unknown (gate 2): python3 qa.py provenance <run> "
                           "--platform android --commit <sha>")
    return entry["commit"]


def build(root: Path = ROOT, run_dir: Path | None = None, commit: str | None = None, runner=subprocess.run,
          rebuild: bool = False) -> dict:
    root = Path(root)
    cfg = config(profile_mod.load(root))
    repo = build_sim.app_repo(root)
    sha = build_sim._git(runner, repo, "rev-parse", "--verify", f"{commit_under_test(run_dir, commit)}^{{commit}}")
    out = root / ".cache" / "builds" / sha / "android"
    meta = out / "build.json"
    wanted = [str(a) for a in cfg["build_command"]]
    if meta.is_file() and not rebuild and (out / read_json(meta)["apk"]).is_file() and read_json(meta).get("command") == wanted:
        return dict(read_json(meta), reused=True)  # the same commit built another way (a debug build) is built again
    tree = root / ".cache" / "worktrees" / sha
    if not tree.exists():
        tree.parent.mkdir(parents=True, exist_ok=True)
        build_sim._git(runner, repo, "worktree", "add", "--detach", str(tree), sha)
    out.mkdir(parents=True, exist_ok=True)
    log = out / "build.log"
    log.write_text(f"android build of {sha} at {iso()}\n", encoding="utf-8")
    started = time.time()
    env_records, secrets = build_sim._env_files(cfg, repo, tree, runner)
    env = build_env()
    try:
        for argv in cfg.get("prepare", []):
            build_sim._run_logged(runner, argv, tree, log, BUILD_TIMEOUT, env)
        build_sim._run_logged(runner, cfg["build_command"], tree, log, BUILD_TIMEOUT, env)
        found = sorted(glob.glob(str(tree / cfg["apk_glob"])))
        if not found:
            raise HarnessError(f"No APK at {cfg['apk_glob']} after the build; see {log.relative_to(root)}")
    finally:
        for path in secrets:
            path.unlink(missing_ok=True)  # the tester's secrets never stay in the readable worktree
    apk = Path(found[-1])
    target = out / apk.name
    shutil.copy2(apk, target)
    result = {"schema_version": 1, "commit": sha, "built_at": iso(), "seconds": round(time.time() - started),
              "apk": target.name, "env_files": env_records, "command": [str(a) for a in cfg["build_command"]],
              "log": str(log.relative_to(root))}
    write_json_atomic(meta, result)
    return dict(result, reused=False)


def apk_path(root: Path, result: dict) -> Path:
    return Path(root) / ".cache" / "builds" / result["commit"] / "android" / result["apk"]


def summary(result: dict) -> str:
    env = "; ".join(f"{e['path']}: {e['source']}" for e in result.get("env_files", [])) or "none"
    return (f"android build {result['commit'][:12]} {result['apk']} "
            f"{'reused' if result.get('reused') else f'built in {result.get('seconds')} s'}; env files: {env}")
