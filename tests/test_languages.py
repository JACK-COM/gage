"""`gage languages` and user language rows: read from the Panoply settings every piece
shares, laid over the built-in table, and reported when left out."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GAGE = Path(__file__).resolve().parents[1] / "src" / "gage" / "gage.py"
HAS_AST_GREP = shutil.which("ast-grep") is not None
RUST = {"ext": ["rs"], "name": {"value": ["identifier", "field_identifier"], "type": ["type_identifier"]},
        "definition": [{"kind": "function_item", "name": {"field": "name"}}, {"kind": "struct_item", "name": {"field": "name"}}],
        "comment": [{"kind": "line_comment"}],
        "sample": "// a line comment\nstruct Foo { bar: i32 }\nfn baz(a: Foo) -> i32 { let bar = a.bar; bar }\n"}


def scrubbed() -> dict[str, str]:
    """The environment without git's: a `git commit -a` hook exports GIT_INDEX_FILE, which
    would point every scratch repository's git, and Gage's, at the outer commit's index."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def git(root: Path, *args: str) -> None:
    # Unsigned, as the fixture's are: a global commit.gpgsign would wait on the signer.
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                   cwd=root, check=True, capture_output=True, env=scrubbed())


class LanguagesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.config = self.tmp / "config.json"

    def gage(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = {**scrubbed(), "PANOPLY_CONFIG": str(self.config)}
        return subprocess.run([sys.executable, str(GAGE), *args], cwd=cwd or self.tmp, env=env,
                              capture_output=True, text=True, check=False)

    def rows(self, rows: dict[str, object]) -> Path:
        p = self.tmp / "rows.json"
        p.write_text(json.dumps(rows))
        return p

    def test_lists_built_in_rows(self) -> None:
        out = self.gage("languages").stdout
        self.assertIn("python       .py, .pyi  (built-in)", out)

    def test_refuses_a_malformed_row_and_writes_nothing(self) -> None:
        run = self.gage("languages", "add", str(self.rows({"Rust Lang": {"ext": ["rs"], "name": {"value": ["x"]}}})))
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("not an ast-grep language name", run.stderr)
        self.assertFalse(self.config.exists())

    def test_a_row_written_by_hand_and_bad_is_reported_by_audit(self) -> None:
        self.config.write_text(json.dumps({"languages": {"rust": {"ext": ["r.s"], "name": {"value": ["x"]}}}}))
        repo = self.tmp / "r"
        repo.mkdir()
        git(repo, "init", "-q")
        (repo / "a.md").write_text("Text.\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "one")
        run = self.gage("audit", "--all", cwd=repo)
        self.assertIn("Your languages: languages.rust: 'r.s' is not a single word; the row is ignored", run.stdout)

    def test_a_row_lent_an_extension_takes_it_from_the_built_in_row(self) -> None:
        self.config.write_text(json.dumps({"languages": {"starlark": {"ext": ["py"], "name": {"value": ["identifier"]}}}}))
        out = self.gage("languages").stdout
        self.assertIn("python       .pyi  (built-in)", out)
        self.assertIn("starlark     .py  (yours)", out)
        self.assertIn("note: languages.starlark: takes .py from python", out)

    def test_remove_names_only_your_rows(self) -> None:
        self.config.write_text(json.dumps({"languages": {"zig": {"ext": ["zig"], "name": {"value": ["identifier"]}}},
                                           "embed": {"model": "m"}}))
        before = self.config.read_bytes()
        run = self.gage("languages", "remove", "zig", "python")
        self.assertEqual(run.returncode, 2)
        self.assertIn("not among your rows: python", run.stderr)
        self.assertEqual(self.config.read_bytes(), before, "a refused remove wrote the file")
        self.assertEqual(self.gage("languages", "remove", "zig").returncode, 0)
        self.assertEqual(json.loads(self.config.read_text()), {"embed": {"model": "m"}},
                         "remove touched another setting or left an empty section")

    def test_refuses_to_write_over_an_unreadable_settings_file(self) -> None:
        self.config.write_text("{not json")
        run = self.gage("languages", "add", "--dry-run", str(self.rows({"zig": {"ext": ["zig"], "name": {"value": ["identifier"]}}})))
        self.assertEqual(run.returncode, 0, run.stderr)  # a dry run reads nothing it would write over
        run = self.gage("languages", "add", str(self.rows({"zig": {"ext": ["zig"], "name": {"value": ["identifier"]}}})))
        self.assertEqual(run.returncode, 2)
        self.assertEqual(self.config.read_text(), "{not json")

    @unittest.skipUnless(HAS_AST_GREP, "checks rows and reads comments with ast-grep")
    def test_an_added_language_reads_its_comments(self) -> None:
        repo = self.tmp / "r"
        repo.mkdir()
        git(repo, "init", "-q")
        (repo / "lib.rs").write_text("pub fn send_invoice() {}\n")
        (repo / "main.rs").write_text("// Call `send_invoice` to bill.\npub fn run() {}\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "one")
        (repo / "lib.rs").write_text("pub fn send_bill() {}\n")
        git(repo, "commit", "-qam", "two")
        self.assertNotIn("send_invoice", self.gage("audit", "--all", cwd=repo).stdout)
        run = self.gage("languages", "add", str(self.rows({"rust": RUST})))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("main.rs:1  `send_invoice`  left the code", self.gage("audit", "--all", cwd=repo).stdout)
        self.assertEqual(self.gage("languages", "check").returncode, 0)

    def test_remove_takes_a_name_given_twice(self) -> None:
        self.config.write_text(json.dumps({"languages": {"zig": {"ext": ["zig"], "name": {"value": ["identifier"]}}}}))
        run = self.gage("languages", "remove", "zig", "zig")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(json.loads(self.config.read_text()), {})

    def test_piece_level_languages_are_reported(self) -> None:
        self.config.write_text(json.dumps({"gage": {"languages": {}}}))
        self.assertIn("note: gage.languages: languages are read only at the top level", self.gage("languages").stdout)

    def test_an_unreadable_settings_file_is_reported(self) -> None:
        self.config.write_text("{not json")
        self.assertIn("so no language you added is read", self.gage("languages").stdout)

    @unittest.skipUnless(HAS_AST_GREP, "probe refuses a missing ast-grep before it reads the name")
    def test_probe_refuses_a_name_that_is_not_a_language(self) -> None:
        f = self.tmp / "a.rs"
        f.write_text("fn a() {}\n")
        run = self.gage("languages", "probe", "rust\nrule: {}", str(f))
        self.assertEqual(run.returncode, 2)
        self.assertIn("not an ast-grep language name", run.stderr)

    @unittest.skipUnless(HAS_AST_GREP, "reads definitions with ast-grep")
    def test_a_user_row_with_definitions_reads_them(self) -> None:
        self.config.write_text(json.dumps({"languages": {"rust": RUST}}))
        code = ("import sys; sys.path.insert(0, %r)\n"
                "from gagelib import structure\n"
                "print(sorted(d.name for d in structure.definitions({'lib.rs': 'fn send_bill() {}\\n'})[0]))"
                % str(GAGE.parent))
        run = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PANOPLY_CONFIG": str(self.config)},
                             capture_output=True, text=True, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("send_bill", run.stdout)

    @unittest.skipUnless(HAS_AST_GREP, "probes and checks with ast-grep")
    def test_probe_and_check_read_a_sample(self) -> None:
        f = self.tmp / "sample.rs"
        f.write_text(RUST["sample"])  # type: ignore[arg-type]
        out = self.gage("languages", "probe", "rust", str(f)).stdout
        self.assertIn("line_comment", out)
        self.assertIn("type_identifier", out)
        self.assertEqual(self.gage("languages", "check", "python").stdout.strip(), "python: ok")
        self.config.write_text(json.dumps({"languages": {"rust": {**RUST, "comment": [{"kind": "block_comment"}]}}}))
        run = self.gage("languages", "check")
        self.assertEqual(run.returncode, 1)
        self.assertIn("rust: comment rule 0 (block_comment) matches nothing in the sample", run.stdout)

    @unittest.skipUnless(HAS_AST_GREP, "checks rows with ast-grep")
    def test_add_says_when_a_row_takes_an_extension(self) -> None:
        lua = {"ext": ["py"], "name": {"value": ["identifier"]}}
        run = self.gage("languages", "add", "--dry-run", str(self.rows({"lua": lua})))
        self.assertIn("note: languages.lua: takes .py from python", run.stdout, run.stderr)

    @unittest.skipUnless(HAS_AST_GREP, "reads comments with ast-grep")
    def test_a_row_ast_grep_refuses_at_run_time_is_reported(self) -> None:
        # Written by hand, as after an ast-grep upgrade renames a kind: `add` never saw it.
        self.config.write_text(json.dumps({"languages": {"rust": {**RUST, "comment": [{"kind": "no_such_kind"}]}}}))
        repo = self.tmp / "r"
        repo.mkdir()
        git(repo, "init", "-q")
        (repo / "main.rs").write_text("// Call `send_invoice` to bill.\npub fn run() {}\n")
        (repo / "a.md").write_text("Text.\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "one")
        out = self.gage("audit", "--all", cwd=repo).stdout
        self.assertIn("ast-grep refused rules for rust, so Gage read that code as text", out)
        self.assertEqual(json.loads(self.gage("audit", "--all", "--json", cwd=repo).stdout)["refused_languages"], ["rust"])
        run = self.gage("check", "--staged", "--format", "junit", cwd=repo)
        self.assertNotIn("refused", run.stderr, "a check that read no comments named a refusal")
        (repo / "main.rs").write_text("// Call `send_bill` to bill.\npub fn run() {}\n")
        git(repo, "add", ".")
        run = self.gage("check", "--staged", "--format", "junit", cwd=repo)
        self.assertIn("gage: ast-grep refused rules for rust", run.stderr)
        self.config.write_text(json.dumps({"languages": {"rust": RUST}}))
        self.assertNotIn("refused", self.gage("audit", "--all", cwd=repo).stdout, "control: a good row reports none")

    @unittest.skipUnless(HAS_AST_GREP, "reads names with ast-grep")
    def test_a_refused_name_rule_is_reported_too(self) -> None:
        bad_names = {**RUST, "name": {"value": ["no_such_kind"], "type": []}}
        self.config.write_text(json.dumps({"languages": {"rust": bad_names}}))
        repo = self.tmp / "r"
        repo.mkdir()
        git(repo, "init", "-q")
        (repo / "lib.rs").write_text("pub fn send_invoice() {}\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "one")
        (repo / "lib.rs").write_text("pub fn send_bill() {}\n")
        (repo / "main.rs").write_text("// Call `send_invoice` to bill.\npub fn run() {}\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "two")
        result = json.loads(self.gage("audit", "--all", "--json", cwd=repo).stdout)
        self.assertEqual(result["refused_languages"], ["rust"])

    @unittest.skipUnless(HAS_AST_GREP, "checks rows with ast-grep")
    def test_refuses_a_row_ast_grep_refuses(self) -> None:
        run = self.gage("languages", "add", str(self.rows({"rust": {"ext": ["rs"], "name": {"value": ["no_such_kind"]}}})))
        self.assertEqual(run.returncode, 1)
        self.assertIn("ast-grep refused a name rule", run.stderr)
        self.assertFalse(self.config.exists())


if __name__ == "__main__":
    unittest.main()
