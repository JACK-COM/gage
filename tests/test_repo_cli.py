"""The git adapter against real repositories, and the CLI's contract: exit codes, output
and the hook-environment guard. Run from the repo root:  python3 -m unittest discover -s tests -t ."""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import cli, fixture, repo  # noqa: E402


def git(root: Path, *args: str) -> None:
    fixture._git(root, *args)


class TempRepo(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        git(self.root, "init", "-q", "-b", "main")

    def commit(self, files: dict[str, str | None], msg: str = "c") -> None:
        for rel, body in files.items():
            p = self.root / rel
            if body is None:
                git(self.root, "rm", "-q", rel)
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", msg)


class RepoTest(TempRepo):
    def test_removal_of_a_line_starting_with_dashes(self) -> None:
        self.commit({"q.sql": "-- comment gone_word\nselect 1;\n"})
        self.commit({"q.sql": "select 1;\n"})
        self.assertIn("gone_word", repo.removals(self.root, {"gone_word"}, exclude=()))

    def test_removals_across_chunks(self) -> None:
        words = [f"w_{i:04d}" for i in range(400)]
        self.commit({"a.py": "\n".join(words) + "\n"})
        self.commit({"a.py": "\n"})
        self.assertEqual(set(repo.removals(self.root, words, exclude=())), set(words))

    def test_non_ascii_rename_arrives_verbatim(self) -> None:
        self.commit({"café.py": "x = 1\n"})
        git(self.root, "mv", "café.py", "cafe2.py")
        git(self.root, "commit", "-q", "-m", "mv")
        rows = repo.path_changes(self.root)
        self.assertEqual([(old, c.renamed_to) for old, c in rows], [("café.py", "cafe2.py")])

    def test_overlapping_patterns_are_all_found(self) -> None:
        self.commit({"a.py": "a_b_c = 1\n"})
        self.assertEqual(repo.present(self.root, {"a_", "a_b_"}, exclude=(), whole_word=False), {"a_", "a_b_"})


class HookEnvTest(unittest.TestCase):
    def test_outer_index_survives_a_selftest_inside_a_hook(self) -> None:
        """git exports GIT_INDEX_FILE to hooks; the selftest must not write to it."""
        with tempfile.TemporaryDirectory() as d:
            outer = Path(d)
            git(outer, "init", "-q", "-b", "main")
            (outer / "keep.txt").write_text("keep\n", encoding="utf-8")
            git(outer, "add", "keep.txt")
            index = outer / ".git" / "index"
            before = index.read_bytes()
            with mock.patch.dict(os.environ, {"GIT_INDEX_FILE": str(index), "GIT_DIR": str(outer / ".git")}):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["selftest"]), 0)
            self.assertEqual(index.read_bytes(), before)


class CliTest(TempRepo):
    def run_cli(self, *args: str, tty: bool = False) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin.isatty", return_value=tty), redirect_stdout(out), redirect_stderr(err):
            code = cli.main([*args, "--root", str(self.root)] if args[0] == "audit" else list(args))
        return code, out.getvalue(), err.getvalue()

    def setUp(self) -> None:
        super().setUp()
        self.commit({"a.py": "def old_name():\n    pass\n", "README.md": "Use `old_name`.\n"})
        self.commit({"a.py": "def new_name():\n    pass\n"})

    def test_whole_repo_without_a_terminal_needs_all(self) -> None:
        code, _, err = self.run_cli("audit")
        self.assertEqual(code, 2)
        self.assertIn("--all", err)

    def test_plan_reads_nothing(self) -> None:
        code, out, _ = self.run_cli("audit", "--plan")
        self.assertEqual((code, out.strip().startswith("gage audit would read 1 docs")), (0, True))

    def test_fail_on_drift_and_json(self) -> None:
        code, out, _ = self.run_cli("audit", "--all", "--json", "--fail-on-drift")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual([(f["text"], f["kind"], f["certain"]) for f in data["findings"]],
                         [("old_name", "removed-name", True)])
        self.assertEqual(self.run_cli("audit", "--all")[0], 0)

    def test_path_outside_the_repository(self) -> None:
        code, _, err = self.run_cli("audit", "/")
        self.assertEqual(code, 2)
        self.assertIn("outside the repository", err)

    def test_not_a_repository(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(cli.main(["audit", "--all", "--root", d]), 2)
            self.assertIn("not inside a git repository", err.getvalue())


if __name__ == "__main__":
    unittest.main()
