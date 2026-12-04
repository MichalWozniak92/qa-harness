"""0.5.10: area names the template already uses are generic, also in the pre-push scan of template commits."""
import json
import subprocess

from conftest import copy_core
from scripts import contamination

GIT = ["git", "-c", "user.email=qa@example.invalid", "-c", "user.name=qa", "-c", "commit.gpgsign=false"]


def _repo(tmp_path):
    template = copy_core(tmp_path / "template")
    (template / "scripts/generic_words.py").write_text("# the account screen and the checkout flow\n")
    subprocess.run([*GIT, "init", "-q", "-b", "main", str(template)], check=True)
    subprocess.run([*GIT, "-C", str(template), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(template), "commit", "-qm", "template"], check=True)
    return template


def _project(tmp_path):
    project = tmp_path / "deployment"
    (project / "config").mkdir(parents=True)
    (project / "config/areas.json").write_text(json.dumps({"areas": {"account": "A", "checkout": "C", "loyalty-wallet": "W"}}))
    (project / "config/contamination-terms.local.txt").write_text("# client\nclientorg-xyz\n")
    return project


def test_area_names_the_template_uses_are_generic(tmp_path):
    template, project = _repo(tmp_path), _project(tmp_path)
    strict = contamination.project_terms(project)
    assert {"account", "checkout", "loyalty-wallet", "clientorg-xyz"} <= strict  # without a template reference
    terms = contamination.project_terms(project, template, "main")
    assert "account" not in terms and "checkout" not in terms
    assert {"loyalty-wallet", "clientorg-xyz"} <= terms  # project areas and local terms always count


def test_the_pre_push_scan_reads_added_lines_and_messages(tmp_path, capsys):
    template, project = _repo(tmp_path), _project(tmp_path)
    (template / "scripts/new.py").write_text("# account settings\n# loyalty-wallet fix\nHOST = '192.168.1.20'\n"
                                             "KEY = 'tstmt_abcdefghijklmnop'\n")
    subprocess.run([*GIT, "-C", str(template), "add", "-A"], check=True)
    subprocess.run([*GIT, "-C", str(template), "commit", "-qm", "fix for clientorg-xyz"], check=True)
    findings = contamination.scan_range(template, project, "main~1..main")
    text = "\n".join(findings)
    assert "message: clientorg-xyz" in text and "scripts/new.py: loyalty-wallet" in text
    assert "LAN address 192.168.1.20" in text and "token-like tstmt_" in text and ": account" not in text
    assert contamination.main(["scan", "--project", str(project), "--repo", str(template), "--range", "main~1..main"]) == 1
    assert "loyalty-wallet" in capsys.readouterr().out
    assert contamination.scan_range(template, project, "main..main") == []
