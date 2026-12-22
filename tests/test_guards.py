"""Guards that had no test, each failing when its guard is removed: check's reach on a vast
removal or a scope-file change, Locket's role seam, the entry point, quiet exits, the confirm
prompt on a closed stdin, the atomic save, the curses fallback, and the walk's cleanup."""
from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import check as check_mod
from gagelib import cli, cliutil, history, locketroles, removalcache, scopecmd
from tests import test_repo_cli as base   # a module, so its tests are not collected here twice

SRC = Path(__file__).resolve().parents[1] / "src"


class ScopeFilesProbe(base.CheckTest):
    def narrowed(self) -> bool:
        base.git(self.root, "add", "-A")
        return bool(json.loads(self.run_check("--json")[1])["narrowed"])

    def test_every_scope_file_reads_every_doc(self) -> None:
        (self.root / "x.txt").write_text("x\n", encoding="utf-8")
        self.assertTrue(self.narrowed())  # control: an ordinary file narrows
        base.git(self.root, "reset", "-q", "--hard")
        for rel in (".gitignore", ".gitmodules", "docs/conf.py", "locket.json"):
            with self.subTest(rel):
                (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
                (self.root / rel).write_text("# x\n" if rel != "locket.json" else "{}\n", encoding="utf-8")
                self.assertFalse(self.narrowed())
                base.git(self.root, "reset", "-q", "--hard")
                base.git(self.root, "clean", "-qfd")

    def test_a_vast_removal_reads_every_doc(self) -> None:
        (self.root / "a.py").write_text("x = 1\n", encoding="utf-8")  # drops keep_name and old_name
        base.git(self.root, "add", "-A")
        self.assertTrue(json.loads(self.run_check("--json")[1])["narrowed"])  # control
        base.git(self.root, "reset", "-q", "--hard")
        (self.root / "a.py").write_text("x = 1\n", encoding="utf-8")
        base.git(self.root, "add", "-A")
        with mock.patch.object(check_mod, "MAX_REMOVED", 1):
            self.assertFalse(json.loads(self.run_check("--json")[1])["narrowed"])

    def test_a_vast_quoted_removal_reads_every_doc(self) -> None:
        self.commit({"loader.py": "P = 'x/x/x/x/x.yml'\n"}, "two")
        (self.root / "loader.py").write_text("P = None\n", encoding="utf-8")
        base.git(self.root, "add", "-A")
        with mock.patch.object(check_mod, "MAX_REMOVED", 3):  # three words fit, the quoted paths do not
            got = json.loads(self.run_check("--json")[1])
        self.assertFalse(got["narrowed"])


class LocketProbe(base.LocketTest):
    def note(self, body: str) -> str:
        self.fake_locket(body)
        docs, err = self.audit()
        self.assertEqual(docs, {"README.md", "LOG.md", "host/state.md"})
        return err

    def test_a_locket_that_hangs_leaves_the_built_in_rules(self) -> None:
        with mock.patch.object(locketroles, "TIMEOUT", 1):
            self.assertIn("did not run (TimeoutExpired)", self.note("sleep 5"))

    def test_json_of_the_wrong_shape_leaves_the_built_in_rules(self) -> None:
        for body in ("echo '[]'", "echo '{\"version\": 1}'", "echo '{\"version\": 1, \"root\": 3, \"files\": 4}'"):
            with self.subTest(body):
                self.assertIn("unreadable JSON", self.note(body))

    def test_argparse_style_refusal_names_the_missing_roles_command(self) -> None:
        err = self.note("echo \"locket: error: argument cmd: invalid choice: 'roles'\" >&2; exit 2")
        self.assertIn("this Locket has no `roles`", err)


class EntryProbe(unittest.TestCase):
    def test_importing_the_pip_entry_point_finds_gagelib(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            run = subprocess.run([sys.executable, "-B", "-I", "-c",
                                  f"import sys; sys.path.insert(0, {str(SRC)!r}); import gage.gage as g; print(g.main.__name__)"],
                                 cwd=d, capture_output=True, text=True)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, "main"), run.stderr)

    def test_interrupt_and_closed_pipe_exit_quietly(self) -> None:
        err = io.StringIO()
        with mock.patch.object(cli, "cmd_selftest", side_effect=KeyboardInterrupt), redirect_stderr(err):
            self.assertEqual(cli.main(["selftest"]), 130)
        self.assertIn("stopped; nothing was written", err.getvalue())
        with tempfile.TemporaryFile("w") as sink, mock.patch.object(cli, "cmd_selftest", side_effect=BrokenPipeError), \
                mock.patch.object(sys, "stdout", sink):
            self.assertEqual(cli.main(["selftest"]), 0)

    def test_a_closed_stdin_means_no(self) -> None:
        with mock.patch.object(sys, "stdin", io.StringIO("")), redirect_stderr(io.StringIO()):
            self.assertFalse(cliutil.confirm("ok? "))
        broken = mock.Mock()
        broken.readline.side_effect = OSError
        with mock.patch.object(sys, "stdin", broken), redirect_stderr(io.StringIO()):
            self.assertFalse(cliutil.confirm("ok? "))


class SaveProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_an_existing_file_keeps_its_mode(self) -> None:
        f = self.dir / "attrs"
        f.write_text("a\n")
        f.chmod(0o640)
        old = os.umask(0o022)
        try:
            scopecmd._save(f, "b\n")
        finally:
            os.umask(old)
        self.assertEqual((f.stat().st_mode & 0o777, f.read_text()), (0o640, "b\n"))

    def test_a_symlink_keeps_its_link(self) -> None:
        real, link = self.dir / "real", self.dir / "link"
        real.write_text("a\n")
        link.symlink_to(real)
        scopecmd._save(link, "b\n")
        self.assertEqual((link.is_symlink(), real.read_text()), (True, "b\n"))

    def test_undecodable_bytes_round_trip(self) -> None:
        f = self.dir / "attrs"
        scopecmd._save(f, "caf\udce9\n")
        self.assertEqual(f.read_bytes(), b"caf\xe9\n")

    def test_a_failed_rename_leaves_no_temporary_file(self) -> None:
        f = self.dir / "attrs"
        with mock.patch.object(os, "replace", side_effect=OSError(13, "denied")), self.assertRaises(cliutil.UsageError):
            scopecmd._save(f, "b\n")
        self.assertEqual(os.listdir(self.dir), [])

    def test_the_data_is_flushed_to_disk_before_the_rename(self) -> None:
        events: list[str] = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd: int) -> None:
            events.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
            real_fsync(fd)

        def replace(a: str, b: str) -> None:
            events.append("replace")
            real_replace(a, b)
        with mock.patch.object(os, "fsync", fsync), mock.patch.object(os, "replace", replace):
            scopecmd._save(self.dir / "attrs", "b\n")
        self.assertEqual(events, ["file", "replace", "dir"])


class PickProbe(unittest.TestCase):
    def test_a_python_without_curses_gets_the_prompt(self) -> None:
        rows: list = []
        with mock.patch.dict(os.environ, {"TERM": "xterm"}), mock.patch.dict(sys.modules, {"curses": None}), \
                mock.patch.object(scopecmd.picker, "pick_prompt", return_value=True) as prompt:
            self.assertTrue(scopecmd._pick(rows))
        prompt.assert_called_once()


class WalkProbe(base.TempRepo):
    def test_a_walker_leaving_by_system_exit_is_not_a_clean_walk(self) -> None:
        self.commit({"a.py": "x_one = 1\n"}, "one")
        self.commit({"a.py": "y = 1\n"}, "two")
        with mock.patch.object(history, "_walk", side_effect=SystemExit(3)), self.assertRaises(SystemExit):
            history.removals(self.root, ["x_one"], [], None)

    def test_an_interrupt_inside_a_cache_transaction_rolls_it_back(self) -> None:
        store = removalcache.Store(self.root / "c.sqlite", "walk")
        self.addCleanup(store.close)
        with self.assertRaises(KeyboardInterrupt), store._live(True):
            raise KeyboardInterrupt
        self.assertFalse(store.db.in_transaction)


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None) -> unittest.TestSuite:
    """Only the tests written here: two probes subclass the suite's fixtures, whose own
    tests already run in test_repo_cli. Naming one probe class on the command line skips
    this, and runs its inherited tests too."""
    suite = unittest.TestSuite()
    for cls in [c for c in globals().values() if isinstance(c, type) and issubclass(c, unittest.TestCase)
                and c.__module__ == __name__]:
        suite.addTests(cls(n) for n in vars(cls) if n.startswith("test"))
    return suite


if __name__ == "__main__":
    unittest.main()
