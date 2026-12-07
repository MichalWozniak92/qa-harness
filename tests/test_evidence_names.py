"""Evidence names: local case IDs and exploration finding IDs (exploration P1)."""
import pytest

from scripts import evidence_names
from scripts.common import HarnessError

RUN_ID = "20261207T120000Z-ab12"


def test_stem_and_artifacts_dir_accept_finding_ids(tmp_path):
    assert evidence_names.stem("F-3", RUN_ID, "ios", "cart total") == f"F-3-{RUN_ID}-ios-cart-total"
    assert evidence_names.artifacts_dir(tmp_path, "F-3", "android") == tmp_path / "artifacts/F-3/android"
    for bad in ("F-0", "F-01", "F-x", "X-3", ""):
        with pytest.raises(HarnessError):
            evidence_names.stem(bad, RUN_ID, "ios", "x")
        with pytest.raises(HarnessError):
            evidence_names.artifacts_dir(tmp_path, bad, "ios")


def test_case_ids_keep_working_and_findings_are_never_case_evidence():
    assert evidence_names.stem("L-1a2b3c", RUN_ID, "web", "home") == f"L-1a2b3c-{RUN_ID}-web-home"
    name = f"F-3-{RUN_ID}-ios-cart.png"
    assert evidence_names.case_of(name) is None and not evidence_names.belongs(name, "L-1a2b3c", "ios")


def test_charter_ids_name_evidence():
    assert evidence_names.stem("CH-2", RUN_ID, "ios", "basket") == f"CH-2-{RUN_ID}-ios-basket"
    assert evidence_names.case_of(f"CH-2-{RUN_ID}-ios-basket.png") is None
    with pytest.raises(HarnessError):
        evidence_names.stem("CH-0", RUN_ID, "ios", "basket")
