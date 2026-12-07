"""Exploration P2: charter evidence on a phone (device shot, tree and record with --charter)."""
import argparse

import pytest

from exec_fakes import PNG, FakeDevice
from scripts import devices, exec_cli


def test_device_evidence_takes_a_charter(exec_run, deployed):
    fake = FakeDevice()
    devices.reserve(exec_run, "android", None, deployed, fake)
    shot = devices.shot(exec_run, "android", "CH-1", "basket", deployed, fake)
    assert shot.read_bytes() == PNG and shot.name.startswith(f"CH-1-{exec_run.name}-android-basket")
    tree = devices.tree(exec_run, "android", "CH-1", "basket", deployed, fake)
    assert tree.name.startswith(f"CH-1-{exec_run.name}-android-basket")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    exec_cli.register(parser.add_subparsers(dest="command"))
    return parser


@pytest.mark.parametrize("op, tail", [("shot", ["--label", "x"]), ("tree", ["--label", "x"]), ("record", ["start"])])
def test_device_evidence_needs_exactly_one_of_case_or_charter(op, tail):
    args = _parser().parse_args(["device", op, "run", "--platform", "ios", "--charter", "CH-1", *tail])
    assert args.charter == "CH-1" and args.case is None
    for extra in ([], ["--case", "L-aaaa01", "--charter", "CH-1"]):
        with pytest.raises(SystemExit):
            _parser().parse_args(["device", op, "run", "--platform", "ios", *extra, *tail])
