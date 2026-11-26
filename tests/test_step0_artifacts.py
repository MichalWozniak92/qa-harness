"""Checks for the build step 0 artifacts: pinned tool versions and the assumption report."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL_VERSIONS = ROOT / "config" / "tool-versions.json"
DECISION_LOG = ROOT / "docs" / "harness" / "decision-log.md"

STATUSES = {"CONFIRMED", "DOCUMENTED", "CHANGED", "OPEN"}
ASSUMPTION_ID = re.compile(r"^[A-Z]\d+$")


def assumption_rows(text):
    """Yield the cells of every assumption row (ID like A1, B7) in the step 0 section."""
    section = text.split("## Step 0: assumption checks", 1)[1]
    for line in section.splitlines():
        if not line.startswith("| "):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split(" | ")]
        if ASSUMPTION_ID.match(cells[0]):
            yield cells


class ToolVersionsTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(TOOL_VERSIONS.read_text(encoding="utf-8"))

    def test_every_tool_is_pinned_with_a_known_policy(self):
        policies = set(self.data["update_policy_values"])
        self.assertTrue(self.data["tools"])
        for name, tool in self.data["tools"].items():
            with self.subTest(tool=name):
                self.assertTrue(tool.get("pinned"))
                self.assertIn(tool.get("update_policy"), policies)
                self.assertTrue(tool.get("required_by"))


class AssumptionReportTest(unittest.TestCase):
    def setUp(self):
        self.rows = list(assumption_rows(DECISION_LOG.read_text(encoding="utf-8")))

    def test_report_has_rows(self):
        self.assertGreaterEqual(len(self.rows), 40)

    def test_ids_are_unique(self):
        ids = [row[0] for row in self.rows]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_assumption_has_result_status_and_plan_b(self):
        for row in self.rows:
            with self.subTest(assumption=row[0]):
                self.assertEqual(len(row), 5, "expected ID | Assumption | Result | Status | Plan B")
                _, assumption, result, status, plan_b = row
                self.assertTrue(assumption)
                self.assertTrue(result)
                self.assertIn(status, STATUSES)
                self.assertTrue(plan_b)

    def test_open_and_changed_rows_name_a_concrete_plan_b(self):
        for row in self.rows:
            if row[3] in {"OPEN", "CHANGED"}:
                with self.subTest(assumption=row[0]):
                    self.assertNotIn(row[4], {"", "-", "—"})


if __name__ == "__main__":
    unittest.main()
