"""Unit tests for the pure modules, and the audit end to end on the planted-drift fixture.
Run from the repo root:  python3 -m unittest discover -s tests -t ."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import audit, fixture, mentions, resolve, scope  # noqa: E402
from gagelib.model import Change, Facts  # noqa: E402


class ClassifyTest(unittest.TestCase):
    def test_names(self) -> None:
        for s in ("RetryPolicy.max_retries", "connectAccount", "backoff()", "Foo::bar", "max_retries", "os.path"):
            with self.subTest(s=s):
                self.assertEqual(mentions.classify(s), "name")

    def test_paths(self) -> None:
        for s in ("src/retry.py", "config.yml", "docs/", "Makefile", "../src/a.ts", "src/a.py:12"):
            with self.subTest(s=s):
                self.assertEqual(mentions.classify(s), "path")

    def test_left_alone(self) -> None:
        for s in ("npm install", "true", "main", "HOME", "GITHUB_TOKEN", "https://x.io/a.py", "*.md",
                  "--flag", "3.11", "/etc/hosts", "<name>", "$HOME", "a=b", ".", "Node.js", "and/or",
                  "true/false", "docs/guide", "example.com"):
            with self.subTest(s=s):
                self.assertIsNone(mentions.classify(s))

    def test_line_suffix_is_dropped_from_the_mention(self) -> None:
        self.assertEqual([m.text for m in mentions.extract("a.md", "See `src/a.py:12:4`.")], ["src/a.py"])


class FenceTest(unittest.TestCase):
    def names(self, text: str) -> list[str]:
        return [m.text for m in mentions.extract("a.md", text)]

    def test_backtick_and_tilde_fences(self) -> None:
        text = "Use `doThing`.\n```\n`hiddenName`\n```\n~~~\n`other_name`\n~~~\nThen `afterFence`.\n"
        self.assertEqual(self.names(text), ["doThing", "afterFence"])

    def test_longer_fence_holds_a_shorter_one(self) -> None:
        text = "````markdown\n```python\n`inner_name`\n```\n````\n`after_name`\n"
        self.assertEqual(self.names(text), ["after_name"])

    def test_closer_with_info_string_does_not_close(self) -> None:
        self.assertEqual(self.names("```\n```python\n`inside_name`\n```\n`after_name`\n"), ["after_name"])

    def test_inline_triple_backticks_are_not_a_fence(self) -> None:
        self.assertEqual(self.names("```inline_name``` then `after_name`\n"), ["inline_name", "after_name"])

    def test_list_indented_fence(self) -> None:
        self.assertEqual(self.names("- item\n    ```\n    `list_name`\n    ```\n`after_name`\n"), ["after_name"])

    def test_unclosed_fence_hides_the_rest(self) -> None:
        self.assertEqual(self.names("`before_name`\n```\n`never_name`\n"), ["before_name"])

    def test_double_backtick_span(self) -> None:
        self.assertEqual(self.names("See ``max_retries`` now."), ["max_retries"])

    def test_noisy_reads_prose_but_not_links_spans_or_hosts(self) -> None:
        text = "Call retry_limit, see [docs](http://x.io/snake_case), `markedName`, example.com, camelThing.\n"
        noisy = {m.text for m in mentions.extract("a.md", text, noisy=True) if m.noisy}
        self.assertEqual(noisy, {"retry_limit", "camelThing"})

    def test_segments(self) -> None:
        m = mentions.Mention("a.md", 1, "RetryPolicy.backoff()", "name")
        self.assertEqual(m.segments, ("RetryPolicy", "backoff"))


class ScopeTest(unittest.TestCase):
    TRACKED = ["README.md", "docs/a.md", "docs/b.mdx", "i18n/fr/a.md", ".github/x.md", "src/a.py", "NOTES.MD"]

    def test_whole_repo_takes_docs_only(self) -> None:
        self.assertEqual(scope.docs(self.TRACKED, scope.Scope()),
                         [".github/x.md", "NOTES.MD", "README.md", "docs/a.md", "docs/b.mdx", "i18n/fr/a.md"])

    def test_paths_exclude_only(self) -> None:
        self.assertEqual(scope.docs(self.TRACKED, scope.Scope(paths=("docs/",))), ["docs/a.md", "docs/b.mdx"])
        self.assertEqual(scope.docs(self.TRACKED, scope.Scope(paths=(".github",))), [".github/x.md"])
        self.assertNotIn("i18n/fr/a.md", scope.docs(self.TRACKED, scope.Scope(exclude=("i18n/**",))))
        self.assertEqual(scope.docs(self.TRACKED, scope.Scope(only=("i18n/**",))), ["i18n/fr/a.md"])

    def test_history_docs_only_when_asked(self) -> None:
        tracked = ["README.md", "CHANGELOG.md", "docs/release-notes/v2.md", "docs/changes-to-api.md"]
        self.assertEqual(scope.docs(tracked, scope.Scope()), ["README.md", "docs/changes-to-api.md"])
        self.assertEqual(scope.history_left_out(tracked, scope.Scope()), ["CHANGELOG.md", "docs/release-notes/v2.md"])
        self.assertEqual(scope.docs(tracked, scope.Scope(history=True)), sorted(tracked))
        self.assertEqual(scope.docs(tracked, scope.Scope(paths=("CHANGELOG.md",))), ["CHANGELOG.md"])
        self.assertEqual(scope.docs(tracked, scope.Scope(paths=("docs/release-notes",))), ["docs/release-notes/v2.md"])
        self.assertEqual(scope.history_left_out(tracked, scope.Scope(paths=("docs/",))), ["docs/release-notes/v2.md"])

    def test_third_party_docs_only_when_asked(self) -> None:
        tracked = ["README.md", "vendor/lib/README.md", "web/node_modules/x/README.md", "docs/vendor.md"]
        self.assertEqual(scope.docs(tracked, scope.Scope()), ["README.md", "docs/vendor.md"])
        self.assertEqual(scope.docs(tracked, scope.Scope(paths=("vendor/lib",))), ["vendor/lib/README.md"])
        self.assertEqual(scope.docs(tracked, scope.Scope(paths=("vendor/lib/README.md",))), ["vendor/lib/README.md"])


class ResolveTest(unittest.TestCase):
    def test_classes(self) -> None:
        m = lambda t, k="name": mentions.Mention("docs/a.md", 1, t, k)  # noqa: E731
        ch = Change("abc1234567", "2026-01-02")
        facts = Facts(
            tracked=["src/a.py"], present={"live_name"}, in_code={"app.json"},
            removed={"gone_name": ch, "tool_run": ch},
            path_history=[("src/old.py", Change("def4567890", "2026-01-03", renamed_to="src/new.py")),
                          ("old_dir/x.py", ch)],
            literal_prefixes={"tool_"}, suffixes={"run"},
        )
        found = resolve.resolve(
            [m("live_name"), m("gone_name"), m("never_name"), m("tool_run"), m("src/a.py", "path"),
             m("src/old.py", "path"), m("nowhere.py", "path"), m("app.json", "path"), m("old_dir/", "path")],
            facts)
        got = {(f.mention.text, f.kind) for f in found}
        self.assertEqual(got, {("gone_name", "removed-name"), ("never_name", "unknown-name"),
                               ("tool_run", "generated-name"), ("src/old.py", "removed-path"),
                               ("nowhere.py", "unknown-path"), ("old_dir/", "removed-path")})
        self.assertEqual({f.mention.text for f in found if f.certain}, {"gone_name", "src/old.py", "old_dir/"})

    def test_literal_forms_need_a_string_or_placeholder(self) -> None:
        self.assertIn('"tool_', resolve.literal_forms("tool_"))
        self.assertIn("tool_{", resolve.literal_forms("tool_"))
        self.assertNotIn("tool_", resolve.literal_forms("tool_"))


class AuditFixtureTest(unittest.TestCase):
    def test_every_finding_class(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            r = audit.run(fixture.build(Path(d)), scope.Scope(), noisy=True)
        pick = lambda keep: {(f.mention.doc, f.mention.text) for f in r.findings if keep(f)}  # noqa: E731
        self.assertEqual(pick(lambda f: f.certain), fixture.EXPECTED_DRIFT)
        self.assertEqual(pick(lambda f: f.kind.startswith("unknown") and not f.mention.noisy), fixture.EXPECTED_UNKNOWN)
        self.assertEqual(pick(lambda f: f.kind == "generated-name"), fixture.EXPECTED_GENERATED)
        self.assertEqual(pick(lambda f: f.mention.noisy), fixture.EXPECTED_NOISY)
        renamed = [f for f in r.findings if f.mention.text == "src/old_name.py"]
        self.assertEqual(renamed[0].change.renamed_to if renamed[0].change else None, "src/new_name.py")


if __name__ == "__main__":
    unittest.main()
