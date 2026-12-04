"""The removal cache: every answer it gives is the cold walk's, whatever it read before."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gagelib import history, removalcache  # noqa: E402
from test_repo_cli import TempRepo, git  # noqa: E402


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

    def test_an_older_revision_and_a_window_read_only_their_own_history(self) -> None:
        self.both()   # the store holds everything up to HEAD
        for rev, limit in (("HEAD~9", None), ("HEAD", 5), ("HEAD~3", 4)):
            cold, cached = self.both(rev, limit)
            self.assertEqual(cached, cold, (rev, limit))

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

    def test_an_unusable_store_falls_back_to_the_walk(self) -> None:
        cold, _ = self.both()
        for f in Path(self.cache.name).glob("*.sqlite"):
            f.write_bytes(b"not a database")
        with unittest.mock.patch.dict(os.environ, {removalcache.ENV: self.cache.name}):
            self.assertEqual(history.removals(self.root, self.words, [], "HEAD"), cold)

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
