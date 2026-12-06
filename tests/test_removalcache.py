"""The removal cache: every answer it gives is the cold walk's, whatever it read before."""
from __future__ import annotations

import io
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gagelib import audit, cli, history, removalcache, repo  # noqa: E402
from test_repo_cli import TempRepo, git, git_out  # noqa: E402


class CacheTest(TempRepo):
    def setUp(self) -> None:
        super().setUp()
        self.cache = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache.cleanup)
        self.words = [f"name_{i}" for i in range(10)] + ["never_held"]
        for n in range(24):
            live = [w for i, w in enumerate(self.words[:10]) if (n // (i + 1)) % 2 == 0]
            self.commit({"app/x.py": "".join(f"{w} = 1\n" for w in live) + f"step = {n}\n"}, f"c{n}")

    def both(self, rev: str = "HEAD", limit: int | None = None) -> tuple[dict, dict]:
        cold = history.removals(self.root, self.words, [], rev, limit)
        with unittest.mock.patch.dict(os.environ, {removalcache.ENV: self.cache.name}):
            cached = history.removals(self.root, self.words, [], rev, limit)
        return cold, cached

    def test_a_cached_walk_dates_every_word_as_the_cold_walk(self) -> None:
        cold, first = self.both()
        _, again = self.both()   # every commit read now: answered from the store alone
        self.assertEqual((first, again), (cold, cold))
        self.assertNotIn("never_held", cold)

    def test_an_older_revision_reads_only_its_own_history_and_a_window_lifts(self) -> None:
        self.both()   # the store holds everything up to HEAD
        for rev in ("HEAD~9", "HEAD~3"):
            self.assertEqual(*self.both(rev), rev)
        # the cache answers from all of history, so a window never cuts it
        whole, _ = self.both("HEAD")
        _, cached = self.both("HEAD", 5)
        self.assertEqual(cached, whole)
        self.assertTrue(history.read_whole(self.root))

    def test_new_commits_and_a_rewritten_branch_are_read_on_top(self) -> None:
        self.both()
        self.commit({"app/x.py": "step = 100\n"}, "drops the rest")
        self.assertEqual(*self.both())
        git(self.root, "reset", "-q", "--hard", "HEAD~4")   # history rewritten: new commits on an old base
        self.commit({"app/x.py": "name_3 = 1\nstep = 7\n"}, "rewritten")
        self.commit({"app/x.py": "step = 8\n"}, "rewritten again")
        self.assertEqual(*self.both())

    def test_a_side_branch_dates_as_the_walk_orders_it(self) -> None:
        self.both()
        git(self.root, "checkout", "-q", "-b", "side", "HEAD~6")
        self.commit({"app/y.py": "name_1 = 2\n"}, "side adds")
        self.commit({"app/y.py": "other = 2\n"}, "side drops name_1")
        git(self.root, "checkout", "-q", "-")
        git(self.root, "-c", "commit.gpgsign=false", "merge", "-q", "--no-edit", "side")
        self.assertEqual(*self.both())

    def test_path_history_reads_as_the_cold_log(self) -> None:
        self.commit({"docs/a.md": "x\n", "lib/old.py": "x = 1\n", "lib/gone.py": "y = 1\n"}, "adds")
        git(self.root, "mv", "lib/old.py", "lib/new.py")
        git(self.root, "-c", "commit.gpgsign=false", "commit", "-qm", "renames")
        self.commit({"lib/gone.py": None}, "deletes")
        cold = history.path_changes(self.root, "HEAD")
        with unittest.mock.patch.dict(os.environ, {removalcache.ENV: self.cache.name}):
            first = history.path_changes(self.root, "HEAD")
            self.commit({"docs/a.md": None}, "deletes a doc")
            again = history.path_changes(self.root, "HEAD")
        self.assertEqual(first, cold)
        self.assertEqual(again, history.path_changes(self.root, "HEAD"))
        self.assertEqual([(old, c.renamed_to) for old, c in again[:3]],
                         [("docs/a.md", None), ("lib/gone.py", None), ("lib/old.py", "lib/new.py")])

    def test_a_corrupt_store_starts_again_and_an_unusable_one_falls_back(self) -> None:
        cold, _ = self.both()
        for f in Path(self.cache.name).glob("*.sqlite"):
            f.write_bytes(b"not a database")
        with unittest.mock.patch.dict(os.environ, {removalcache.ENV: self.cache.name}):
            self.assertEqual(history.removals(self.root, self.words, [], "HEAD"), cold)
            self.assertTrue(history.read_whole(self.root))
        blocked = Path(self.cache.name) / "a-file"
        blocked.write_text("x")
        windowed = history.removals(self.root, self.words, [], "HEAD", limit=5)
        with unittest.mock.patch.dict(os.environ, {removalcache.ENV: str(blocked)}):
            self.assertEqual(history.removals(self.root, self.words, [], "HEAD", limit=5), windowed)
            self.assertFalse(history.read_whole(self.root))   # the window applied

    def test_gage_cache_fills_every_walk_so_a_run_reads_no_history(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"GAGE_CACHE": self.cache.name}):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(["cache", "--root", str(self.root)]), 0)
            self.assertIn("holds all", out.getvalue())
            with unittest.mock.patch.object(history, "record", side_effect=AssertionError("walked")), \
                    unittest.mock.patch.object(history, "_parse_paths", side_effect=AssertionError("walked paths")):
                history.removals(self.root, {"gone_name"}, exclude=audit.OWN_CODE)
                history.path_changes(self.root)
        with unittest.mock.patch.dict(os.environ, {"GAGE_CACHE": "0"}), redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["cache", "--root", str(self.root)]), 2)

    def test_a_stale_walk_is_deleted_and_its_space_given_back(self) -> None:
        path = Path(self.cache.name) / "s.sqlite"
        store = removalcache.Store(path, "old")
        store.add([f"{i:040x}" for i in range(20000)],
                  [(f"{i:040x}", "2026-01-01", {f"word_{i}", f"other_{i}"}) for i in range(20000)])
        store.db.execute("UPDATE walks SET used = 0")
        store.db.commit()
        store.close()
        full = path.stat().st_size
        removalcache.Store(path, "new").close()
        self.assertLess(path.stat().st_size, full * 0.6)   # the commit table stays; the walk's rows go

    def test_prune_keeps_the_walks_a_fill_used_and_drops_the_rest(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"GAGE_CACHE": self.cache.name}):
            with redirect_stdout(io.StringIO()):
                cli.main(["cache", "--root", str(self.root)])
            (path,) = Path(self.cache.name).glob("*.sqlite")
            head = git_out(self.root, "rev-parse", "HEAD")
            old = removalcache.Store(path, "an older scope")   # used now, as a recent run's would be
            old.add(["a" * 40, head], [("a" * 40, "2026-01-01", {"stale_word"})])
            old.close()
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(["cache", "--prune", "--root", str(self.root)]), 0)
            self.assertIn("dropped 1 older walk this run did not use", out.getvalue())
            db = sqlite3.connect(path)
            self.assertEqual(db.execute("SELECT count(*) FROM walks WHERE key = 'an older scope'").fetchone(), (0,))
            self.assertEqual(db.execute("SELECT count(*) FROM commits WHERE sha = ?", ("a" * 40,)).fetchone(), (0,))
            # A commit the kept walks also read stays.
            self.assertEqual(db.execute("SELECT count(*) FROM commits WHERE sha = ?", (head,)).fetchone(), (1,))
            db.close()
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(cli.main(["cache", "--prune", "--root", str(self.root)]), 0)
            self.assertNotIn("dropped", out.getvalue())
            with unittest.mock.patch.object(history, "record", side_effect=AssertionError("walked")), \
                    unittest.mock.patch.object(history, "_parse_paths", side_effect=AssertionError("walked paths")):
                history.removals(self.root, {"gone_name"}, exclude=audit.OWN_CODE)
                history.path_changes(self.root)

    def test_a_walk_pruned_under_a_run_refuses_its_reads_and_writes(self) -> None:
        path = Path(self.cache.name) / "p.sqlite"
        run = removalcache.Store(path, "a running walk")
        run.add(["b" * 40], [("b" * 40, "2026-01-01", {"word"})])
        removalcache.prune(path, time.time() + 1)    # another process prunes everything
        for call in (lambda: run.add(["c" * 40], []), lambda: run.removals({"word"}, ["b" * 40]),
                     lambda: run.paths(["b" * 40])):
            with self.assertRaisesRegex(sqlite3.OperationalError, "pruned this walk"):
                call()
        run.close()
        db = sqlite3.connect(path)
        self.assertEqual(db.execute("SELECT count(*) FROM walked").fetchone(), (0,))   # nothing written orphaned
        db.close()

    def test_a_pruned_walk_refuses_a_newer_walk_given_its_freed_id(self) -> None:
        path = Path(self.cache.name) / "reuse.sqlite"
        run = removalcache.Store(path, "a running walk")
        removalcache.prune(path, time.time() + 1)
        other = removalcache.Store(path, "a newer walk")   # SQLite hands out the freed id again
        self.assertEqual(other.walk, run.walk)
        with self.assertRaisesRegex(sqlite3.OperationalError, "pruned this walk"):
            run.add(["c" * 40], [("c" * 40, "2026-01-01", {"word"})])
        self.assertEqual(other.missing(["c" * 40]), ["c" * 40])   # nothing credited to the newer walk
        run.close()
        other.close()

    def test_a_failed_prune_keeps_the_fill_and_exits_0(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"GAGE_CACHE": self.cache.name}), \
                unittest.mock.patch.object(history, "prune", side_effect=sqlite3.OperationalError("locked")):
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(cli.main(["cache", "--prune", "--root", str(self.root)]), 0)
        self.assertIn("could not prune the removal cache", err.getvalue())

    def test_only_attributes_the_walk_reads_start_a_new_walk(self) -> None:
        before = repo.walk_fingerprint(self.root)
        (self.root / ".gitattributes").write_text("locale/*.pot gage-catalog\ndocs/** gage-label=bold\n")
        self.assertEqual(repo.walk_fingerprint(self.root), before)   # labels change no stored removal
        for line in ("vendor/** linguist-vendored", "*.dat -diff", "*.bin binary",
                     "[attr]bundled linguist-generated\nlib/** bundled"):
            (self.root / ".gitattributes").write_text(line + "\n")
            self.assertNotEqual(repo.walk_fingerprint(self.root), before, line)

    def test_the_fingerprint_reads_attributes_as_git_does(self) -> None:
        def fp(text: str) -> str:
            (self.root / ".gitattributes").write_text(text)
            return repo.walk_fingerprint(self.root)
        bare = fp("")
        self.assertEqual(fp("# lib/** linguist-vendored\n*.md text eol=lf\n"), bare)   # a comment; no walk attribute
        self.assertEqual(fp("[attr]docs gage-label=bold\ndoc/** docs\n"), bare)       # a macro declaring labels
        defined = fp("  [attr]bundled linguist-vendored\n")
        self.assertNotEqual(defined, bare)
        self.assertNotEqual(fp("  [attr]bundled linguist-vendored\nlib/** bundled\n"), defined)  # its use counts
        chain = fp("[attr]inner -diff\n[attr]outer inner\n")
        self.assertNotEqual(fp("[attr]inner -diff\n[attr]outer inner\nlib/** outer\n"), chain)

    def test_an_untracked_attributes_file_starts_a_new_walk(self) -> None:
        self.commit({"vendor/lib.py": "vendored_name = 1\n"}, "adds vendor")
        self.commit({"vendor/lib.py": "other = 1\n"}, "drops vendored_name")
        self.words.append("vendored_name")
        self.assertEqual(*self.both())
        (self.root / ".gitattributes").write_text("vendor/** linguist-vendored\n")   # never added
        cold, cached = self.both()
        self.assertEqual(cached, cold)
        self.assertNotIn("vendored_name", cold)

    def test_the_switch(self) -> None:
        for value, want in (("", None), ("0", None), (self.cache.name, Path(self.cache.name))):
            with unittest.mock.patch.dict(os.environ, {removalcache.ENV: value}):
                self.assertEqual(removalcache.directory(), want)
        with unittest.mock.patch.dict(os.environ, {removalcache.ENV: "1", "XDG_CACHE_HOME": "/c"}):
            self.assertEqual(removalcache.directory(), Path("/c/gage"))

    def test_a_store_never_answers_for_a_commit_it_did_not_read(self) -> None:
        store = removalcache.Store(Path(self.cache.name) / "x.sqlite", "k")
        self.addCleanup(store.close)
        store.add(["a" * 40, "b" * 40], [("a" * 40, "2026-01-01", {"gone"})])
        self.assertEqual(store.missing(["a" * 40, "b" * 40, "c" * 40]), ["c" * 40])
        self.assertEqual(store.removals(["gone"], ["c" * 40]), {})
        self.assertEqual(store.removals(["gone"], ["b" * 40, "a" * 40])["gone"].sha, "a" * 40)


if __name__ == "__main__":
    unittest.main()
