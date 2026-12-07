"""The git adapter against real repositories, and the CLI's contract: exit codes, output
and the hook-environment guard. Run from the repo root:  python3 -m unittest discover -s tests -t ."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import check as check_mod  # noqa: E402
from gagelib import attrfile, cli, cliutil, fixture, history, locketroles, repo, resolve, scope, scopecmd, structure, suspects  # noqa: E402


def git(root: Path, *args: str) -> None:
    fixture._git(root, *args)


def commit_all(root: Path, msg: str) -> None:
    """Commit everything in a nested repository a test builds, outside any hook's index."""
    git(root, "add", "-A")
    git(root, "commit", "-qm", msg)


def git_out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          env=repo.clean_env(root), check=True).stdout.strip()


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
        self.assertIn("gone_word", history.removals(self.root, {"gone_word"}, exclude=()))

    def test_removals_across_chunks(self) -> None:
        words = [f"w_{i:04d}" for i in range(400)]
        self.commit({"a.py": "\n".join(words) + "\n"})
        self.commit({"a.py": "\n"})
        self.assertEqual(set(history.removals(self.root, words, exclude=())), set(words))

    def test_attribute_marked_files_never_date_drift(self) -> None:
        """Both spellings GitHub reads: bare `linguist-vendored` here, `=true` in the fixture."""
        self.commit({".gitattributes": "lib/** linguist-vendored\n", "lib/x.js": "vendored_name = 1\n",
                     "own.py": "own_name = 1\n"})
        self.commit({"lib/x.js": "\n", "own.py": "\n"})
        self.assertEqual(set(history.removals(self.root, {"vendored_name", "own_name"}, exclude=())), {"own_name"})

    def test_a_data_file_deleted_whole_removes_no_name(self) -> None:
        self.commit({"state/run.json": '{"work_shape": "skeletal_build"}\n', "conf.yaml": "kept_key: 1\ndropped_key: 2\n",
                     "old.py": "def old_func():\n    pass\n", "notes.TXT": "txt_word\n",
                     "sub/CMakeLists.txt": "add_library(cmake_target)\n",
                     "pair.json": '{"shared_w": 1}\n', "z.py": "shared_w = 1\nother = 2\n"})
        self.commit({"state/run.json": None, "conf.yaml": "kept_key: 1\n", "old.py": None, "notes.TXT": None,
                     "sub/CMakeLists.txt": None, "pair.json": None, "z.py": "other = 2\n"})
        words = {"skeletal_build", "dropped_key", "old_func", "txt_word", "cmake_target", "shared_w"}
        # a code edit in the same commit as a data deletion still dates the name
        self.assertEqual(set(history.removals(self.root, words, exclude=())),
                         {"dropped_key", "old_func", "cmake_target", "shared_w"})

    def test_a_move_into_vendored_code_dates_no_drift(self) -> None:
        """A commit moving a holder into a vendored path removes the name from the
        repository's own code only on the walk's side; the vendored copy later dropping it
        is a vendor change. The plain deletion beside it is the control: it still drifts."""
        self.commit({".gitattributes": "vendor/** linguist-vendored\n",
                     "own/x.py": "def moved_name():\n    pass\n", "own/y.py": "def gone_name():\n    pass\n",
                     "README.md": "Call `moved_name` or `gone_name`.\n"})
        self.commit({"own/x.py": None, "vendor/x.py": "def moved_name():\n    pass\n", "own/y.py": None},
                    "move x into vendor, delete y")
        move = git_out(self.root, "rev-parse", "HEAD")
        self.commit({"vendor/x.py": "def other():\n    pass\n"}, "vendor bump")
        dated = history.removals(self.root, {"moved_name", "gone_name"}, exclude=())
        self.assertEqual(dated["moved_name"].sha, move)
        self.assertTrue(dated["moved_name"].vendored)
        self.assertFalse(dated["gone_name"].vendored)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        kinds = {f["text"]: (f["kind"], f["certain"]) for f in json.loads(out.getvalue())["findings"]}
        self.assertEqual(kinds["moved_name"], ("vendored-name", False))
        self.assertEqual(kinds["gone_name"], ("removed-name", True))

    def test_newest_removal_wins_and_never_present_is_absent(self) -> None:
        self.commit({"a.py": "twice = 1\n"}, "add")
        self.commit({"a.py": "\n"}, "first removal")
        self.commit({"a.py": "twice = 2\n"}, "back")
        self.commit({"a.py": "\n"}, "second removal")
        newest = git_out(self.root, "rev-parse", "HEAD")
        found = history.removals(self.root, {"twice", "never_here"}, exclude=())
        self.assertEqual(found["twice"].sha, newest)
        self.assertNotIn("never_here", found)

    def test_removals_stop_early_and_reap_git(self) -> None:
        self.commit({"a.py": "old_a = 1\n", "b.py": "old_b = 1\n"})
        self.commit({"a.py": "\n", "b.py": "\n"})
        with warnings.catch_warnings():
            warnings.simplefilter("error", ResourceWarning)
            found = history.removals(self.root, {"old_a", "old_b"}, exclude=())
        self.assertEqual(set(found), {"old_a", "old_b"})

    def test_no_words_runs_no_git(self) -> None:
        self.commit({"a.py": "x = 1\n"})
        with mock.patch.object(repo, "_stream") as stream:
            self.assertEqual(history.removals(self.root, set(), exclude=()), {})
        stream.assert_not_called()

    def test_long_names_stay_inside_the_pattern_limit(self) -> None:
        """PCRE2 refused 41 KB of names in one pattern; batches must split by size."""
        words = {f"{'n' * 36}_{i:04d}" for i in range(1500)}
        self.commit({"a.py": next(iter(sorted(words))) + "\n"})
        self.assertEqual(repo.present(self.root, words, exclude=()), {next(iter(sorted(words)))})

    def test_non_ascii_rename_arrives_verbatim(self) -> None:
        self.commit({"café.py": "x = 1\n"})
        git(self.root, "mv", "café.py", "cafe2.py")
        git(self.root, "commit", "-q", "-m", "mv")
        rows = history.path_changes(self.root)
        self.assertEqual([(old, c.renamed_to) for old, c in rows], [("café.py", "cafe2.py")])

    def test_overlapping_patterns_are_all_found(self) -> None:
        self.commit({"a.py": "a_b_c = 1\n"})
        self.assertEqual(repo.present(self.root, {"a_", "a_b_"}, exclude=(), whole_word=False), {"a_", "a_b_"})

    def test_pcre_probe_sees_a_working_pcre(self) -> None:
        """Where `git grep -P` finds a committed match, the probe must say PCRE is there."""
        self.commit({"a.py": "x = 1\n"})
        if subprocess.run(["git", "-C", str(self.root), "grep", "-q", "-P", "x"],
                          env=repo.clean_env(self.root), check=False).returncode != 0:
            self.skipTest("this git has no PCRE")
        self.assertTrue(repo._has_pcre(self.root))

    def test_present_agrees_with_and_without_pcre(self) -> None:
        """One PCRE alternation must answer exactly as git's per-pattern -F -w search."""
        self.commit({"a.py": "get_user(x)\nuser_id = 1\nfoo.bar_baz\n# $weird.name otherXname\n"})
        words = {"get_user", "user", "user_id", "bar_baz", "bar", "baz", "missing", "get", "weird.name",
                 "other.name", "a_b"}
        if not repo._has_pcre(self.root):
            self.skipTest("this git has no PCRE")
        for whole_word, want in ((True, {"get_user", "user_id", "bar_baz", "weird.name"}),
                                 (False, {"get_user", "user", "user_id", "bar_baz", "bar", "baz", "get",
                                          "weird.name"})):
            with mock.patch.object(repo, "PRESENT_BATCH_BYTES", 12):
                pcre = repo.present(self.root, words, exclude=(), whole_word=whole_word)
                with mock.patch.object(repo, "_has_pcre", return_value=False):
                    plain = repo.present(self.root, words, exclude=(), whole_word=whole_word)
            self.assertEqual(pcre, plain)
            self.assertEqual(pcre, want)


@unittest.skipUnless(structure.available(), "docstrings are read with ast-grep")
class StaleParamTest(TempRepo):
    DOC = 'def load(path):\n    """Load it.\n\n    :param path: where\n    :param mode: how\n    """\n    return path\n'

    def audit(self, *args: str) -> dict:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root), *args])
        return json.loads(out.getvalue())

    def check(self, rng: str) -> dict:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["check", rng, "--json", "--root", str(self.root)])
        return json.loads(out.getvalue())

    def test_audit_reports_a_documented_parameter_the_function_lacks(self) -> None:
        self.commit({"src/io.py": self.DOC, "README.md": "# R\n"})
        got = [f for f in self.audit()["findings"] if f["kind"] == "stale-param"]
        self.assertEqual([(f["doc"], f["line"], f["text"], f["function"], f["certain"]) for f in got],
                         [("src/io.py", 5, "mode", "load", True)])
        self.assertEqual([f for f in self.audit("--no-comments")["findings"] if f["kind"] == "stale-param"], [])
        with mock.patch.object(structure, "available", return_value=False):
            self.assertEqual([f for f in self.audit()["findings"] if f["kind"] == "stale-param"], [])

    def test_check_blocks_the_change_that_makes_a_parameter_stale(self) -> None:
        self.commit({"src/io.py": self.DOC, "README.md": "# R\n"})
        self.commit({"src/io.py": self.DOC.replace("load(path)", "load(source)").replace("return path", "return source")})
        got = self.check("HEAD~1..HEAD")
        self.assertTrue(got["blocking"])
        self.assertEqual([(fl["text"], fl["reason"], fl["function"]) for fl in got["flags"]],
                         [("path", "param-gone", "load")])  # `mode`, stale before, stays quiet

    def test_check_blocks_a_new_doc_line_naming_no_parameter(self) -> None:
        self.commit({"src/io.py": self.DOC.replace("    :param mode: how\n", ""), "README.md": "# R\n"})
        self.commit({"src/io.py": self.DOC.replace(":param mode:", ":param mod:")})
        self.assertEqual([(fl["text"], fl["reason"]) for fl in self.check("HEAD~1..HEAD")["flags"]],
                         [("mod", "param-gone")])

    def test_check_passes_a_change_that_leaves_the_docstring_true(self) -> None:
        self.commit({"src/io.py": self.DOC.replace("    :param mode: how\n", ""), "README.md": "# R\n"})
        self.commit({"src/io.py": self.DOC.replace("load(path)", "load(path, mode)")})
        got = self.check("HEAD~1..HEAD")
        self.assertFalse(got["blocking"])
        self.assertEqual(got["flags"], [])


class BatchedGrepTest(TempRepo):
    def test_a_text_inside_a_longer_one_asked_with_it_still_finds_its_files(self) -> None:
        # `-o` reports one match per place, so `results.html` inside the reported
        # `change_list_results.html` once went unseen in app.py, and read as held only by
        # the comment in lib.py: whether it did turned on which other texts shared its batch.
        self.commit({"app.py": 'tag("admin/change_list_results.html")\n', "lib.py": "# results.html\n"})
        both = ["change_list_results.html", "results.html"]
        self.assertEqual(repo.word_files(self.root, both, None, [], whole_word=False)["results.html"],
                         {"app.py", "lib.py"})
        self.assertEqual(repo.literal_files(self.root, both, None, [])["results.html"], {"app.py", "lib.py"})

    def test_a_text_that_starts_a_longer_one_does_not_hide_it(self) -> None:
        # PCRE takes the first alternative that matches at a place, `-F` the longest: in
        # sorted order `ab` once hid `abc` in `abcd`, with PCRE only.
        self.commit({"a.py": "x = 'abcd'\n"})
        for pcre in (True, False) if repo._has_pcre(self.root) else (False,):
            with self.subTest(pcre=pcre), mock.patch.object(repo, "_has_pcre", return_value=pcre):
                self.assertEqual(repo.literal_files(self.root, ["ab", "abc"], None, []),
                                 {"ab": {"a.py"}, "abc": {"a.py"}})
                self.assertEqual(repo.word_files(self.root, ["ab", "abc"], None, [], whole_word=False)["abc"],
                                 {"a.py"})

    def test_an_empty_literal_does_not_blank_its_batch(self) -> None:
        self.commit({"a.py": "x = 'abc'\n"})
        self.assertEqual(repo.literal_files(self.root, ["", "abc"], None, []).get("abc"), {"a.py"})

    def test_literals_take_one_pcre_alternation_where_git_has_pcre(self) -> None:
        # One `-P` per batch, never `-F -f`: see `literal_files`.
        self.commit({"a.py": "x = 1\n"})
        if not repo._has_pcre(self.root):
            self.skipTest("this git has no PCRE")
        real = repo._git
        seen: list[tuple[str, ...]] = []

        def spy(root: Path, *args: str, **kw: object) -> bytes:
            seen.append(args)
            return real(root, *args, **kw)
        with mock.patch.object(repo, "_git", spy):
            repo.literal_files(self.root, ['"a"', '"b"'], None, [])
        greps = [a for a in seen if a[0] == "grep"]
        self.assertTrue(greps)
        self.assertTrue(all("-P" in a and "-F" not in a for a in greps), greps)

    def test_many_batches_find_what_one_batch_does(self) -> None:
        words = [f"name_{i:03d}" for i in range(130)]
        self.commit({"a.py": "\n".join(f'{w} = "{w}"' for w in words[::2]) + "\n", "b.txt": words[3] + "\n"})
        one = repo.word_files(self.root, words, None, [])
        lit = repo.literal_files(self.root, [f'"{w}"' for w in words], None, [])
        with mock.patch.object(repo, "ONLY_MATCHING_BATCH", 7):
            self.assertEqual(repo.word_files(self.root, words, None, []), one)
            self.assertEqual(repo.literal_files(self.root, [f'"{w}"' for w in words], None, []), lit)
        self.assertEqual(len(one), 66)
        self.assertEqual(one[words[3]], {"b.txt"})

    def test_a_failed_batch_reaches_the_caller(self) -> None:
        real = repo._git

        def fail_one(root: Path, *args: str, **kw: object) -> bytes:
            if "name_050" in str(kw.get("stdin")):
                raise repo.RepoError("planted")
            return real(root, *args, **kw)
        self.commit({"a.py": "x = 1\n"})
        with mock.patch.object(repo, "ONLY_MATCHING_BATCH", 5), mock.patch.object(repo, "_git", fail_one), \
                mock.patch.object(repo, "_has_pcre", return_value=False):
            with self.assertRaisesRegex(repo.RepoError, "planted"):
                repo.word_files(self.root, [f"name_{i:03d}" for i in range(100)], None, [])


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

    def test_history_docs_are_counted_and_read_on_request(self) -> None:
        self.commit({"CHANGELOG.md": "- Speeds up `old_name`.\n"})
        _, out, _ = self.run_cli("audit", "--all")
        self.assertIn("Left out 1 history docs", out)
        self.assertNotIn("CHANGELOG.md:", out)
        _, out, _ = self.run_cli("audit", "--all", "--json")
        self.assertEqual(json.loads(out)["history_left_out"], ["CHANGELOG.md"])
        _, out, _ = self.run_cli("audit", "--all", "--history")
        self.assertNotIn("Left out", out)
        self.assertIn("CHANGELOG.md:1", out)
        code, out, _ = self.run_cli("check", "HEAD~1..HEAD", "--json", "--root", str(self.root))
        self.assertEqual((code, json.loads(out)["history_left_out"]), (0, ["CHANGELOG.md"]))

    def test_a_placeholder_name_is_never_certain_drift(self) -> None:
        self.commit({"c.py": "def foo():\n    pass\n\ndef my_live():\n    pass\n"})
        self.commit({"c.py": "def my_live():\n    pass\n"})
        self.commit({"c.py": "def my_live():\n    pass\n\ndef get_bar():\n    pass\n\ndef real_fn():\n    pass\n"})
        self.commit({"c.py": "def my_live():\n    pass\n"})
        self.commit({"docs/p.md": "Call `foo()`, `my_live()`, `your_func()`, `MyModel.save()` and `app1.views`.\n",
                     "docs/r.md": "Call `nowhere_x.bar`, `nowhere_y.foo` and `MySQLdb.connect`.\n",
                     "docs/q.md": "Call `get_bar()` and `foo.real_fn()`.\n"})
        out = self.run_cli("audit", "--all", "--json", "--unknown")[1]
        found = json.loads(out)["findings"]
        rows = sorted((f["text"], f["kind"], f["certain"]) for f in found if f["doc"] == "docs/p.md")
        self.assertEqual(rows, [("foo()", "placeholder-name", False)])
        # A real name shaped like one, or a placeholder holding a real removed name, still drifted.
        self.assertEqual(sorted((f["text"], f["kind"], f["missing"], f["certain"]) for f in found if f["doc"] == "docs/q.md"),
                         [("foo.real_fn()", "removed-name", "real_fn", True), ("get_bar()", "removed-name", "get_bar", True)])
        # A placeholder tail on an unknown head, or a real name starting `My`, stays unknown.
        self.assertEqual(sorted((f["text"], f["kind"]) for f in found if f["doc"] == "docs/r.md"),
                         [("MySQLdb.connect", "unknown-name"), ("nowhere_x.bar", "unknown-name"),
                          ("nowhere_y.foo", "placeholder-name")])
        text = self.run_cli("audit", "--all")[1]
        self.assertIn("A placeholder name (foo, your_x, app1) the code once held", text)
        self.assertIn("foo left the code in", text)

    def test_a_doc_citing_its_removal_commits_issue_is_noted(self) -> None:
        self.commit({"b.py": "def gone_fn():\n    pass\n"})
        self.commit({"b.py": "x = 2\n"}, "Drop the helper (#4321)")
        self.commit({"docs/i.md": "`gone_fn` went away in #4321.\n\n`gone_fn` once lived here, see #99.\n"})
        got = json.loads(self.run_cli("audit", "--all", "--json")[1])
        rows = sorted((f["line"], f["noted"], f["certain"]) for f in got["findings"] if f["doc"] == "docs/i.md")
        self.assertEqual(rows, [(1, True, False), (3, False, True)])

    def test_removal_note_drift_is_reported_apart(self) -> None:
        self.commit({"docs/up.md": "`old_name` is removed.\n"})
        _, out, _ = self.run_cli("audit", "--all")
        self.assertIn("Drift a removal note cites", out)
        self.assertIn("docs/up.md:1", out)
        _, out, _ = self.run_cli("audit", "--all", "--json")
        rows = {(f["doc"], f["certain"], f["noted"]) for f in json.loads(out)["findings"]}
        self.assertEqual(rows, {("README.md", True, False), ("docs/up.md", False, True)})

    def test_relative_paths_resolve_from_root(self) -> None:
        """Like `git -C`: with --root, `README.md` is the repository's, whatever the shell's directory."""
        code, out, _ = self.run_cli("audit", "README.md")
        self.assertEqual(code, 0)
        self.assertIn("1 docs", out)
        self.assertIn("README.md:1", out)

    def test_scope_lists_rules_and_explains_paths(self) -> None:
        self.commit({"CHANGELOG.md": "- `old_name`\n", "blog/post.md": "`old_name`\n", "ex/a.md": "`old_name`\n",
                     ".gitattributes": "blog/** -gage-history\nex/** gage-ignore\n"})
        code, out, _ = self.run_cli("scope", "--root", str(self.root))
        self.assertEqual(code, 0)
        self.assertRegex(out, r"\*\*/blog/\*\* +gage-history")
        self.assertIn("Here, of 4 docs: 2 read, 1 history, 1 ignored, 0 third-party", out)
        _, out, _ = self.run_cli("scope", "--root", str(self.root), ".")
        rows = {line.split()[1]: line.split()[0] for line in out.splitlines()}
        self.assertEqual(rows, {"CHANGELOG.md": "history", "blog/post.md": "read", "ex/a.md": "ignored",
                                "README.md": "read"})
        self.assertIn("-gage-history overrides", out)
        # Named, each is read, as `gage audit CHANGELOG.md ex` would read it.
        _, out, _ = self.run_cli("scope", "--root", str(self.root), "CHANGELOG.md", "ex")
        self.assertEqual([line.split()[0] for line in out.splitlines()], ["read", "read"])
        self.assertIn("named on the command line", out)
        (self.root / "loose.md").write_text("x\n", encoding="utf-8")
        _, out, _ = self.run_cli("scope", "--root", str(self.root), "loose.md")
        self.assertIn("loose.md (untracked", out)
        self.commit({"memory/archive/old.md": "`old_name`\n"}, "archive")
        _, out, _ = self.run_cli("scope", "--root", str(self.root), "memory/archive/old.md")
        self.assertIn("under an archive/ directory", out)
        _, out, _ = self.run_cli("audit", "--all", "--json")
        self.assertEqual(sorted(f["doc"] for f in json.loads(out)["findings"]), ["README.md", "blog/post.md"])

    def test_check_reads_attributes_from_the_commit_it_checks(self) -> None:
        self.commit({"notes/x.md": "See `old_name`.\n", ".gitattributes": "notes/** gage-history\n"})
        (self.root / ".gitattributes").write_text("", encoding="utf-8")  # an unstaged edit
        code, out, _ = self.run_cli("check", "HEAD~1..HEAD", "--json", "--root", str(self.root))
        self.assertEqual((code, json.loads(out)["flags"]), (0, []))
        _, out, _ = self.run_cli("audit", "--all", "--json")
        self.assertIn("notes/x.md", {f["doc"] for f in json.loads(out)["findings"]})

    def test_staged_check_reads_attributes_from_the_index(self) -> None:
        self.commit({"notes/x.md": "Intro.\n"})
        (self.root / ".gitattributes").write_text("notes/** gage-history\n", encoding="utf-8")
        (self.root / "notes/x.md").write_text("Intro.\nSee `old_name`.\n", encoding="utf-8")
        git(self.root, "add", "-A")
        (self.root / ".gitattributes").write_text("", encoding="utf-8")  # unstaged: must not count
        code, out, _ = self.run_cli("check", "--json", "--root", str(self.root))
        self.assertEqual((code, json.loads(out)["flags"]), (0, []))
        git(self.root, "add", "-A")  # now the index has no attribute, so the added line blocks
        code, out, _ = self.run_cli("check", "--json", "--root", str(self.root))
        self.assertEqual(code, 1)

    def test_path_outside_the_repository(self) -> None:
        code, _, err = self.run_cli("audit", "/")
        self.assertEqual(code, 2)
        self.assertIn("outside the repository", err)
        self.assertIn("--root", err)

    def test_an_untracked_doc_is_named_not_silently_skipped(self) -> None:
        (self.root / "new.md").write_text("Use `old_name`.\n", encoding="utf-8")
        code, out, err = self.run_cli("audit", str(self.root / "new.md"))
        self.assertEqual(code, 0)
        self.assertIn("new.md is not tracked by git", err)
        self.assertIn("No docs read", out)

    def test_a_missing_path_is_named(self) -> None:
        _, _, err = self.run_cli("audit", str(self.root / "gone.md"))
        self.assertIn("gone.md does not exist", err)

    def test_an_untracked_directory_and_an_ignored_file_get_their_own_notes(self) -> None:
        (self.root / "newd").mkdir()
        (self.root / "newd" / "x.md").write_text("Use `old_name`.\n", encoding="utf-8")
        (self.root / ".gitignore").write_text("private.md\n", encoding="utf-8")
        (self.root / "private.md").write_text("Use `old_name`.\n", encoding="utf-8")
        _, _, err = self.run_cli("audit", str(self.root / "newd"), str(self.root / "private.md"))
        self.assertIn("newd holds no tracked files", err)
        self.assertIn("private.md is ignored by git", err)
        self.assertNotIn("git add` it", err)

    def test_a_name_that_only_prefixes_a_tracked_path_does_not_exist(self) -> None:
        _, _, err = self.run_cli("audit", str(self.root / "READ"))
        self.assertIn("READ does not exist", err)

    def test_the_note_keeps_json_output_clean(self) -> None:
        (self.root / "new.md").write_text("Use `old_name`.\n", encoding="utf-8")
        code, out, err = self.run_cli("audit", str(self.root / "new.md"), "--json")
        self.assertEqual(code, 0)
        json.loads(out)
        self.assertIn("not tracked by git", err)

    def test_a_tracked_path_gets_no_note(self) -> None:
        _, _, err = self.run_cli("audit", str(self.root / "README.md"), str(self.root))
        self.assertNotIn("not tracked", err)
        self.assertNotIn("does not exist", err)

    def test_not_a_repository(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(cli.main(["audit", "--all", "--root", d]), 2)
            self.assertIn("not inside a git repository", err.getvalue())


class LocketTest(TempRepo):
    """A Locket store's ledgers read as history and files outside its corpus as ignored,
    by asking `locket roles`; without a usable answer the built-in rules stand, with a note."""

    def setUp(self) -> None:
        super().setUp()
        self.commit({"a.py": "def old_name():\n    pass\n", "locket.json": "{}\n", "README.md": "Use `old_name`.\n",
                     "LOG.md": "Use `old_name`.\n", "host/state.md": "Use `old_name`.\n"})
        self.commit({"a.py": "x = 1\n"})
        self.bin = Path(self.tmp.name) / ".bin"
        self.bin.mkdir()
        locketroles.roles.cache_clear()
        self.addCleanup(locketroles.roles.cache_clear)
        self.addCleanup(scope.configure_locket, None, [])

    def answer(self, files: dict[str, str] | None = None, top: Path | None = None, **extra: object) -> None:
        """A fake `locket` that answers `roles ROOT --json` with this JSON, and fails otherwise."""
        body = {"version": 1, "root": str((top or self.root).resolve()), "trusted": True, "skipped": [],
                "files": {"README.md": "durable", "LOG.md": "ledger"} if files is None else files, **extra}
        (self.bin / "answer.json").write_text(json.dumps(body), encoding="utf-8")
        self.fake_locket(f'[ "$1" = roles ] && [ "$2" = "{self.root.resolve()}" ] && [ "$3" = --json ] || exit 9\n'
                         f'cat "{self.bin / "answer.json"}"')

    def fake_locket(self, body: str) -> None:
        exe = self.bin / "locket"
        exe.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        exe.chmod(0o755)

    def run_gage(self, *args: str) -> tuple[dict, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin"}), \
                redirect_stdout(out), redirect_stderr(err):
            cli.main([*args, "--json", "--root", str(self.root)])
        locketroles.roles.cache_clear()
        return json.loads(out.getvalue()), err.getvalue()

    def audit(self, *paths: str) -> tuple[set[str], str]:
        got, err = self.run_gage("audit", *(paths or ("--all",)))
        return {f["doc"] for f in got["findings"] if f["certain"]}, err

    def test_ledgers_are_history_and_non_corpus_docs_are_ignored(self) -> None:
        self.answer()
        docs, err = self.audit()
        self.assertEqual(docs, {"README.md"})
        self.assertIn("Locket store: 1 ledger read as history, 1 doc outside its corpus left out", err)
        # Naming a directory that holds only docs outside the store reads them, as naming vendor/x does.
        self.assertEqual(self.audit("host")[0], {"host/state.md"})

    def test_attributes_win_over_locket(self) -> None:
        self.answer()
        self.commit({".gitattributes": "host/** -gage-ignore\nLOG.md -gage-history\n"})
        self.assertEqual(self.audit()[0], {"README.md", "LOG.md", "host/state.md"})
        # An explicit history attribute on a doc outside the store makes it history, not ignored.
        self.commit({".gitattributes": "host/** gage-history\n"})
        got, _ = self.run_gage("audit", "--all")
        self.assertEqual(got["history_left_out"], ["LOG.md", "host/state.md"])

    def test_skipped_and_joined_files_are_placed(self) -> None:
        # A file Locket's walk passes over is still a doc; a store above the root keys from its own root.
        name = self.root.resolve().name
        self.answer({f"{name}/README.md": "durable", f"{name}/LOG.md": "ledger", "/elsewhere/x.md": "durable"},
                    top=self.root.parent, skipped=[str(self.root.resolve() / "host" / "state.md")])
        self.assertEqual(self.audit()[0], {"README.md", "host/state.md"})

    def test_skipped_files_may_come_root_relative(self) -> None:
        # Locket 0.16.1 lists skipped files relative to its root, as it lists `files`.
        self.answer(skipped=["host/state.md"])
        self.assertEqual(self.audit()[0], {"README.md", "host/state.md"})

    def test_a_walk_cut_short_reads_by_the_built_in_rules(self) -> None:
        # A store past Locket's size limit gets roles for part of it: no answer beats half of one.
        self.answer(complete=False)
        docs, err = self.audit()
        self.assertEqual(docs, {"README.md", "LOG.md", "host/state.md"})
        self.assertIn("stopped at its size limit", err)

    def test_a_check_at_a_commit_never_leaves_out_a_doc_the_work_tree_lost(self) -> None:
        self.commit({"README.md": None})
        self.answer({"LOG.md": "ledger"})
        got, _ = self.run_gage("check", "HEAD~2..HEAD~1")
        self.assertIn("README.md", {f["doc"] for f in got["flags"]})

    def test_without_a_usable_answer_the_built_in_rules_stand(self) -> None:
        everything = {"README.md", "LOG.md", "host/state.md"}
        cases = [("", "`locket` is not on PATH"),
                 ("echo 'usage: locket <command>' >&2; echo \"locket: unknown command 'roles'\" >&2; exit 2",
                  "this Locket has no `roles`"),
                 ("echo 'no corpus matches x' >&2; exit 1", "`locket roles` failed (no corpus matches x)"),
                 ("echo not json", "unreadable JSON")]
        for body, note in cases:
            if body:
                self.fake_locket(body)
            docs, err = self.audit()
            self.assertEqual((docs, note in err), (everything, True), body)
        for extra, note in (({"trusted": False}, "locket.json is not trusted"),
                            ({"version": 2}, "a shape this Gage does not read")):
            self.answer(**extra)
            docs, err = self.audit()
            self.assertEqual((docs, note in err), (everything, True), extra)


class WhereTest(TempRepo):
    """`--where` narrows audit and scope to docs whose front matter says so, prints what it
    selected on every run, holds unjudgeable docs in doubt, and refuses an empty selection
    with its cause."""

    def setUp(self) -> None:
        super().setUp()
        self.commit({"a.py": "def old_name():\n    pass\n",
                     "docs/help.md": "---\ncategory: helpers\n---\nUse `old_name`.\n",
                     "docs/guide.md": "---\ncategory: guides\n---\nUse `old_name`.\n",
                     "docs/odd.md": "---\ncategory:\n  name: helpers\n---\nUse `old_name`.\n",
                     "CHANGELOG.md": "---\ncategory: notes\n---\nUse `old_name`.\n"})
        self.commit({"a.py": "x = 1\n"})

    def gage(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main([*args, "--root", str(self.root)])
        return code, out.getvalue(), err.getvalue()

    def test_audit_reads_only_the_selected_docs_and_says_so(self) -> None:
        code, out, _ = self.gage("audit", "--all", "--where", "category=helpers")
        self.assertEqual(code, 0)
        self.assertIn("Selected 1 doc where category=helpers (of 3 in scope; 1 in doubt)", out)
        self.assertIn("docs/odd.md  category has a value Gage cannot compare", out)
        self.assertIn("docs/help.md:4", out)
        self.assertNotIn("docs/guide.md", out)
        got = json.loads(self.gage("audit", "--all", "--json", "--where", "category=helpers")[1])
        self.assertEqual({f["doc"] for f in got["findings"]}, {"docs/help.md"})
        self.assertEqual((got["selection"]["selected"], got["selection"]["in_scope"]), (1, 3))
        self.assertIsNone(json.loads(self.gage("audit", "--all", "--json")[1])["selection"])

    def test_plan_and_scope_preview_the_selection(self) -> None:
        _, out, _ = self.gage("audit", "--all", "--plan", "--where", "category=guides")
        self.assertEqual(out.splitlines()[0], "gage audit would read 1 docs under " + str(self.root.resolve()))
        self.assertIn("  docs/guide.md", out)
        _, out, _ = self.gage("scope", "docs", "--where", "category=helpers", "--where", "category=guides")
        self.assertIn("selected     docs/guide.md", out)
        self.assertIn("selected     docs/help.md", out)

    def test_an_empty_selection_fails_with_its_cause(self) -> None:
        # docs/odd.md is in doubt for any category, so a selection with it is never empty.
        code, out, _ = self.gage("audit", "--all", "--where", "category=nope")
        self.assertEqual(code, 0)
        self.assertIn("Selected 0 docs where category=nope (of 3 in scope; 1 in doubt)", out)
        code, _, err = self.gage("audit", "--all", "--exclude", "docs/odd.md", "--where", "category=nope")
        self.assertEqual(code, 2)
        self.assertIn("category has: guides, helpers", err)
        _, _, err = self.gage("audit", "--all", "--exclude", "docs/odd.md", "--where", "category=notes")
        self.assertIn("1 doc matches category=notes, but scope leaves it out (history: 1)", err)
        # The cause is the first rule that leaves the doc out, in the order a run applies them.
        _, _, err = self.gage("audit", "docs", "--history", "--exclude", "docs/odd.md", "--where", "category=notes")
        self.assertIn("scope leaves it out (outside the paths named: 1)", err)
        _, _, err = self.gage("audit", "--all", "--history", "--exclude", "docs/odd.md", "--exclude", "CHANGELOG.md",
                              "--where", "category=notes")
        self.assertIn("scope leaves it out (--exclude: 1)", err)
        _, _, err = self.gage("audit", "--all", "--history", "--only", "docs/*", "--exclude", "docs/odd.md",
                              "--where", "category=notes")
        self.assertIn("scope leaves it out (--only: 1)", err)
        self.commit({"vendor/lib/README.md": "---\ncategory: vendored\n---\nHi.\n"})
        _, _, err = self.gage("audit", "--all", "--exclude", "docs/odd.md", "--where", "category=vendored")
        self.assertIn("scope leaves it out (third-party: 1)", err)
        code, _, err = self.gage("scope", "--where", "kind=x")
        self.assertEqual((code, "no doc in scope has kind" in err), (2, True))
        code, out, err = self.gage("audit", "--all", "--exclude", "docs/odd.md", "--where", "category=nope", "--allow-empty")
        self.assertEqual(code, 0)
        self.assertIn("--allow-empty passes it", err)
        self.assertIn("Selected 0 docs", out)

    def test_a_bad_flag_is_a_usage_error(self) -> None:
        for spec in ("category", "seo.title=x"):
            self.assertEqual(self.gage("audit", "--all", "--where", spec)[0], 2, spec)
        for args in (("scope", "docs", "--mark", "read", "--dry-run", "--where", "category=x"),
                     ("scope", "--allow-empty"), ("audit", "--all", "--allow-empty")):
            self.assertEqual(self.gage(*args)[0], 2, args)

    def test_a_ci_run_with_where_needs_no_all(self) -> None:
        with mock.patch("sys.stdin.isatty", return_value=False):
            self.assertEqual(self.gage("audit", "--where", "category=helpers")[0], 0)

    def test_unreadable_docs_and_blocks_are_named(self) -> None:
        (self.root / "docs" / "link.md").symlink_to("help.md")
        self.commit({"docs/toml.md": "+++\ntitle = \"x\"\n+++\nHi.\n"})
        _, out, _ = self.gage("audit", "--all", "--where", "category=helpers")
        self.assertIn("docs/link.md  could not be read: a symlink, never followed", out)
        self.assertIn("Front matter Gage could not read, naming no selected key: docs/toml.md", out)


class WhereCheckTest(TempRepo):
    """`check --where` reads the selection on both sides of the change and checks their
    union, blocks on a doc it could not judge and on a change that empties the selection,
    and refuses a selection that matched on neither side."""

    def setUp(self) -> None:
        super().setUp()
        self.commit({"a.py": "def old_name():\n    pass\n",
                     "docs/help.md": "---\ncategory: helpers\n---\nUse `old_name`.\n",
                     "docs/guide.md": "---\ncategory: guides\n---\nHello.\n"})

    def check(self, *args: str) -> tuple[int, dict, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["check", *args, "--json", "--root", str(self.root)])
        return code, json.loads(out.getvalue() or "{}"), err.getvalue()

    def flagged(self, *args: str) -> tuple[int, set[str]]:
        code, got, _ = self.check(*args)
        return code, {f["doc"] for f in got["flags"] if f["blocking"]}

    def test_recategorising_a_doc_in_the_breaking_change_keeps_it_checked(self) -> None:
        self.commit({"a.py": "x = 1\n", "docs/help.md": "---\ncategory: guides\n---\nUse `old_name`.\n"})
        self.assertEqual(self.flagged("HEAD~1..HEAD", "--where", "category=helpers"), (1, {"docs/help.md"}))

    def test_a_doc_renamed_and_recategorised_is_followed(self) -> None:
        git(self.root, "mv", "docs/help.md", "docs/moved.md")
        self.commit({"a.py": "x = 1\n", "docs/moved.md": "---\ncategory: guides\n---\nUse `old_name`.\n"})
        self.assertEqual(self.flagged("HEAD~1..HEAD", "--where", "category=helpers"), (1, {"docs/moved.md"}))

    def test_the_selection_line_and_a_clean_pass(self) -> None:
        self.commit({"docs/guide.md": "---\ncategory: guides\n---\nHello again.\n"})
        code, got, _ = self.check("HEAD~1..HEAD", "--where", "category=guides")
        self.assertEqual((code, got["selection"]["selected"], got["docs"], got["blocking"]), (0, 1, 1, False))
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["check", "HEAD~1..HEAD", "--where", "category=guides", "--root", str(self.root)])
        self.assertIn("Selected 1 doc where category=guides (of 2 in scope)", out.getvalue())

    def test_a_change_that_removes_the_last_selected_doc_blocks(self) -> None:
        self.commit({"docs/help.md": None})
        code, got, _ = self.check("HEAD~1..HEAD", "--where", "category=helpers")
        self.assertEqual((code, got["emptied"], got["blocking"]), (1, True, True))
        code, got, err = self.check("HEAD~1..HEAD", "--where", "category=helpers", "--allow-empty")
        self.assertEqual((code, got["emptied"]), (0, False))
        self.assertIn("removes the last doc where category=helpers, and --allow-empty passes it", err)

    def test_a_selection_neither_side_matches_is_refused(self) -> None:
        self.commit({"docs/guide.md": "---\ncategory: guides\n---\nHi.\n"})
        code, _, err = self.check("HEAD~1..HEAD", "--where", "category=nope")
        self.assertEqual(code, 2)
        self.assertIn("category has: guides, helpers", err)

    def test_a_doc_in_doubt_on_either_side_blocks(self) -> None:
        self.commit({"docs/guide.md": "---\ncategory:\n  name: guides\n---\nHello.\n"})
        code, got, _ = self.check("HEAD~1..HEAD", "--where", "category=helpers")
        self.assertEqual((code, [d["doc"] for d in got["selection"]["doubt"]]), (1, ["docs/guide.md"]))
        self.commit({"docs/guide.md": "---\ncategory: guides\n---\nHello.\n"})
        code, got, _ = self.check("HEAD~1..HEAD", "--where", "category=helpers")
        self.assertEqual((code, got["selection"]["doubt"][0]["why"][:12]), (1, "at the base:"))

    def test_a_staged_rename_and_recategorise_is_followed(self) -> None:
        git(self.root, "mv", "docs/help.md", "docs/moved.md")
        (self.root / "a.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "docs/moved.md").write_text("---\ncategory: guides\n---\nUse `old_name`.\n", encoding="utf-8")
        git(self.root, "add", "-A")
        # A later unstaged edit must not change what the staged check sees.
        (self.root / "docs/moved.md").write_text("gone\n", encoding="utf-8")
        self.assertEqual(self.flagged("--where", "category=helpers"), (1, {"docs/moved.md"}))

    def test_renames_past_gits_rename_limit_are_still_followed(self) -> None:
        self.commit({"docs/s.md": "---\ncategory: helpers\n---\nStill here.\n",
                     **{f"o{n}.txt": f"other file {n}\n" * 20 for n in range(3)}})
        git(self.root, "config", "diff.renameLimit", "1")
        for n in range(3):
            git(self.root, "mv", f"o{n}.txt", f"p{n}.txt")
        git(self.root, "mv", "docs/help.md", "docs/moved.md")
        # Each rename also edits its file: git pairs exact renames before the limit applies.
        self.commit({"a.py": "x = 1\n", **{f"p{n}.txt": f"other file {n}\n" * 20 + "edited\n" for n in range(3)},
                     "docs/moved.md": "---\ncategory: guides\n---\nUse `old_name`.\n"})
        self.assertEqual(self.flagged("HEAD~1..HEAD", "--where", "category=helpers"), (1, {"docs/moved.md"}))

    def test_a_doc_judged_at_the_head_is_not_in_doubt_for_its_base(self) -> None:
        self.commit({"docs/guide.md": "---\ncategory:\n  name: guides\n---\nHello.\n"})
        self.commit({"docs/guide.md": "---\ncategory: helpers\n---\nHello.\n"})
        code, got, _ = self.check("HEAD~1..HEAD", "--where", "category=helpers")
        self.assertEqual((code, got["selection"]["doubt"], got["selection"]["selected"]), (0, [], 2))

    def test_doubt_is_not_also_an_emptied_selection(self) -> None:
        self.commit({"docs/help.md": None, "docs/guide.md": "---\ncategory:\n  name: guides\n---\nHello.\n"})
        code, got, _ = self.check("HEAD~1..HEAD", "--where", "category=helpers")
        self.assertEqual((code, got["emptied"], len(got["selection"]["doubt"])), (1, False, 1))

    def test_ignoring_the_last_selected_doc_empties_the_selection(self) -> None:
        # The base is read with the base's attributes, so the change that ignores the doc is caught.
        self.commit({".gitattributes": "docs/help.md gage-ignore\n"})
        code, got, _ = self.check("HEAD~1..HEAD", "--where", "category=helpers")
        self.assertEqual((code, got["emptied"]), (1, True))

    def test_a_symlinked_doc_is_in_doubt_never_followed(self) -> None:
        (self.root / "docs" / "link.md").symlink_to("help.md")
        self.commit({"docs/guide.md": "---\ncategory: guides\n---\nHi.\n"})
        code, got, _ = self.check("HEAD~1..HEAD", "--where", "category=helpers")
        self.assertEqual((code, [d["doc"] for d in got["selection"]["doubt"]]), (1, ["docs/link.md"]))

    def test_a_first_commit_and_a_merge_base_range(self) -> None:
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        fresh = Path(other.name)
        git(fresh, "init", "-q", "-b", "main")
        (fresh / "a.md").write_text("---\ncategory: helpers\n---\nHi.\n", encoding="utf-8")
        git(fresh, "add", "-A")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["check", "--where", "category=helpers", "--json", "--root", str(fresh)])
        self.assertEqual((code, json.loads(out.getvalue())["selection"]["selected"]), (0, 1))
        git(self.root, "checkout", "-q", "-b", "topic")
        self.commit({"a.py": "x = 1\n"})
        self.assertEqual(self.flagged("main...topic", "--where", "category=helpers"), (1, {"docs/help.md"}))
        self.assertEqual(self.check("main...topic", "--allow-empty")[0], 2)

    def test_staged_work_reads_the_index(self) -> None:
        (self.root / "a.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "docs/help.md").write_text("---\ncategory: guides\n---\nUse `old_name`.\n", encoding="utf-8")
        git(self.root, "add", "-A")
        self.assertEqual(self.flagged("--where", "category=helpers"), (1, {"docs/help.md"}))


class AgainstTest(TempRepo):
    """`--against REPO` resolves the docs' names and paths against another repository's code
    and history, for notes kept apart from the code they describe."""

    def setUp(self) -> None:
        super().setUp()
        self.commit({"notes/app.md": "Call `kept()` and `gone()` in `src/app.py`; `src/old.py` once held `gone()`. "
                                     "`nowhere()` never was.\n"})
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        self.app = Path(other.name)
        git(self.app, "init", "-q", "-b", "main")
        (self.app / "src").mkdir()
        (self.app / "src/app.py").write_text("def kept():\n    pass\n\ndef gone():\n    pass\n")
        (self.app / "src/old.py").write_text("x = 1\n")
        commit_all(self.app, "one")
        (self.app / "src/app.py").write_text("def kept():\n    pass\n")
        git(self.app, "rm", "-q", "src/old.py")
        commit_all(self.app, "two (#77)")

    def audit(self, *extra: str) -> tuple[int, dict]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["audit", "notes", "--json", "--root", str(self.root), *extra])
        return code, json.loads(out.getvalue() or "{}")

    def test_names_and_paths_resolve_against_the_other_repository(self) -> None:
        _, alone = self.audit()
        self.assertEqual({f["text"] for f in alone["findings"] if f["certain"]}, set())
        _, got = self.audit("--against", str(self.app))
        drift = {f["text"]: f["commit"] for f in got["findings"] if f["certain"]}
        head = git_out(self.app, "rev-parse", "HEAD")
        self.assertEqual(drift, {"gone()": head, "src/old.py": head})
        self.assertEqual({f["commit_repo"] for f in got["findings"] if f["certain"]}, {str(self.app.resolve())})
        self.assertNotIn("kept()", {f["text"] for f in got["findings"]})
        self.assertNotIn("src/app.py", {f["text"] for f in got["findings"]})
        self.assertEqual(got["against"], [str(self.app.resolve())])

    def test_an_issue_cited_beside_a_name_matches_the_other_repositorys_commit(self) -> None:
        self.commit({"notes/why.md": "`gone()` went away in #77.\n"})
        _, got = self.audit("--against", str(self.app))
        why = [(f["noted"], f["certain"]) for f in got["findings"] if f["doc"] == "notes/why.md"]
        self.assertEqual(why, [(True, False)])

    def test_a_path_both_hold_but_the_other_deleted_is_flagged_for_a_person(self) -> None:
        self.commit({"src/old.py": "x = 2\n", "mine.py": "y = 1\n",
                     "notes/more.md": "See `src/` and `mine.py`.\n"})
        _, got = self.audit("--against", str(self.app))
        shadowed = [(f["text"], f["commit"], f["commit_repo"], f["certain"])
                    for f in got["findings"] if f["kind"] == "shadowed-path"]
        self.assertEqual(shadowed, [("src/old.py", git_out(self.app, "rev-parse", "HEAD"), str(self.app.resolve()), False)])
        # A path both still hold, or that only this one ever held, is not ambiguous.
        self.assertFalse({"src/app.py", "src/", "mine.py"} & {f["text"] for f in got["findings"]})
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "notes", "--root", str(self.root), "--against", str(self.app)])
        self.assertIn("A path this repository holds, but the repository it is audited against deleted", out.getvalue())
        self.assertIn("this repository holds it; in the other it was deleted", out.getvalue())

    def test_front_matter_names_the_repository_a_doc_resolves_against(self) -> None:
        """`gage-against` in a doc's front matter does for that doc what --against does for
        a run, and wins over it; every value Gage refuses is named, never skipped."""
        rel = Path(os.path.relpath(self.app, self.root / "notes"))
        self.commit({"notes/app.md": f"---\ngage-against: {rel}\n---\nCall `kept()` and `gone()`.\n",
                     "notes/self.md": f"---\ngage-against: {os.path.relpath(self.root, self.root / 'notes')}\n---\nHi.\n",
                     "notes/inner.md": f"---\ngage-against: {self.app / 'src'}\n---\nHi.\n",
                     "notes/none.md": "---\ngage-against: ~/no-such-repo-for-gage\n---\nHi.\n",
                     "notes/plain.md": "Call `gone()`.\n"})
        _, got = self.audit()
        head = git_out(self.app, "rev-parse", "HEAD")
        drift = {(f["doc"], f["text"]): f["commit"] for f in got["findings"] if f["certain"]}
        self.assertEqual(drift, {("notes/app.md", "gone()"): head})
        self.assertEqual(got["against_docs"], {"notes/app.md": [str(self.app.resolve())]})
        errors = "\n".join(got["against_errors"])
        for doc, why in (("self.md", "the repository being audited"), ("inner.md", "name its top directory"),
                         ("none.md", "is not a directory")):
            self.assertIn(f"notes/{doc}: gage-against", errors)
            self.assertIn(why, errors)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "notes", "--root", str(self.root)])
        self.assertIn("1 doc resolved against the places their front matter names (gage-against)", out.getvalue())
        self.assertIn("Not resolved against: notes/none.md", out.getvalue())
        # Front matter wins over --against: a doc naming its own repository keeps it.
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        git(Path(other.name), "init", "-q", "-b", "main")
        _, both = self.audit("--against", other.name)
        self.assertEqual({(f["doc"], f["text"]) for f in both["findings"] if f["certain"]}, {("notes/app.md", "gone()")})

    def elsewhere(self) -> Path:
        """A directory outside the audited repository."""
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return Path(d.name)

    def test_every_against_target_counts_and_a_plain_directory_is_never_dated(self) -> None:
        """Several --against targets all resolve, none silently dropped; a directory no
        repository tracks, like an installed package, holds names without history."""
        installed = self.elsewhere() / "Cellar" / "lib"
        installed.mkdir(parents=True)
        (installed / "hooks.py").write_text("def nowhere():\n    pass\n")
        _, got = self.audit("--against", str(self.app), "--against", str(installed))
        self.assertEqual(got["against"], [str(self.app.resolve()), str(installed.resolve())])
        kinds = {f["text"]: f["kind"] for f in got["findings"]}
        self.assertNotIn("nowhere()", kinds)  # held by the plain directory
        self.assertEqual(kinds.get("gone()"), "removed-name")  # dated by the repository
        _, twice = self.audit("--against", str(self.app), "--against", str(self.app))
        self.assertEqual(twice["against"], [str(self.app.resolve())])

    def test_a_directory_its_repository_ignores_is_plain(self) -> None:
        """Homebrew's Cellar sits inside a repository that ignores it."""
        brew = self.elsewhere()
        (brew / "Cellar" / "pkg").mkdir(parents=True)
        git(brew, "init", "-q", "-b", "main")
        (brew / ".gitignore").write_text("/Cellar/\n")
        commit_all(brew, "brew")
        (brew / "Cellar" / "pkg" / "x.py").write_text("def nowhere():\n    pass\n")
        code, got = self.audit("--against", str(brew / "Cellar" / "pkg"))
        self.assertEqual(code, 0)
        self.assertNotIn("nowhere()", {f["text"] for f in got["findings"]})

    def test_front_matter_may_name_several_places(self) -> None:
        installed = self.elsewhere()
        (installed / "x.py").write_text("def nowhere():\n    pass\n")
        self.commit({"notes/app.md": f"---\ngage-against:\n  - {self.app}\n  - {installed}\n---\n"
                                     "Call `gone()` and `nowhere()`.\n"})
        _, got = self.audit()
        self.assertEqual(got["against_docs"], {"notes/app.md": [str(self.app.resolve()), str(installed.resolve())]})
        self.assertEqual({f["text"]: f["kind"] for f in got["findings"]}, {"gone()": "removed-name"})

    def test_the_repository_itself_and_a_subdirectory_are_refused(self) -> None:
        self.assertEqual(self.audit("--against", str(self.root))[0], 2)
        self.assertEqual(self.audit("--against", str(Path(self.tmp.name) / "nowhere"))[0], 2)
        self.assertEqual(self.audit("--against", str(self.app / "src"))[0], 2)

    def test_the_other_repositorys_history_and_code_answer_its_own_questions(self) -> None:
        # A dotted name it removed reads its history, never this repository's; a name its code
        # builds from parts reads as probably live.
        (self.app / "src/net.py").write_text("import httplib\n\nclass IncompleteRead:\n    pass\n")
        (self.app / "src/tools.py").write_text("def run():\n    pass\n\nNAME = \"tool_%s\" % run\n")
        commit_all(self.app, "three")
        (self.app / "src/net.py").write_text("import httplib\n")
        commit_all(self.app, "four")
        self.commit({"notes/net.md": "Catch `httplib.IncompleteRead`; call `tool_run()`.\n"})
        code, got = self.audit("--against", str(self.app))
        kinds = {f["text"]: f["kind"] for f in got["findings"] if f["doc"] == "notes/net.md"}
        self.assertEqual(code, 0)
        self.assertEqual(kinds.get("tool_run()"), "unknown-built")
        self.assertIn("httplib.IncompleteRead", kinds)

    def test_the_text_names_the_other_repository(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "notes", "--unknown", "--root", str(self.root), "--against", str(self.app)])
        self.assertIn(f"resolved against {self.app.resolve()} too", out.getvalue())
        self.assertIn("Never in this repository or the one it is audited against: another system's name", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "notes", "--plan", "--root", str(self.root), "--against", str(self.app)])
        self.assertIn(f"resolved against {self.app.resolve()} too", out.getvalue())


class ScopeWriteTest(TempRepo):
    def setUp(self) -> None:
        super().setUp()
        self.commit({"a.py": "def old_name():\n    pass\n", "blog/p.md": "Use `old_name`.\n",
                     ".gitattributes": "*.png binary\n"})
        self.commit({"a.py": "def new_name():\n    pass\n"})

    def scope(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["scope", *args, "--root", str(self.root)])
        return code, out.getvalue(), err.getvalue()

    def drift_docs(self) -> set[str]:
        out_io = io.StringIO()
        with redirect_stdout(out_io):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        return {f["doc"] for f in json.loads(out_io.getvalue())["findings"]}

    def test_mark_read_writes_a_block_that_git_and_audit_honour(self) -> None:
        self.assertEqual(self.drift_docs(), set())
        code, out, _ = self.scope("blog", "--mark", "read")
        self.assertEqual(code, 0)
        self.assertIn("+blog/** -gage-history -gage-ignore", out)
        text = (self.root / ".gitattributes").read_text(encoding="utf-8")
        self.assertTrue(text.startswith("*.png binary\n"))
        self.assertEqual(self.drift_docs(), {"blog/p.md"})
        code, out, _ = self.scope("blog", "--mark", "default")
        self.assertEqual((self.root / ".gitattributes").read_text(encoding="utf-8"), "*.png binary\n")
        self.assertEqual(self.drift_docs(), set())
        self.assertIn("Nothing to change.", self.scope("blog", "--mark", "default")[1])

    def test_dry_run_writes_nothing(self) -> None:
        code, out, _ = self.scope("blog", "--mark", "read", "--dry-run")
        self.assertIn("Dry run", out)
        self.assertEqual((self.root / ".gitattributes").read_text(encoding="utf-8"), "*.png binary\n")

    def test_an_overriding_attributes_file_is_reported(self) -> None:
        (self.root / ".git" / "info").mkdir(exist_ok=True)
        (self.root / ".git" / "info" / "attributes").write_text("blog/** gage-history\n", encoding="utf-8")
        _, _, err = self.scope("blog", "--mark", "read")
        self.assertIn("blog/x.md reads as history, not read: another attributes file overrides", err)

    def test_a_successful_write_warns_of_nothing(self) -> None:
        code, _, err = self.scope("blog", "--mark", "read")
        self.assertEqual((code, err), (0, ""))

    def test_user_file(self) -> None:
        target = self.root / "user-attrs"
        with mock.patch.object(repo, "user_attributes_file", return_value=target):
            code, out, _ = self.scope("**/blog/**", "--mark", "read", "--user")
        self.assertEqual(code, 0)
        self.assertIn("**/blog/** -gage-history -gage-ignore", target.read_text(encoding="utf-8"))

    def test_a_broken_block_is_refused_and_the_file_kept(self) -> None:
        broken = "a binary\n" + attrfile.BEGIN + "\nmine text\n"
        (self.root / ".gitattributes").write_text(broken, encoding="utf-8")
        code, _, err = self.scope("blog", "--mark", "read")
        self.assertEqual(code, 2)
        self.assertIn("no `# gage: end`", err)
        self.assertEqual((self.root / ".gitattributes").read_text(encoding="utf-8"), broken)

    def test_crlf_file_keeps_its_endings(self) -> None:
        (self.root / ".gitattributes").write_bytes(b"*.png binary\r\n")
        self.assertEqual(self.scope("blog", "--mark", "read")[0], 0)
        data = (self.root / ".gitattributes").read_bytes()
        self.assertTrue(data.startswith(b"*.png binary\r\n\r\n# gage: begin"))
        self.assertNotIn(b"\r\r", data)
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))

    def test_symlinked_gitattributes_is_refused_since_git_ignores_it(self) -> None:
        real = self.root / "attrs.real"
        real.write_bytes(b"*.png binary\n")
        (self.root / ".gitattributes").unlink()
        (self.root / ".gitattributes").symlink_to(real)
        code, _, err = self.scope("blog", "--mark", "read")
        self.assertEqual(code, 2)
        self.assertIn("symbolic link", err)
        self.assertEqual(real.read_bytes(), b"*.png binary\n")

    def test_a_new_file_is_readable_by_others(self) -> None:
        (self.root / ".gitattributes").unlink()
        old = os.umask(0o022)
        try:
            self.scope("blog", "--mark", "read")
        finally:
            os.umask(old)
        self.assertEqual((self.root / ".gitattributes").stat().st_mode & 0o777, 0o644)

    def test_root_and_missing_paths(self) -> None:
        self.scope(".", "--mark", "read")
        self.assertIn("\n** ", (self.root / ".gitattributes").read_text(encoding="utf-8"))
        code, _, err = self.scope("nope", "--mark", "read")
        self.assertEqual(code, 2)
        self.assertIn("does not exist", err)
        self.assertEqual(self.scope("not-yet/*/**", "--mark", "ignore")[0], 0)

    def test_unwritable_file_reports_without_a_traceback(self) -> None:
        with mock.patch.object(scopecmd, "_save", side_effect=cliutil.UsageError("cannot write x: Permission denied")):
            code, _, err = self.scope("blog", "--mark", "read")
        self.assertEqual((code, "Permission denied" in err), (2, True))

    def test_user_names_without_a_slash_are_refused(self) -> None:
        with mock.patch.object(repo, "user_attributes_file", return_value=self.root / "u"):
            code, _, err = self.scope("blog", "--mark", "read", "--user")
        self.assertEqual(code, 2)
        self.assertIn("**/blog/**", err)

    def test_edit_accepts_and_declines(self) -> None:
        class Tty(io.StringIO):
            def isatty(self) -> bool:
                return True

        def choose(rows):  # noqa: ANN001, ANN202
            next(r for r in rows if r.path == "blog/").choice = "read"
            return True

        def edit(confirmed: bool) -> tuple[int, str]:
            out, err = Tty(), io.StringIO()
            with mock.patch("sys.stdin.isatty", return_value=True), redirect_stdout(out), redirect_stderr(err), \
                    mock.patch.object(scopecmd.picker, "pick_curses", choose), \
                    mock.patch.object(scopecmd.picker, "pick_prompt", choose), \
                    mock.patch.object(scopecmd, "confirm", return_value=confirmed):
                code = cli.main(["scope", "--edit", "--root", str(self.root)])
            return code, err.getvalue()

        self.assertEqual(edit(False)[0], 3)
        self.assertEqual((self.root / ".gitattributes").read_text(encoding="utf-8"), "*.png binary\n")
        self.assertEqual(edit(True), (0, ""))
        self.assertIn("blog/** -gage-history -gage-ignore", (self.root / ".gitattributes").read_text(encoding="utf-8"))

    def test_awkward_names_mark_exactly_themselves_in_git(self) -> None:
        names = ["back\\slash.md", "!bang.md", "[draft].md", "sp ace.md", "#hash.md", "star*.md"]
        self.commit({n: "x\n" for n in names} | {"backslash.md": "x\n", "d.md": "x\n"})
        for n in names:
            with self.subTest(name=n):
                code, _, err = self.scope(n, "--mark", "ignore")
                self.assertEqual((code, err), (0, ""))
        got = repo.attributes(self.root, names + ["backslash.md", "d.md"], ("gage-ignore",))
        self.assertEqual({k for k, v in got.items() if v["gage-ignore"] == "set"}, set(names))

    def test_a_non_utf8_file_shows_its_diff_on_any_python(self) -> None:
        (self.root / ".gitattributes").write_bytes(b"# caf\xe9\n*.png binary\n")
        run = subprocess.run([sys.executable, str(Path(cli.__file__).parents[1] / "gage.py"), "scope", "blog",
                              "--mark", "read", "--dry-run", "--root", str(self.root)],
                             capture_output=True, env={**os.environ, "PYTHONIOENCODING": "utf-8:strict"}, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn(b"Dry run", run.stdout)

    def test_a_change_made_while_choosing_is_not_overwritten(self) -> None:
        def meddle(_: str) -> bool:
            (self.root / ".gitattributes").write_text("*.png binary\n*.jpg binary\n", encoding="utf-8")
            return True
        args = mock.Mock(dry_run=False)
        with mock.patch.object(scopecmd, "confirm", meddle), redirect_stdout(io.StringIO()):
            with self.assertRaises(cliutil.UsageError):
                scopecmd._write_attrs(args, self.root, self.root / ".gitattributes", {"blog/**": "read"}, set(), ask=True)
        self.assertEqual((self.root / ".gitattributes").read_text(encoding="utf-8"), "*.png binary\n*.jpg binary\n")

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_an_unwritable_directory_is_reported_not_raised(self) -> None:
        (self.root / ".gitattributes").unlink()
        self.root.chmod(0o555)
        try:
            code, _, err = self.scope("blog", "--mark", "read")
        finally:
            self.root.chmod(0o755)
        self.assertEqual(code, 2)
        self.assertIn("cannot write", err)
        self.assertEqual([p.name for p in self.root.glob(".gage-*")], [])

    def test_a_glob_is_written_as_typed(self) -> None:
        code, _, err = self.scope("docs/*/", "--mark", "ignore")
        self.assertEqual(code, 2)
        self.assertIn("matches no file in git", err)
        for bad in ("/docs/*", "../*.md"):
            with self.subTest(glob=bad):
                self.assertIn("relative to the repository", self.scope(bad, "--mark", "ignore")[2])
        self.assertEqual(self.scope("docs/*/x.md", "--mark", "ignore")[0], 0)
        self.assertIn("docs/*/x.md gage-ignore", (self.root / ".gitattributes").read_text(encoding="utf-8"))

    def test_usage_errors(self) -> None:
        self.assertEqual(self.scope("--edit", "blog")[0], 2)
        self.assertEqual(self.scope("blog", "--mark", "read", "--history")[0], 2)
        self.assertEqual(self.scope("--mark", "read")[0], 2)
        self.assertEqual(self.scope("--dry-run")[0], 2)
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = self.scope("--edit")
        self.assertEqual(code, 2)
        self.assertIn("--mark", err)


class AttributesFallbackTest(TempRepo):
    def test_old_git_without_source_reads_the_work_tree_and_warns(self) -> None:
        self.commit({"a.md": "x\n"})
        real = repo._git
        def old_git(root, *args, **kw):  # noqa: ANN001, ANN002, ANN003, ANN202
            if any(a.startswith("--source=") for a in args):
                raise repo.RepoError("error: unknown option `source=abc'")
            return real(root, *args, **kw)
        err = io.StringIO()
        with mock.patch.object(repo, "_git", old_git), redirect_stderr(err):
            got = repo.attributes(self.root, ["a.md"], ("gage-history",), rev="HEAD")
        self.assertEqual(got, {"a.md": {"gage-history": "unspecified"}})
        self.assertIn("2.40", err.getvalue())

    def test_other_failures_are_not_swallowed(self) -> None:
        self.commit({"a.md": "x\n"})
        with mock.patch.object(repo, "_git", side_effect=repo.RepoError("fatal: bad object")):
            with self.assertRaises(repo.RepoError):
                repo.attributes(self.root, ["a.md"], ("gage-history",), rev="HEAD")
        with mock.patch.object(repo, "_git", side_effect=repo.RepoError("unknown option `source'")):
            with self.assertRaises(repo.RepoError):
                repo.attributes(self.root, ["a.md"], ("gage-history",), rev=repo.INDEX)


class UnknownAndFormatTest(TempRepo):
    def audit(self, *args: str) -> str:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", *args, "--root", str(self.root)])
        return out.getvalue()

    def setUp(self) -> None:
        super().setUp()
        self.commit({"src/acme/client.py": "class Client:\n    pass\n",
                     "src/acme/errors.py": "class Gone(Exception):\n    pass\n",
                     "docs/api.md": "Use `acme.Client` and `acme.Mounts`; read `server.pem`; see `other_lib_name`.\n"
                                    "\n::: acme.Gone\n\n    ::: acme.Indented\n",
                     "docs/ref.adoc": "`acme.Client`\n"}, "one")

    def test_own_package_names_show_and_others_are_counted(self) -> None:
        out = self.audit("--all")
        self.assertIn("own package", out)
        self.assertIn("`acme.Mounts`", out)
        self.assertNotIn("other_lib_name", out)
        self.assertIn("--unknown lists them", out)
        kinds = {f["text"]: f["kind"] for f in json.loads(self.audit("--all", "--json"))["findings"]}
        self.assertEqual(kinds["server.pem"], "unknown-path")
        self.assertIn("other_lib_name", self.audit("--all", "--unknown"))

    def test_an_autodoc_directive_is_read(self) -> None:
        self.commit({"src/acme/errors.py": "\n"}, "drop Gone")
        out = self.audit("--all")
        self.assertIn("docs/api.md:3  `acme.Gone`", out)
        self.assertIn("`acme.Indented`", out)

    def test_unread_formats_follow_the_selection(self) -> None:
        self.commit({"vendor/lib/x.adoc": "x\n", "CHANGELOG.adoc": "x\n"}, "two")
        self.assertIn("Not read: 1 AsciiDoc doc (docs/ref.adoc)", self.audit("--all"))
        self.assertNotIn("Not read", self.audit("--all", "--exclude", "docs/**"))
        self.assertNotIn("Not read", self.audit("--only", "README.md"))
        self.assertIn("CHANGELOG.adoc", self.audit("--all", "--history"))

    def test_a_missing_path_under_a_real_directory_shows_unless_ignored(self) -> None:
        self.commit({".gitignore": "data/raw/\n", "data/keep.txt": "x\n",
                     "docs/data.md": "See `data/gone.csv` and `data/raw/a.csv`.\n"}, "two")
        kinds = {f["text"]: f["kind"] for f in json.loads(self.audit("--all", "--json"))["findings"]}
        self.assertEqual((kinds["data/gone.csv"], kinds["data/raw/a.csv"]), ("unknown-in-tree", "unknown-path"))

    def test_package_names_leave_out_tests_containers_and_dot_dirs(self) -> None:
        tracked = ["src/x.py", "src/acme/a.py", "tests/t.py", "scripts/s.py", ".github/x.py", "my-pkg/m.py",
                   "crates/foo-bar/src/lib.rs", "packages/vite/i.ts", "docs/conf.py"]
        self.assertEqual(resolve.packages(tracked), {"acme", "my_pkg", "foo_bar", "vite"})

    def test_unread_formats_are_named_and_never_called_clean(self) -> None:
        self.assertIn("Not read: 1 AsciiDoc doc ", self.audit("--all"))
        out = self.audit("docs/ref.adoc")
        self.assertIn("No docs read, so nothing was checked.", out)
        self.assertNotIn("No drift found", out)


class RuntimeBuiltTest(TempRepo):
    """Only a template that can produce a name, or literals a library joins, mark it built."""

    def test_a_bare_prefix_literal_no_longer_excuses_a_removal(self) -> None:
        self.commit({"app/files.py": "def get_storage_class():\n    pass\n\nstorage_class = 1\n",
                     "app/perms.py": "def f(kind, name):\n    if name.startswith(\"get_\"):\n"
                                     "        return \"get_%s_permissions\" % kind\n",
                     "docs/a.md": "Call `get_storage_class()`.\n"}, "one")
        self.commit({"app/files.py": "storage_class = 1\n"}, "drop")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["check", "HEAD~1..HEAD", "--root", str(self.root)])
        self.assertEqual(code, 1, out.getvalue())

    def test_joined_literals_mark_a_never_seen_metric_built(self) -> None:
        self.commit({"app/metrics.go": 'var c = Opts{Namespace: "acme", Subsystem: "queue", Name: "jobs_total"}\n',
                     "docs/a.md": "Watch `acme_queue_jobs_total` and `acme_queue_lost_total`.\n"}, "one")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        kinds = {f["text"]: f["kind"] for f in json.loads(out.getvalue())["findings"]}
        self.assertEqual(kinds, {"acme_queue_jobs_total": "unknown-built", "acme_queue_lost_total": "unknown-name"})

    def test_a_doc_example_excuses_a_name_only_the_doc_defines(self) -> None:
        self.commit({"app/s.py": "class Settings:\n    timeout = 1\n", "docs/a.md": "ok\n"}, "one")
        self.commit({"app/s.py": "class Settings:\n    pass\n",
                     "docs/a.md": ("```py\nclass Settings: pass\nclass Helper: pass\n```\n"
                                   "Set `Settings.timeout`; call `Helper.run()`.\n")}, "two")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--unknown", "--root", str(self.root)])
        self.assertEqual([f["text"] for f in json.loads(out.getvalue())["findings"]], ["Settings.timeout"])

    def test_a_module_that_lives_only_as_a_file_name_is_live(self) -> None:
        self.commit({"demo/sorting_animate.py": "print(1)\n", "build/list.txt": "sorting_animate\n",
                     "docs/a.md": "ok\n"}, "one")
        self.commit({"build/list.txt": "other\n", "docs/a.md": "Run `sorting_animate`.\n"}, "two")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertEqual(json.loads(out.getvalue())["findings"], [])

    def test_a_path_climbing_out_of_its_docs_directory_resolves_beside_it(self) -> None:
        (self.root / ".gitignore").write_text("*-key.json\n")
        self.commit({".gitignore": "*-key.json\n",
                     "notes/run/a.md": "Reads `../run-key.json`, `../missing.md` and `../../../x.json`.\n"}, "one")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertEqual(code, 0)
        self.assertEqual({f["text"]: f["kind"] for f in json.loads(out.getvalue())["findings"]},
                         {"../run-key.json": "unknown-path", "../missing.md": "unknown-in-tree",
                          "../../../x.json": "unknown-path"})

    def test_a_called_name_is_never_live_by_a_file_name(self) -> None:
        self.commit({"lib/api.py": "def test():\n    pass\n", "lib/test/data.py": "x = 1\n", "docs/a.md": "ok\n"}, "one")
        self.commit({"lib/api.py": "x = 2\n", "docs/a.md": "Run `test()`; see `lib.test`.\n"}, "two")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertIn("removed-name", [f["kind"] for f in json.loads(out.getvalue())["findings"]])

    def test_deleting_a_backup_removes_no_name(self) -> None:
        self.commit({"notes/a.md.bak-2026-08-06": "Uses `old_helper`.\n", "app/x.py": "x = 1\n", "docs/a.md": "ok\n"}, "one")
        self.commit({"notes/a.md.bak-2026-08-06": None, "docs/a.md": "Call `old_helper()`.\n"}, "two")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertEqual([f["kind"] for f in json.loads(out.getvalue())["findings"]], ["unknown-name"])

    def test_deleting_a_latex_doc_tree_removes_no_name(self) -> None:
        self.commit({"Doc/api.tex": "\\funcdesc{old_helper}\n", "app/x.py": "x = 1\n", "docs/a.md": "ok\n"}, "one")
        self.commit({"Doc/api.tex": None, "docs/a.md": "Call `old_helper()`.\n"}, "two")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--unknown", "--root", str(self.root)])
        self.assertEqual([f["kind"] for f in json.loads(out.getvalue())["findings"]], ["unknown-name"])

    def test_a_chunked_walk_dates_every_word_as_the_serial_walk_does(self) -> None:
        words = [f"name_{i}" for i in range(12)]
        for n in range(30):
            live = [w for i, w in enumerate(words) if (n // (i + 1)) % 2 == 0]
            self.commit({"app/x.py": "".join(f"{w} = 1\n" for w in live) + f"step = {n}\n"}, f"c{n}")
        self.commit({"app/x.py": "step = 99\n"}, "last")
        saved = (history.CHUNK, history.MAX_WALKERS)
        try:
            history.CHUNK, history.MAX_WALKERS = 10_000, 1   # one chunk, one walker: the serial walk
            serial = history.removals(self.root, words, [], None)
            for chunk, walkers in ((1, 8), (2, 3), (4, 16), (7, 2)):
                history.CHUNK, history.MAX_WALKERS = chunk, walkers
                self.assertEqual(history.removals(self.root, words, [], None), serial, (chunk, walkers))
        finally:
            history.CHUNK, history.MAX_WALKERS = saved
        self.assertEqual(set(serial), set(words))

    def test_a_gitignored_nested_repository_is_named(self) -> None:
        self.commit({".gitignore": "/api/\n", "docs/a.md": "ok\n"}, "one")
        git(self.root, "init", "-q", str(self.root / "api"))
        (self.root / ".gitignore").write_text("/api/\n/ws/\n")
        git(self.root, "init", "-q", str(self.root / "ws" / "proj"))
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            cli.main(["audit", "--all", "--root", str(self.root)])
        self.assertIn("leaves out 2 nested repositories (api/, ws/proj/)", err.getvalue())
        # Dependency trees, checkouts with a `.git` file, and repositories more than two levels
        # below an ignored directory are not projects of the workspace.
        (self.root / ".gitignore").write_text("/api/\n/ws/\n/node_modules/\n/wt/\n/deep/\n")
        git(self.root, "init", "-q", str(self.root / "node_modules" / "pkg"))
        (self.root / "wt").mkdir()
        (self.root / "wt" / ".git").write_text("gitdir: /elsewhere\n")  # a linked worktree
        git(self.root, "init", "-q", str(self.root / "deep" / "a" / "b" / "c"))
        git(self.root, "init", "-q", str(self.root / "deep" / "a" / "proj"))
        self.assertEqual(repo.ignored_repositories(self.root), ["api/", "deep/a/proj/", "ws/proj/"])

    def test_nested_reads_nested_code_and_docs(self) -> None:
        self.commit({".gitignore": "/api/\n", "app.py": "def held():\n    pass\n", "docs/a.md": "ok\n"}, "one")
        self.commit({"app.py": "x = 1\n", "docs/a.md": "Call `held()` in `api/svc.py`.\n"}, "two")
        api = self.root / "api"
        git(self.root, "init", "-q", str(api))
        (api / "svc.py").write_text("def held():\n    pass\n\ndef gone():\n    pass\n")
        (api / "README.md").write_text("ok\n")
        commit_all(api, "one")
        (api / "svc.py").write_text("def held():\n    pass\n")
        (api / "README.md").write_text("Call `gone()`.\n")
        commit_all(api, "two")

        def drifted(*extra: str) -> set[tuple[str, str]]:
            return {(f["doc"], f["text"]) for f in certain(*extra)}

        def certain(*extra: str) -> list[dict]:
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                cli.main(["audit", "--all", "--json", "--root", str(self.root), *extra])
            return [f for f in json.loads(out.getvalue())["findings"] if f["certain"]]
        self.assertIn(("docs/a.md", "held()"), drifted())
        self.assertEqual(drifted("--nested"), {("api/README.md", "gone()")})
        # A root doc naming what the nested repository removed is drift, dated by its history,
        # and every commit the nested repository holds is named as its own.
        self.commit({"docs/b.md": "See `gone()`.\n"}, "three")
        self.assertEqual({(f["doc"], f["text"], f["commit_repo"]) for f in certain("--nested")},
                         {("docs/b.md", "gone()", "api"), ("api/README.md", "gone()", "api")})
        text = io.StringIO()
        with redirect_stdout(text), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--nested", "--root", str(self.root)])
        self.assertIn(f"left the code in api@{git_out(api, 'rev-parse', 'HEAD')[:9]}", text.getvalue())
        self.assertEqual({f["commit_repo"] for f in certain()}, {None})
        # --where narrows the nested repository's docs too.
        (api / "README.md").write_text("---\ncategory: api\n---\nCall `gone()`.\n")
        commit_all(api, "three")
        self.assertEqual(drifted("--nested", "--where", "category=api"), {("api/README.md", "gone()")})
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--nested", "--where", "category=api", "--root", str(self.root)])
        self.assertEqual(json.loads(out.getvalue())["selection"]["selected"], 1)
        # --plan counts the nested repository's docs with the root's.
        def plan(*extra: str) -> str:
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                cli.main(["audit", "--all", "--plan", "--root", str(self.root), *extra])
            return out.getvalue()
        self.assertEqual(plan(), f"gage audit would read 2 docs under {self.root.resolve()}\n")
        self.assertEqual(plan("--nested"), f"gage audit would read 3 docs under {self.root.resolve()}\n")

    def test_check_nested_reads_nested_code_and_history(self) -> None:
        self.commit({".gitignore": "/api/\n", "docs/a.md": "ok\n"}, "one")
        api = self.root / "api"
        git(self.root, "init", "-q", str(api))
        (api / "svc.py").write_text("def held():\n    pass\n\ndef gone():\n    pass\n")
        commit_all(api, "one")
        (api / "svc.py").write_text("def held():\n    pass\n")
        commit_all(api, "two")
        (self.root / "docs/a.md").write_text("Call `held()` and `gone()` in `api/svc.py`.\n")
        git(self.root, "add", "-A")

        def check(*extra: str) -> tuple[int, set[tuple[str, bool]], str]:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["check", "--json", "--root", str(self.root), *extra])
            return code, {(f["text"], f["blocking"]) for f in json.loads(out.getvalue())["flags"]}, err.getvalue()
        code, flags, err = check()
        self.assertNotIn(("gone()", True), flags)   # alone, `gone()` was never seen here
        code, flags, err = check("--nested")
        self.assertEqual((code, flags), (1, {("gone()", True)}))

    def test_nested_repositories_read_their_own_sphinx_suffixes(self) -> None:
        # The nested conf.py makes `.txt` a doc there, so its mention is not code presence,
        # for the nested audit and for a root doc naming what the nested repository removed.
        self.commit({".gitignore": "/api/\n", "docs/a.md": "See `gone()`.\n"}, "one")
        api = self.root / "api"
        git(self.root, "init", "-q", str(api))
        (api / "svc.py").write_text("def gone():\n    pass\n")
        (api / "docs").mkdir()
        (api / "docs" / "conf.py").write_text('source_suffix = {".txt": "restructuredtext"}\n')
        (api / "docs" / "notes.txt").write_text("Old\n===\n")
        commit_all(api, "one")
        (api / "svc.py").write_text("x = 1\n")
        (api / "docs" / "notes.txt").write_text("Old\n===\n\nCall ``gone()``.\n")
        (api / "README.md").write_text("Call `gone()`.\n")
        commit_all(api, "two")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--nested", "--root", str(self.root)])
        got = {(f["doc"], f["text"]) for f in json.loads(out.getvalue())["findings"] if f["certain"]}
        self.assertEqual(got, {("docs/a.md", "gone()"), ("api/README.md", "gone()"), ("api/docs/notes.txt", "gone()")})

    def test_help_review_prints_and_text_output_points_to_it(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["help", "review"]), 0)
        self.assertIn("1. Prove the run can see drift", out.getvalue())
        self.commit({"app/x.py": "def gone():\n    pass\n", "docs/a.md": "ok\n"}, "one")
        self.commit({"app/x.py": "x = 1\n", "docs/a.md": "Call `gone()`.\n"}, "two")
        text, js = io.StringIO(), io.StringIO()
        with redirect_stdout(text), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--root", str(self.root)])
        with redirect_stdout(js), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertTrue(text.getvalue().rstrip().endswith("gage help review` turns these findings into a review."))
        json.loads(js.getvalue())  # the footer never enters JSON

    def test_joined_pieces_must_share_a_file(self) -> None:
        self.commit({"app/a.py": 'd = {"user": 1}\n', "app/b.py": 'e = {"count": 2}\n',
                     "docs/a.md": "See `user_count`.\n"}, "one")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertEqual([f["kind"] for f in json.loads(out.getvalue())["findings"]], ["unknown-name"])


class ForeignQualifierTest(TempRepo):
    """A lowercase qualifier naming no file that held the removed segment is another
    project's module: a person checks it. One that names such a file, or a class, blocks."""

    def check(self) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["check", "HEAD~1..HEAD", "--root", str(self.root)])
        return code, out.getvalue()

    audit = UnknownAndFormatTest.audit

    def setUp(self) -> None:
        super().setUp()
        self.commit({"vendored/http.py": "import httplib\n\nclass IncompleteRead:\n    pass\n",
                     "acme/api.py": "def send_request():\n    pass\n",
                     "acme/httpx.py": "class Timeout:\n    pass\n",
                     "acme/retry.py": "class RetryPolicy:\n    max_tries = 3\n",
                     "docs/a.md": "Catch `httplib.IncompleteRead`, `httpx.Timeout` and `RetryPolicy.max_tries`; "
                                  "call `client.send_request()`.\n"}, "one")

    def test_a_namesake_warns_and_the_qualifiers_own_file_or_a_class_blocks(self) -> None:
        self.commit({"vendored/http.py": "import httplib\n", "acme/httpx.py": "\n", "acme/api.py": "\n",
                     "acme/retry.py": "class RetryPolicy:\n    pass\n"}, "drop")
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("`httplib.IncompleteRead`  this change removes IncompleteRead, which no file named", out)
        block = out.split("Check by hand")[0]
        self.assertIn("`httpx.Timeout`", block)
        self.assertIn("`RetryPolicy.max_tries`", block)
        self.assertIn("`client.send_request()`", block)  # a variable, never imported: the repository's own
        self.assertIn("Drift under another project's module name: check by hand: 1", self.audit("--all"))

    def test_dropping_the_import_that_named_the_qualifier_warns(self) -> None:
        # The code's own alias for another project's module left; the doc means that module.
        self.commit({"acme/compat.py": "import http.client as httplib\n", "docs/c.md": "Catch `httplib.BadStatusLine`.\n"},
                    "alias")
        self.commit({"acme/compat.py": "import http.client\n", "vendored/http.py": "\n"}, "drop alias")
        code, out = self.check()
        self.assertIn("`httplib.BadStatusLine`", out.split("Check by hand")[-1])
        self.assertNotIn("`httplib.BadStatusLine`", out.split("Check by hand")[0])

    def test_check_names_unread_formats_and_qualifies_its_all_clear(self) -> None:
        self.commit({"docs/b.adoc": "x\n", "acme/other.py": "\n"}, "two")
        _, out = self.check()
        self.assertIn("Not read: 1 AsciiDoc doc (docs/b.adoc)", out)
        self.assertIn("This change adds no drift to the docs read.", out)


class CheckTest(TempRepo):
    def run_check(self, *args: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["check", *args, "--root", str(self.root)])
        return code, out.getvalue() + err.getvalue()

    def setUp(self) -> None:
        super().setUp()
        self.commit({"a.py": "def keep_name():\n    pass\n\ndef old_name():\n    pass\n",
                     "README.md": "Use `keep_name` and `old_name`.\n"}, "one")

    def test_clean_staged_change_passes(self) -> None:
        (self.root / "b.py").write_text("x = 1\n", encoding="utf-8")
        git(self.root, "add", "-A")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        self.assertIn("adds no drift", out)

    def test_a_change_reads_only_the_docs_it_can_make_false(self) -> None:
        """A doc goes false only when it changes or the code loses what it cites, so the
        rest are never read; GAGE_CHECK_READ_ALL reads them all, flagging the same."""
        self.commit({"pkg/helpers.py": "def helper_one():\n    pass\n",
                     "guide.md": "Call `keep_name`.\n", "paths.md": "See `pkg/helpers.py`.\n",
                     "mod.md": "Import `pkg.helpers`.\n", "other.md": "Nothing cited.\n",
                     "scripts/build.sh": "echo hi\n", "tools.py": "scripts = 'build.sh'\n",
                     "run.md": "Run `scripts/build.sh`.\n",
                     "loader.py": "CONFIG = 'config/site.yml'\n", "words.py": "config = site = yml = 1\n", "conf.md": "Edit `config/site.yml`.\n"}, "two")
        cases = {
            "docs only": ({"guide.md": "Call `keep_name` and `old_gone`.\n"}, {"guide.md"}),
            "a name removed": ({"a.py": "def keep_name():\n    pass\n"}, {"a.py", "README.md"}),
            "a file deleted": ({"pkg/helpers.py": None}, {"paths.md", "mod.md"}),
            "a path whose words live on": ({"scripts/build.sh": None}, {"run.md"}),
            "a doc renamed": ({"guide.md": None, "moved.md": "Call `keep_name`.\n"}, {"moved.md"}),
            "a quoted path dropped": ({"loader.py": "CONFIG = None\n"}, {"loader.py", "conf.md"}),
            "a still-held name": ({"a.py": "def keep_name():\n    pass\n\ndef old_name():\n    return 1\n"},
                                  {"a.py"}),
        }
        for label, (files, want) in cases.items():
            with self.subTest(label):
                for path, text in files.items():
                    if text is None:
                        git(self.root, "rm", "-q", "--cached", path)
                    else:
                        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
                        (self.root / path).write_text(text, encoding="utf-8")
                        git(self.root, "add", path)
                _, out = self.run_check("--json")
                got = json.loads(out)
                self.assertTrue(got["narrowed"])
                self.assertEqual(got["docs"], len(want & {"README.md", "guide.md", "paths.md", "mod.md",
                                                          "other.md", "moved.md", "run.md", "conf.md"}), label)
                with unittest.mock.patch.dict(os.environ, {check_mod.READ_ALL_ENV: "1"}):
                    _, full = self.run_check("--json")
                self.assertEqual(json.loads(full)["flags"], got["flags"], label)
                git(self.root, "reset", "-q", "--hard")

    def test_a_scope_change_reads_every_doc(self) -> None:
        (self.root / ".gitattributes").write_text("x/** gage-ignore\n", encoding="utf-8")
        git(self.root, "add", "-A")
        _, out = self.run_check("--json")
        self.assertFalse(json.loads(out)["narrowed"])

    def test_check_dates_added_names_in_recent_history_unless_asked_for_all(self) -> None:
        """A name never in the code would walk every commit, so check reads the newest
        CHECK_HISTORY; one removed before them warns, and --full-history blocks it."""
        from gagelib import check as check_mod
        self.commit({"a.py": "def keep_name():\n    pass\n"}, "drops old_name")
        for i in range(3):
            self.commit({f"n{i}.py": "x = 1\n"}, f"later {i}")
        (self.root / "guide.md").write_text("Call `old_name`.\n", encoding="utf-8")
        git(self.root, "add", "-A")
        old = check_mod.CHECK_HISTORY
        check_mod.CHECK_HISTORY = 2
        self.addCleanup(setattr, check_mod, "CHECK_HISTORY", old)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["check", "--json", "--root", str(self.root)])
        got = json.loads(out.getvalue())
        self.assertEqual((code, got["history_cut"]), (0, 2))
        # undated only because the walk stopped, never "never in this repository", and said on stderr
        self.assertEqual([f["reason"] for f in got["flags"]], ["added-unwindowed"])
        self.assertIn("not in the newest 2 commits", err.getvalue())
        code, text = self.run_check()
        self.assertIn("--full-history", text)
        code, out = self.run_check("--json", "--full-history")
        self.assertEqual((code, [f["reason"] for f in json.loads(out)["flags"]]), (1, ["cites-drift"]))
        check_mod.CHECK_HISTORY = 50
        code, out = self.run_check("--json")
        self.assertEqual((code, json.loads(out)["history_cut"]), (1, None))

    def test_ci_formats_carry_the_same_flags(self) -> None:
        import xml.etree.ElementTree as ET
        self.commit({"other.md": "Fine.\n"}, "two")
        (self.root / "a.py").write_text("def keep_name():\n    pass\n", encoding="utf-8")
        (self.root / "guide.md").write_text("Call `never_here`.\n", encoding="utf-8")
        git(self.root, "add", "-A")
        code, out = self.run_check("--format", "codequality")
        issues = json.loads(out)
        self.assertEqual(code, 1)
        self.assertEqual({(i["location"]["path"], i["location"]["lines"]["begin"], i["severity"], i["check_name"])
                          for i in issues},
                         {("README.md", 1, "blocker", "gage/removed-here"), ("guide.md", 1, "minor", "gage/added-unknown")})
        self.assertTrue(all("old_name" in i["description"] or "never_here" in i["description"] for i in issues))
        code, out = self.run_check("--format", "junit")
        suite = ET.fromstring(out)
        cases = {c.get("name"): c for c in suite.iter("testcase")}
        self.assertEqual((code, suite.get("failures")), (1, "1"))
        # a blocking flag is its own case, placed where a JUnit reporter annotates the diff
        failing = cases["README.md:1 `old_name`"]
        self.assertEqual((failing.get("file"), failing.get("line")), ("README.md", "1"))
        self.assertIn("old_name", failing.find("failure").get("message"))
        self.assertNotIn("README.md", cases)
        self.assertEqual((cases["guide.md"].get("file"), cases["guide.md"].get("line")), ("guide.md", None))
        self.assertIsNone(cases["guide.md"].find("failure"))
        self.assertIn("never_here", cases["guide.md"].find("system-out").text)
        self.assertNotIn("other.md", cases)  # cites nothing the change removed, so never read
        code, out = self.run_check("--format", "github")
        notes = [ln for ln in out.splitlines() if ln.startswith(("::error", "::warning"))]
        self.assertEqual(code, 1)
        self.assertEqual([ln.split("::")[1] for ln in notes],
                         ["error file=README.md,line=1,title=gage%3A removed-here",
                          "warning file=guide.md,line=1,title=gage%3A added-unknown"])
        self.assertIn("old_name", notes[0])
        self.assertIn("Blocking: 1", out)   # the text report follows, carrying every flag
        # with commands stopped around it, so nothing a doc quotes can act as one
        stop = next(ln for ln in out.splitlines() if ln.startswith("::stop-commands::"))
        token = stop.removeprefix("::stop-commands::")
        self.assertEqual(len(token), 32)
        self.assertLess(out.index(stop), out.index("Blocking: 1"))
        self.assertLess(out.index("Blocking: 1"), out.index(f"::{token}::"))

    def test_codequality_fingerprints_are_unique_and_formats_do_not_mix(self) -> None:
        (self.root / "guide.md").write_text("`nope_x`\n\n`nope_x`\n", encoding="utf-8")
        git(self.root, "add", "-A")
        _, out = self.run_check("--format", "codequality")
        issues = json.loads(out)
        self.assertEqual(len({i["fingerprint"] for i in issues}), 2)
        self.assertTrue(all(i["description"].startswith("`nope_x` ") and "  " not in i["description"] for i in issues))
        self.assertEqual(self.run_check("--json", "--format", "junit")[0], 2)

    def test_an_empty_change_reads_nothing_and_says_so_plainly(self) -> None:
        _, out = self.run_check()
        self.assertIn("This change adds no drift.", out)

    def test_staged_removal_blocks(self) -> None:
        (self.root / "a.py").write_text("def keep_name():\n    pass\n", encoding="utf-8")
        git(self.root, "add", "-A")
        code, out = self.run_check("--json")
        self.assertEqual(code, 1)
        flags = json.loads(out)["flags"]
        self.assertEqual([(f["text"], f["reason"]) for f in flags], [("old_name", "removed-here")])

    def test_bare_file_name_deleted_deep_warns_and_at_root_blocks(self) -> None:
        self.commit({"deploy/chart/values.yaml": "a: 1\n", "tasks.toml": "x = 1\n",
                     "docs/ops.md": "Edit `values.yaml`, then `tasks.toml`.\n"}, "two")
        git(self.root, "rm", "-q", "deploy/chart/values.yaml", "tasks.toml")
        code, out = self.run_check("--json")
        flags = {(f["text"], f["reason"], f["blocking"]) for f in json.loads(out)["flags"]}
        self.assertEqual(flags, {("values.yaml", "removed-unplaced", False), ("tasks.toml", "removed-here", True)})
        self.assertEqual(code, 1)

    def test_added_line_citing_a_bare_name_deleted_deep_warns(self) -> None:
        self.commit({"deploy/chart/values.yaml": "a: 1\n"}, "two")
        self.commit({"deploy/chart/values.yaml": None}, "three")
        (self.root / "docs").mkdir()
        (self.root / "docs/ops.md").write_text("Edit `values.yaml`.\n", encoding="utf-8")
        git(self.root, "add", "-A")
        code, out = self.run_check("--json")
        self.assertEqual([(f["text"], f["reason"]) for f in json.loads(out)["flags"]], [("values.yaml", "ambiguous-path")])
        self.assertEqual(code, 0)

    def test_unstaged_edits_are_not_judged(self) -> None:
        (self.root / "a.py").write_text("def keep_name():\n    pass\n", encoding="utf-8")
        self.assertEqual(self.run_check()[0], 0)

    def test_ranges(self) -> None:
        self.commit({"a.py": "def keep_name():\n    pass\n"}, "two")
        self.assertEqual(self.run_check("HEAD~1..HEAD")[0], 1)
        self.assertEqual(self.run_check("HEAD~1...HEAD")[0], 1)
        self.assertEqual(self.run_check("HEAD~1")[0], 1)
        # The old drift is the base now, so a later unrelated change passes.
        self.commit({"b.py": "y = 2\n"}, "three")
        self.assertEqual(self.run_check("HEAD~1..HEAD")[0], 0)

    def test_bad_range(self) -> None:
        code, out = self.run_check("no-such-ref..HEAD")
        self.assertEqual(code, 2)
        self.assertIn("no commit named 'no-such-ref'", out)


class CheckRewriteTest(CheckTest):
    """A removed name on a line the change rewrote warns only when the doc already cited it
    there and the words, not just the wrapping, changed."""

    def flags(self, files: dict[str, str | None], drop: str = "old_name") -> tuple[int, set[tuple[str, str]]]:
        files = {"a.py": "def keep_name():\n    pass\n"} | files if drop == "old_name" else files
        for rel, body in files.items():
            if body is None:
                git(self.root, "rm", "-q", rel)
                continue
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(body, encoding="utf-8")
        git(self.root, "add", "-A")
        code, out = self.run_check("--json")
        return code, {(f["text"], f["reason"]) for f in json.loads(out)["flags"]}

    def test_a_rewritten_line_keeping_the_name_warns(self) -> None:
        self.assertEqual(self.flags({"README.md": "Call `keep_name`, then `Hooks.old_name`.\n"}),
                         (0, {("Hooks.old_name", "removed-edited")}))

    def test_a_rewrapped_line_still_blocks(self) -> None:
        self.assertEqual(self.flags({"README.md": "Use `keep_name`\nand `old_name`.\n"}),
                         (1, {("old_name", "removed-here")}))

    def test_a_citation_of_another_owner_still_blocks(self) -> None:
        self.commit({"docs/x.md": "See `Other.old_name`.\n"}, "two")
        code, got = self.flags({"docs/x.md": "See `Policy.old_name` now.\n"})
        self.assertEqual(code, 1)
        self.assertIn(("Policy.old_name", "removed-here"), got)

    def test_an_untouched_line_still_blocks_when_another_is_edited(self) -> None:
        code, got = self.flags({"README.md": "Use `keep_name` and `old_name`.\nMore words.\n"})
        self.assertEqual((code, got), (1, {("old_name", "removed-here")}))

    def test_a_moved_doc_still_blocks(self) -> None:
        code, got = self.flags({"README.md": None, "docs/README.md": "Use `keep_name` and then `old_name`.\n"})
        self.assertEqual((code, got), (1, {("old_name", "removed-here")}))

    def test_a_deleted_path_on_a_rewritten_line_still_blocks(self) -> None:
        self.commit({"conf/app.yml": "a: 1\n", "docs/ops.md": "Edit `conf/app.yml`.\n"}, "two")
        code, got = self.flags({"conf/app.yml": None, "docs/ops.md": "Edit `conf/app.yml` first.\n"}, drop="")
        self.assertEqual((code, got), (1, {("conf/app.yml", "removed-here")}))


class CheckDiffTest(CheckTest):
    """The ways an added doc line could slip past the diff reader."""

    def stage(self, files: dict[str, str]) -> None:
        for rel, body in files.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(body, encoding="utf-8")
        git(self.root, "add", "-A")

    def drift_old_name(self) -> None:
        self.commit({"a.py": "def keep_name():\n    pass\n"}, "drop old_name")

    def reasons(self, *args: str) -> list[tuple[str, str]]:
        code, out = self.run_check("--json", *args)
        return [(f["doc"], f["reason"]) for f in json.loads(out)["flags"]]

    def test_added_line_citing_old_drift_blocks_in_awkward_paths(self) -> None:
        self.drift_old_name()
        docs = ["my docs/spa ce.md", 'q"uote.md', "NOTES.MD"]
        self.stage({d: "See `old_name`.\n" for d in docs})
        self.assertEqual(sorted(self.reasons()), sorted((d, "cites-drift") for d in docs))

    def test_user_diff_prefix_settings_change_nothing(self) -> None:
        self.drift_old_name()
        self.stage({"NOTES.md": "See `old_name`.\n"})
        for key in ("diff.mnemonicPrefix", "diff.noprefix"):
            git(self.root, "config", key, "true")
            self.assertEqual(self.reasons(), [("NOTES.md", "cites-drift")], key)
            git(self.root, "config", "--unset", key)

    def test_pure_doc_rename_adds_nothing(self) -> None:
        self.drift_old_name()
        git(self.root, "mv", "README.md", "GUIDE.md")
        self.assertEqual(self.reasons(), [])

    def test_added_unknown_warns_without_blocking(self) -> None:
        self.stage({"NEW.md": "Call `never_was_here`.\n"})
        code, out = self.run_check()
        self.assertEqual(code, 0)
        self.assertIn("never_was_here", out)

    def test_reads_the_hook_index_of_git_commit_a(self) -> None:
        """`git commit -a` hands its hook a temporary index inside .git; read that one."""
        self.drift_old_name()
        (self.root / "README.md").write_text("Use `keep_name`.\nAlso `old_name` again.\n", encoding="utf-8")
        tmp_index = self.root / ".git" / "next-index-test.lock"
        env = {**repo.scrubbed(), "GIT_INDEX_FILE": str(tmp_index)}
        subprocess.run(["git", "-C", str(self.root), "read-tree", "HEAD"], env=env, check=True)
        subprocess.run(["git", "-C", str(self.root), "add", "README.md"], env=env, check=True)
        with mock.patch.dict(os.environ, {"GIT_INDEX_FILE": ".git/next-index-test.lock"}), \
                mock.patch("os.getcwd", return_value=str(self.root)):
            self.assertEqual(self.reasons(), [("README.md", "cites-drift")])
        self.assertEqual(self.reasons(), [], "the real index holds no staged change")


class GithubCommandTest(unittest.TestCase):
    def test_github_notes_escape_what_would_end_a_property_or_a_line(self) -> None:
        from gagelib import report as report_mod
        self.assertEqual(report_mod._command("a:b,c%d\ne", prop=True), "a%3Ab%2Cc%25d%0Ae")
        self.assertEqual(report_mod._command("a:b,c%d\r\ne"), "a:b,c%25d%0D%0Ae")

    def test_xml_has_no_character_it_cannot_carry(self) -> None:
        import xml.etree.ElementTree as ET
        from gagelib import report as report_mod
        text = report_mod._xml("a\x00b\x1bc\td")
        self.assertEqual(text, "a\ufffdb\ufffdc\td")
        ET.fromstring(f"<x>{text}</x>")


class EntryPointTest(unittest.TestCase):
    def test_entry_point_is_executable(self) -> None:
        """The Homebrew formula symlinks gage.py onto PATH, so it must carry its exec bit."""
        entry = Path(__file__).resolve().parents[1] / "src" / "gage" / "gage.py"
        self.assertTrue(os.access(entry, os.X_OK), f"chmod +x {entry}")

    def test_short_version_flag(self) -> None:
        """-v prints the version, as it does for every Panoply piece."""
        for flag in ("-v", "--version"):
            out = io.StringIO()
            with redirect_stdout(out), self.assertRaises(SystemExit) as done:
                cli.main([flag])
            self.assertEqual((done.exception.code, out.getvalue().split()[0]), (0, "gage"), flag)

    def test_no_command_prints_help(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(cli.main([]), 2)
        self.assertIn("commands:", err.getvalue())
        self.assertIn("examples:", err.getvalue())


class FirstCommitTest(unittest.TestCase):
    def test_check_before_any_commit(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            git(root, "init", "-q", "-b", "main")
            (root / "README.md").write_text("Call `never_written`.\n", encoding="utf-8")
            git(root, "add", "-A")
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["check", "--root", d])
            self.assertEqual(code, 0, out.getvalue())
            self.assertIn("never_written", out.getvalue())


class ShallowCloneTest(TempRepo):
    """A shallow clone holds only its newest commits, so a name absent from them may have
    left the code before its oldest one: the report says "not in the last N commits", and
    says "never" only when it read the whole history."""

    def setUp(self) -> None:
        super().setUp()
        self.commit({"a.py": "def old_name():\n    pass\n"})
        self.commit({"a.py": "def new_name():\n    pass\n"})
        self.commit({"README.md": "Use `old_name` and `other_name`.\n"})

    def audit(self, root: Path, *args: str) -> str:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--unknown", *args, "--root", str(root)])
        return out.getvalue()

    def shallow(self, depth: int) -> Path:
        clone = Path(self.tmp.name + "-shallow")
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(clone)], check=False))
        subprocess.run(["git", "clone", "-q", f"--depth={depth}", f"file://{self.root}", str(clone)],
                       check=True, env=repo.clean_env(self.root))
        return clone

    def test_full_history_says_never_and_dates_the_drift(self) -> None:
        self.assertIsNone(repo.history_reach(self.root))
        out = self.audit(self.root)
        self.assertIn("Drifted", out)
        self.assertIn("`other_name`  never in this repository", out)
        self.assertNotIn("Shallow clone", out)
        self.assertIsNone(json.loads(self.audit(self.root, "--json"))["history_commits"])

    def test_shallow_clone_says_how_far_it_looked(self) -> None:
        """Depth 2 holds the removal commit only as its boundary, whose diff shows no removal."""
        clone = self.shallow(2)
        self.assertEqual(repo.history_reach(clone), 1)
        out = self.audit(clone)
        self.assertIn("Shallow clone: history shows removals for the last 1 commit,", out)
        self.assertIn("`old_name`  not in the last 1 commit of this repository", out)
        self.assertNotIn("never in this repository", out)
        self.assertEqual(json.loads(self.audit(clone, "--json"))["history_commits"], 1)

    def test_depth_one_shows_no_removals(self) -> None:
        clone = self.shallow(1)
        self.assertEqual(repo.history_reach(clone), 0)
        self.assertIn("`old_name`  not in this repository's shallow history, which shows no removals",
                      self.audit(clone))

    def test_check_in_a_shallow_clone_never_calls_a_name_unknown(self) -> None:
        clone = self.shallow(2)
        (clone / "guide.md").write_text("Call `old_name`.\n", encoding="utf-8")
        git(clone, "add", "-A")
        git(clone, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "guide")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["check", "HEAD~1..HEAD", "--json", "--full-history", "--root", str(clone)])
        got = json.loads(out.getvalue())
        self.assertEqual((code, got["shallow"], [f["reason"] for f in got["flags"]]), (0, 2, ["added-shallow"]))
        self.assertIn("This clone is shallow", err.getvalue())
        with redirect_stdout(io.StringIO()) as text, redirect_stderr(io.StringIO()):
            cli.main(["check", "HEAD~1..HEAD", "--root", str(clone)])
        self.assertIn("not in this shallow clone's history", text.getvalue())
        self.assertNotIn("never in this repository", text.getvalue())

    def test_shallow_clone_deep_enough_still_dates_the_drift(self) -> None:
        clone = self.shallow(3)
        self.assertEqual(repo.history_reach(clone), 2)
        self.assertIn("Drifted", self.audit(clone))


@unittest.skipUnless(shutil.which("ast-grep"), "ast-grep is not on PATH")
class CommentOnlyTest(TempRepo):
    """A name the code now holds only in a comment or docstring is not live: the comment is
    the stale doc. A string literal is not a comment, so a name looked up by text stays live.
    Without ast-grep, Gage reads by text as before and says so."""

    def setUp(self) -> None:
        super().setUp()
        self.commit({"app.py": "def in_comment():\n    pass\n\ndef in_docstring():\n    pass\n\n"
                               "def in_string():\n    pass\n\ndef kept():\n    pass\n",
                     "README.md": "Call `in_comment`, `in_docstring`, `in_string` and `kept`.\n"})
        self.commit({"app.py": "# in_comment was the old entry point.\n\ndef kept():\n"
                               "    \"\"\"Replaces in_docstring.\"\"\"\n    return getattr(x, \"in_string\")\n"},
                    "drop three")
        self.drop = git_out(self.root, "rev-parse", "HEAD")

    def audit(self) -> dict:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        return json.loads(out.getvalue())

    def test_comment_and_docstring_do_not_keep_a_name_live(self) -> None:
        got = self.audit()
        drift = {f["text"]: f["commit"] for f in got["findings"] if f["certain"]}
        self.assertEqual(drift, {"in_comment": self.drop, "in_docstring": self.drop})
        self.assertTrue(got["structure"])

    def test_without_ast_grep_the_comment_keeps_it_live_and_the_report_says_so(self) -> None:
        with mock.patch.object(structure.shutil, "which", return_value=None):
            got = self.audit()
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                cli.main(["audit", "--all", "--root", str(self.root)])
        self.assertEqual({f["text"] for f in got["findings"] if f["certain"]}, set())
        self.assertFalse(got["structure"])
        self.assertIn("ast-grep is not installed", out.getvalue())

    def test_check_without_ast_grep_says_what_it_lets_through(self) -> None:
        with mock.patch.object(structure.shutil, "which", return_value=None):
            text, js = io.StringIO(), io.StringIO()
            with redirect_stdout(text), redirect_stderr(io.StringIO()):
                cli.main(["check", "HEAD~1..HEAD", "--root", str(self.root)])
            with redirect_stdout(js), redirect_stderr(io.StringIO()):
                cli.main(["check", "HEAD~1..HEAD", "--json", "--root", str(self.root)])
        self.assertIn("ast-grep is not installed", text.getvalue())
        self.assertIn("passes here, and blocks where ast-grep is installed", text.getvalue())
        self.assertFalse(json.loads(js.getvalue())["structure"])

    def test_check_with_ast_grep_says_nothing_about_it(self) -> None:
        with mock.patch.object(structure, "available", return_value=True):
            text, js = io.StringIO(), io.StringIO()
            with redirect_stdout(text), redirect_stderr(io.StringIO()):
                cli.main(["check", "HEAD~1..HEAD", "--root", str(self.root)])
            with redirect_stdout(js), redirect_stderr(io.StringIO()):
                cli.main(["check", "HEAD~1..HEAD", "--json", "--root", str(self.root)])
        self.assertNotIn("ast-grep", text.getvalue())
        self.assertTrue(json.loads(js.getvalue())["structure"])

    def test_a_name_only_prose_ever_held_is_checked_by_hand(self) -> None:
        # Removing a comment or a string payload takes no code out: no date, no certainty.
        self.commit({"notes.py": "# see the_concept\nX = 'the_payload'\n", "c.md": "`the_concept`, `the_payload`.\n"})
        self.commit({"notes.py": "# the_concept, the_payload\n"}, "reword")
        got = {f["text"]: f for f in self.audit()["findings"] if f["doc"] == "c.md"}
        self.assertEqual({t: (f["kind"], f["certain"]) for t, f in got.items()},
                         {"the_concept": ("commented-name", False), "the_payload": ("commented-name", False)})

    def test_check_blocks_a_change_that_leaves_only_a_comment(self) -> None:
        self.commit({"app.py": "def kept():\n    pass\n", "lib.py": "def lone_fn():\n    pass\n",
                     "docs.md": "Use `lone_fn`.\n"}, "add lone")
        self.commit({"lib.py": "# lone_fn used to live here\n"}, "drop lone_fn")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["check", "HEAD~1..HEAD", "--json", "--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn(("docs.md", "lone_fn"), {(f["doc"], f["text"]) for f in json.loads(out.getvalue())["flags"]})

    def test_a_comment_at_both_ends_of_a_change_is_not_blamed_on_it(self) -> None:
        self.commit({"other.py": "x = 1\n"}, "unrelated")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["check", "HEAD~1..HEAD", "--json", "--root", str(self.root)])
        self.assertEqual(code, 0, out.getvalue())



@unittest.skipUnless(shutil.which("ast-grep"), "ast-grep is not on PATH")
class CommentMentionTest(TempRepo):
    """A code comment is a doc the code carries: a backticked name in a comment or docstring
    resolves like a doc's, in audit and check, except on doctest lines, which are examples."""

    def setUp(self) -> None:
        super().setUp()
        self.commit({"lib.py": "def old_fn():\n    pass\n\ndef kept_fn():\n    pass\n"})
        self.commit({"lib.py": "def kept_fn():\n    pass\n",
                     "use.py": 'def go():\n    """Calls `kept_fn`, not `old_fn`.\n\n    >>> `doc_only_fn`\n    """\n'
                               "    # see `old_fn` too\n    kept_fn()\n"}, "drop old_fn")

    def gage(self, *args: str) -> tuple[int, dict]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main([*args, "--json", "--root", str(self.root)])
        return code, json.loads(out.getvalue())

    def test_audit_reads_comments_and_docstrings_but_not_doctest_lines(self) -> None:
        _, got = self.gage("audit", "--all")
        found = {(f["doc"], f["line"], f["text"], f["certain"]) for f in got["findings"]}
        self.assertEqual(found, {("use.py", 2, "old_fn", True), ("use.py", 6, "old_fn", True)})

    def test_no_comments_leaves_them_out(self) -> None:
        _, got = self.gage("audit", "--all", "--no-comments")
        self.assertEqual(got["findings"], [])

    def test_check_blocks_a_change_that_removes_a_name_a_comment_cites(self) -> None:
        self.commit({"lib.py": "def kept_fn():\n    pass\n\ndef new_fn():\n    pass\n",
                     "use.py": "# calls `new_fn`\nnew_fn()\n"}, "add new_fn")
        self.commit({"lib.py": "def kept_fn():\n    pass\n", "use.py": "# calls `new_fn`\n"}, "drop new_fn")
        code, got = self.gage("check", "HEAD~1..HEAD")
        self.assertEqual(code, 1)
        self.assertIn(("use.py", "new_fn"), {(f["doc"], f["text"]) for f in got["flags"]})

    def test_check_flags_a_new_comment_citing_a_removed_name(self) -> None:
        self.commit({"other.py": "# like `old_fn` did\nx = 1\n"}, "cite old_fn")
        _, got = self.gage("check", "HEAD~1..HEAD")
        self.assertIn(("other.py", "old_fn"), {(f["doc"], f["text"]) for f in got["flags"]})
        _, quiet = self.gage("check", "HEAD~1..HEAD", "--no-comments")
        self.assertEqual(quiet["flags"], [])



@unittest.skipUnless(shutil.which("ast-grep"), "ast-grep is not on PATH")
class SuspectTest(TempRepo):
    """--suspects lists a doc line citing a live name whose signature changed after the line
    was written. A body change, a reformat a .git-blame-ignore-revs names, a test's namesake
    and a bare lowercase word name nothing."""

    def commit(self, files: dict[str, str | None], msg: str = "c") -> None:
        # Commits a day apart: blame compares commit times, which one second cannot order.
        # Takes the shared helper's scrubbed environment: inside a `git commit -a` hook an
        # inherited GIT_INDEX_FILE would stage these files into the outer repository's index.
        self.when = getattr(self, "when", 1_700_000_000) + 86_400
        for rel, body in files.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(body or "", encoding="utf-8")
        stamp = f"{self.when} +0000"
        env = {**repo.scrubbed(), "GIT_COMMITTER_DATE": stamp, "GIT_AUTHOR_DATE": stamp}
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c",
                                    f"core.hooksPath={os.devnull}", "-c", "commit.gpgsign=false", "commit", "-q", "-m", msg]):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, env=env)

    def setUp(self) -> None:
        super().setUp()
        self.commit({"lib.py": "class Client:\n    def fetch(self, url):\n        return url\n\n"
                               "    def close(self):\n        pass\n",
                     "tests/test_lib.py": "def helper():\n    pass\n",
                     "README.md": "Call `Client.fetch` and `Client.close`, then `helper()`; set `close`.\n"})

    def suspects(self) -> set[tuple[str, int]]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--suspects", "--json", "--root", str(self.root)])
        return {(s["text"], s["defined_line"]) for s in json.loads(out.getvalue())["suspects"]}

    def test_a_signature_change_after_the_doc_line_is_a_suspect(self) -> None:
        self.commit({"lib.py": "class Client:\n    def fetch(self, url, timeout):\n        return url\n\n"
                               "    def close(self):\n        return None\n",
                     "tests/test_lib.py": "def helper(x):\n    pass\n"}, "change")
        self.assertEqual(self.suspects(), {("Client.fetch", 2)})

    def test_a_reformat_the_ignore_file_names_dates_nothing(self) -> None:
        self.commit({"lib.py": "class Client:\n    def fetch(self, url,):\n        return url\n\n"
                               "    def close(self):\n        pass\n"}, "reformat")
        sha = git_out(self.root, "rev-parse", "HEAD")
        self.commit({".git-blame-ignore-revs": sha + "\n"}, "ignore it")
        self.assertEqual(self.suspects(), set())

    def test_a_dirty_work_tree_and_a_keyword_name_still_line_up(self) -> None:
        # Blame reads the work tree, as mention lines do; `def get(self, key)` defines get.
        self.commit({"lib.py": "class Client:\n    def fetch(self, url):\n        return url\n\n"
                               "    def get(self, key):\n        pass\n",
                     "README.md": "Call `Client.fetch` and `Client.get`.\n"}, "add get")
        self.commit({"lib.py": "class Client:\n    def fetch(self, url):\n        return url\n\n"
                               "    def get(self, key, default):\n        pass\n"}, "change get")
        (self.root / "README.md").write_text("Intro.\n\nCall `Client.fetch` and `Client.get`.\n", encoding="utf-8")
        (self.root / "lib.py").write_text("# header\n" + (self.root / "lib.py").read_text(encoding="utf-8"), encoding="utf-8")
        self.assertEqual(self.suspects(), {("Client.get", 6)})

    def test_without_the_flag_there_is_no_suspect_list(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertIsNone(json.loads(out.getvalue())["suspects"])



class Sha256Test(TempRepo):
    """A SHA-256 repository reads as a SHA-1 one does: drift dates to its 64-digit commit,
    and check blocks the change that took the name away."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        try:
            git(self.root, "init", "-q", "-b", "main", "--object-format=sha256")
        except subprocess.CalledProcessError:
            self.skipTest("this git cannot make a SHA-256 repository")

    def test_drift_dates_and_check_blocks(self) -> None:
        self.commit({"lib.py": "def gone_fn():\n    pass\n", "README.md": "Call `gone_fn`.\n"})
        self.commit({"lib.py": "x = 1\n"}, "drop gone_fn")
        sha = git_out(self.root, "rev-parse", "HEAD")
        self.assertEqual(len(sha), 64)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertEqual([(f["text"], f["commit"]) for f in json.loads(out.getvalue())["findings"]], [("gone_fn", sha)])
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["check", "HEAD~1..HEAD", "--json", "--root", str(self.root)])
        self.assertEqual(code, 1)

    @unittest.skipUnless(shutil.which("ast-grep"), "ast-grep is not on PATH")
    def test_suspects_read_sha256_blame(self) -> None:
        self.commit({"lib.py": "def kept_fn(a):\n    pass\n", "README.md": "Call `kept_fn()`.\n"})
        blamed = repo.blame(self.root, "lib.py", [(1, 1)])
        self.assertEqual(len(blamed[1][0]), 64)



class OwnFilesTest(TempRepo):
    def test_a_commits_own_files_include_one_the_index_lost_and_leave_out_vendored(self) -> None:
        self.commit({"a.py": "x = 1\n", "v/b.py": "y = 2\n", "docs/c.md": "z\n",
                     ".gitattributes": "v/** linguist-vendored\n"})
        git(self.root, "rm", "-q", "--cached", "a.py")
        self.assertEqual(repo.own_files(self.root, scope.NOT_CODE_GLOBS, "HEAD"), [".gitattributes", "a.py"])
        self.assertEqual(repo.own_files(self.root, scope.NOT_CODE_GLOBS), [".gitattributes"])


@unittest.skipUnless(shutil.which("ast-grep"), "ast-grep is not on PATH")
class RefusedRuleTest(TempRepo):
    def test_a_refused_rule_counts_a_word_as_code(self) -> None:
        # Nothing known is not "never code": a removal stays dated when ast-grep refuses.
        self.commit({"a.py": "def old_fn():\n    pass\n"})
        self.assertEqual(structure.code_held(self.root, {"old_fn", "absent_fn"}, "HEAD", ()), {"old_fn"})
        bogus = 'id: t\nlanguage: python\nrule: {"kind": "no_such_kind", "regex": "^old_fn$"}'
        with mock.patch.object(structure.table, "name_rules", return_value=bogus):
            self.assertEqual(structure.code_held(self.root, {"old_fn"}, "HEAD", ()), {"old_fn"})
            self.commit({"b.py": "# old_fn\n"})
            self.assertEqual(structure.code_held(self.root, {"old_fn"}, "HEAD", ()), {"old_fn"})


class GrepAnyTest(TempRepo):
    """An empty word under `-F` matches every line, so it must never reach git."""

    def test_empty_words_match_nothing_on_either_path(self) -> None:
        self.commit({"a.txt": "abc\nother line\n"})
        for pcre in (True, False):
            with self.subTest(pcre=pcre), unittest.mock.patch.object(repo, "_has_pcre", return_value=pcre):
                self.assertEqual(repo._grep_any(self.root, [""], False, None, [], own=False), set())
                self.assertEqual(repo._grep_any(self.root, ["", "abc"], False, None, [], own=False) - {""}, {"abc"})

if __name__ == "__main__":
    unittest.main()
