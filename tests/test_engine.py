"""Unit tests for the pure modules, and the audit end to end on the planted-drift fixture.
Run from the repo root:  python3 -m unittest discover -s tests -t ."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import audit, fixture, mentions, resolve, scope  # noqa: E402
from gagelib.repo import Change  # noqa: E402


class ClassifyTest(unittest.TestCase):
    def test_names(self) -> None:
        for s in ("RetryPolicy.max_retries", "connectAccount", "backoff()", "Foo::bar", "max_retries"):
            with self.subTest(s=s):
                self.assertEqual(mentions.classify(s), "name")

    def test_paths(self) -> None:
        for s in ("src/retry.py", "config.yml", "docs/", "Makefile", "../src/a.ts"):
            with self.subTest(s=s):
                self.assertEqual(mentions.classify(s), "path")

    def test_left_alone(self) -> None:
        for s in ("npm install", "true", "main", "HOME", "GITHUB_TOKEN", "https://x.io/a.py",
                  "*.md", "--flag", "3.11", "/etc/hosts", "<name>", "$HOME", "a=b", "."):
            with self.subTest(s=s):
                self.assertIsNone(mentions.classify(s))


class ExtractTest(unittest.TestCase):
    def test_fences_are_skipped(self) -> None:
        text = "Use `doThing`.\n```\n`hiddenName` here\n```\n~~~\nother_name\n~~~\nThen `afterFence`.\n"
        got = [m.text for m in mentions.extract("a.md", text)]
        self.assertEqual(got, ["doThing", "afterFence"])

    def test_double_backtick_span(self) -> None:
        self.assertEqual([m.text for m in mentions.extract("a.md", "See ``max_retries`` now.")], ["max_retries"])

    def test_noisy_reads_prose_but_not_links_or_spans(self) -> None:
        text = "Call retry_limit, see [docs](http://x.io/snake_case) and `markedName`, plus camelThing.\n"
        noisy = {m.text for m in mentions.extract("a.md", text, noisy=True) if m.noisy}
        self.assertEqual(noisy, {"retry_limit", "camelThing"})

    def test_segments(self) -> None:
        m = mentions.Mention("a.md", 1, "RetryPolicy.backoff()", "name")
        self.assertEqual(m.segments, ("RetryPolicy", "backoff"))


class ScopeTest(unittest.TestCase):
    TRACKED = ["README.md", "docs/a.md", "docs/b.mdx", "i18n/fr/a.md", ".github/x.md", "src/a.py"]

    def test_whole_repo_takes_docs_only(self) -> None:
        self.assertEqual(scope.docs(self.TRACKED, scope.Scope()),
                         [".github/x.md", "README.md", "docs/a.md", "docs/b.mdx", "i18n/fr/a.md"])

    def test_paths_exclude_only(self) -> None:
        self.assertEqual(scope.docs(self.TRACKED, scope.Scope(paths=("docs/",))), ["docs/a.md", "docs/b.mdx"])
        self.assertEqual(scope.docs(self.TRACKED, scope.Scope(paths=(".github",))), [".github/x.md"])
        self.assertNotIn("i18n/fr/a.md", scope.docs(self.TRACKED, scope.Scope(exclude=("i18n/**",))))
        self.assertEqual(scope.docs(self.TRACKED, scope.Scope(only=("i18n/**",))), ["i18n/fr/a.md"])


class ResolveTest(unittest.TestCase):
    def test_classes(self) -> None:
        m = lambda t, k="name": mentions.Mention("docs/a.md", 1, t, k)  # noqa: E731
        ch = Change("abc1234567", "2026-01-02")
        found = resolve.resolve(
            [m("live_name"), m("gone_name"), m("never_name"), m("tool_run"),
             m("src/a.py", "path"), m("src/old.py", "path"), m("nowhere.py", "path"), m("app.json", "path")],
            tracked=["src/a.py"], present={"live_name"}, in_code={"app.json"},
            removed={"gone_name": ch, "tool_run": ch},
            path_history=[("src/old.py", Change("def4567890", "2026-01-03", renamed_to="src/new.py"))],
            prefixes={"tool_"}, suffixes={"run"},
        )
        got = {(f.mention.text, f.kind) for f in found}
        self.assertEqual(got, {("gone_name", "removed-name"), ("never_name", "unknown-name"),
                               ("tool_run", "generated-name"), ("src/old.py", "removed-path"),
                               ("nowhere.py", "unknown-path")})
        self.assertEqual({f.mention.text for f in found if f.certain}, {"gone_name", "src/old.py"})


class AuditFixtureTest(unittest.TestCase):
    def test_planted_drift(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = fixture.build(Path(d))
            r = audit.run(root, scope.Scope())
        drift = {(f.mention.doc, f.mention.text) for f in r.findings if f.certain}
        self.assertEqual(drift, fixture.EXPECTED_DRIFT)
        renamed = [f for f in r.findings if f.mention.text == "src/old_name.py"]
        self.assertEqual(renamed[0].change.renamed_to if renamed[0].change else None, "src/new_name.py")


if __name__ == "__main__":
    unittest.main()
