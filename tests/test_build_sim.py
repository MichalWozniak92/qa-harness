"""Build step 4: iOS simulator build of the commit under test (build_sim.py, gate 2, rule 12) without Xcode or git."""
import json
import plistlib
import subprocess
from pathlib import Path

import pytest

from conftest import set_profile
from exec_fakes import SIM, FakeIPhone, done
from scripts import build_sim, devices, provenance
from scripts.common import HarnessError, write_json_atomic

SHA = "a72f38f4" + "0" * 32


class FakeBuild(FakeIPhone):
    """git, the prepare commands and a build command that writes a simulator .app into the worktree."""

    def __init__(self, fail_build=False, **kwargs):
        super().__init__(**kwargs)
        self.fail_build = fail_build
        self.cwds = []

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        if argv[0] == "git":
            self.calls.append(argv)
            if "rev-parse" in argv:
                return done(SHA + "\n")
            if "ls-files" in argv:
                return done("", 1)  # untracked
            if "worktree" in argv:
                tree = Path(argv[argv.index("--detach") + 1])
                tree.mkdir(parents=True)
                (tree / ".env.example").write_text("MAPS_KEY=\n")
                return done()
            return done()
        if argv[0] in {"fvm", "xcodebuild"}:
            self.calls.append(argv)
            self.cwds.append(kwargs.get("cwd"))
            if argv[0] == "fvm" and "build" in argv and "ios" in argv:
                if self.fail_build:
                    return done("compiling\nerror: no such module\n", 1)
                app = Path(kwargs["cwd"]) / "build/ios/iphonesimulator/Runner.app"
                app.mkdir(parents=True, exist_ok=True)
                (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.fixture.shop.staging",
                                                                "CFBundleShortVersionString": "1.0.1", "CFBundleVersion": "22"}))
                self.saw_env = (Path(kwargs["cwd"]) / ".env.staging").read_text()
            if argv[0] == "xcodebuild":
                derived = Path(argv[argv.index("-derivedDataPath") + 1])
                app = derived / "Build/Products/Debug-iphonesimulator/Shop.app"
                app.mkdir(parents=True, exist_ok=True)
                (app / "Info.plist").write_bytes(plistlib.dumps({"CFBundleVersion": 7}))
            return done("ok\n")
        return super().__call__(argv, **kwargs)


FLUTTER = {"scheme": "shopStaging", "env_files": [{"path": ".env.staging", "template": ".env.example"}],
           "prepare": [["fvm", "flutter", "pub", "get"]],
           "build_command": ["fvm", "flutter", "build", "ios", "--simulator", "--debug", "--flavor", "shopStaging"],
           "app_glob": "build/ios/iphonesimulator/*.app"}


@pytest.fixture
def app_repo(deployed):
    (deployed.parent / ".git").mkdir(exist_ok=True)
    return deployed.parent


def _ios_profile(root, build):
    set_profile(root, platforms={"ios": {"app_ids": {"staging": "com.fixture.shop.staging"}, "simulator_build": build},
                                 "android": {"app_ids": {"staging": "com.fixture.shop.staging"}}})


def test_build_uses_a_worktree_the_template_env_file_and_the_cache(exec_run, deployed, app_repo):
    _ios_profile(deployed, FLUTTER)
    write_json_atomic(exec_run / "build-provenance.json", {"schema_version": 1, "run_id": exec_run.name, "platforms": {
        "ios": {"app_id": "com.fixture.shop.staging", "version": "1.0.1", "build_number": "22", "commit": "a72f38f4",
                "commit_source": "stated_by_tester", "status": "stated", "checked_at": "2026-12-01T10:00:00Z"}}})
    fake = FakeBuild()
    result = build_sim.build(deployed, exec_run, runner=fake)
    assert result["commit"] == SHA and result["version"] == "1.0.1" and result["build_number"] == "22" and not result["reused"]
    assert result["env_files"] == [{"path": ".env.staging", "source": "template .env.example (placeholder values)"}]
    assert fake.saw_env == "MAPS_KEY=\n" and all(c.endswith(SHA) for c in fake.cwds)
    assert (deployed / ".cache/builds" / SHA / "shopStaging/Runner.app/Info.plist").is_file()
    assert "reused" in build_sim.summary(build_sim.build(deployed, exec_run, runner=fake))
    again = build_sim.build(deployed, exec_run, runner=fake, rebuild=True)  # the earlier copy is made again, same record
    assert again["env_files"] == result["env_files"]
    fake2 = FakeBuild(sim_state="Booted")
    devices.reserve(exec_run, "ios", None, deployed, fake2, simulator=True)
    entry = build_sim.install(exec_run, result, deployed, FakeBuild(sim_state="Booted", sim_app=True))
    assert entry["matches_installed"] and "placeholder" in entry["note"]
    report = json.loads((exec_run / "build-provenance.json").read_text())
    assert report["platforms"]["ios"]["simulator_build"]["commit"] == SHA
    assert devices.load_session(exec_run, "ios", deployed)["simulator"]["build_source"].startswith("harness build of a72f38f4")


def test_the_testers_env_file_is_used_and_removed(deployed, app_repo):
    _ios_profile(deployed, FLUTTER)
    (app_repo / ".env.staging").write_text("MAPS_KEY=real\n")
    fake = FakeBuild()
    result = build_sim.build(deployed, None, commit="a72f38f4", runner=fake)
    assert fake.saw_env == "MAPS_KEY=real\n" and result["env_files"][0]["source"] == "application working copy"
    assert not (deployed / ".cache/worktrees" / SHA / ".env.staging").exists()


def test_xcodebuild_path_and_failures(deployed, app_repo):
    _ios_profile(deployed, {"workspace": "ios/App.xcworkspace", "scheme": "Shop", "configuration": "Debug"})
    fake = FakeBuild()
    result = build_sim.build(deployed, None, commit="a72f38f4", runner=fake)
    command = next(c for c in fake.calls if c[0] == "xcodebuild")
    assert command[1:3] == ["-workspace", "ios/App.xcworkspace"] and "CODE_SIGNING_ALLOWED=NO" in command
    assert result["app"] == "Shop.app" and result["build_number"] == "7"
    _ios_profile(deployed, FLUTTER)
    with pytest.raises(HarnessError, match="no such module"):
        build_sim.build(deployed, None, commit="a72f38f4", runner=FakeBuild(fail_build=True), rebuild=True)
    _ios_profile(deployed, {"scheme": "Shop"})
    with pytest.raises(HarnessError, match="needs a scheme"):
        build_sim.build(deployed, None, commit="a72f38f4", runner=FakeBuild())


def test_unknown_commit_and_missing_repository(exec_run, deployed, app_repo):
    _ios_profile(deployed, FLUTTER)
    with pytest.raises(HarnessError, match="commit of the iOS build under test is unknown"):
        build_sim.build(deployed, exec_run, runner=FakeBuild())
    with pytest.raises(HarnessError, match="Give --commit"):
        build_sim.commit_under_test(None, None)
    (app_repo / ".git").rmdir()
    with pytest.raises(HarnessError, match="No application repository"):
        build_sim.app_repo(deployed)


def test_env_file_without_template_is_refused(deployed, app_repo):
    _ios_profile(deployed, dict(FLUTTER, env_files=[{"path": ".env.prod"}]))
    with pytest.raises(HarnessError, match="has no template"):
        build_sim.build(deployed, None, commit="a72f38f4", runner=FakeBuild())


def test_simulator_build_of_another_commit_is_refused(exec_run, deployed):
    write_json_atomic(exec_run / "build-provenance.json", {"schema_version": 1, "run_id": exec_run.name, "platforms": {
        "ios": {"app_id": "x", "version": "1", "build_number": "1", "commit": "bbbbbbb", "commit_source": "stated_by_tester",
                "status": "stated", "checked_at": "2026-12-01T10:00:00Z"}}})
    with pytest.raises(HarnessError, match="not the commit under test"):
        provenance.record_simulator_build(exec_run, {"commit": SHA, "built_at": "2026-12-01T10:00:00Z", "status": "installed"}, exec_run.parents[2])
