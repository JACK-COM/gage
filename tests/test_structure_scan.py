"""ast-grep failing to answer is not ast-grep refusing a rule."""
from __future__ import annotations

import io
import subprocess
import sys
import unittest
import unittest.mock
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import structure  # noqa: E402


class ScanFailureTest(unittest.TestCase):
    def scan_with(self, outcome: object) -> tuple[set[str], str]:
        structure.forget_refused()
        err = io.StringIO()
        with unittest.mock.patch.object(structure.table, "scan", side_effect=outcome), redirect_stderr(err):
            _, refused = structure._scan_all({"python": "rules"}, {"a.py": "x = 1\n"})
        return refused, err.getvalue()

    def test_a_timeout_reads_as_text_without_blaming_the_rules(self) -> None:
        refused, err = self.scan_with(subprocess.TimeoutExpired(["ast-grep"], 300))
        self.assertEqual(refused, {"python"})       # still read as text, conservatively
        self.assertEqual(structure.refused(), frozenset())
        self.assertIn("gage: ast-grep failed on python (no answer within 300s)", err)

    def test_a_missing_binary_is_a_failure_too(self) -> None:
        refused, err = self.scan_with(FileNotFoundError("ast-grep"))
        self.assertEqual(refused, {"python"})
        self.assertEqual(structure.refused(), frozenset())
        self.assertIn("gage: ast-grep failed on python (ast-grep)", err)

    def test_a_failure_is_noted_once_a_run(self) -> None:
        structure.forget_refused()
        err = io.StringIO()
        with unittest.mock.patch.object(structure.table, "scan", side_effect=OSError("gone")), redirect_stderr(err):
            structure._scan_all({"python": "rules"}, {"a.py": "x = 1\n"})
            structure._scan_all({"python": "rules"}, {"b.py": "y = 2\n"})
        self.assertEqual(err.getvalue().count("ast-grep failed on python"), 1)

    def test_a_refusal_is_still_reported(self) -> None:
        refused, err = self.scan_with(lambda *a, **k: ([], True))
        self.assertEqual(refused, {"python"})
        self.assertEqual(structure.refused(), frozenset({"python"}))
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
