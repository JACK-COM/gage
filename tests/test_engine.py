"""Unit tests for the pure modules, and the audit end to end on the planted-drift fixture.
Run from the repo root:  python3 -m unittest discover -s tests -t ."""
from __future__ import annotations

import sys
import re
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import audit, fixture, mentions, resolve, scope, structure
from gagelib.model import Change, Facts


class ClassifyTest(unittest.TestCase):
    def test_names(self) -> None:
        for s in ("RetryPolicy.max_retries", "connectAccount", "backoff()", "Foo::bar", "max_retries", "os.path",
                  "api_v1", "release_2_0", "os.x", "iPhone"):
            with self.subTest(s=s):
                self.assertEqual(mentions.classify(s), "name")

    def test_paths(self) -> None:
        for s in ("src/retry.py", "config.yml", "docs/", "Makefile", "../src/a.ts", "src/a.py:12"):
            with self.subTest(s=s):
                self.assertEqual(mentions.classify(s), "path")

    def test_a_constant_is_a_name_told_apart(self) -> None:
        for s, want in [("GITHUB_TOKEN", True), ("MAX_2_RETRIES", True), ("_A_B", True), ("JSON", False),
                        ("_JSON_", False), ("V1_2", False), ("max_retries", False), ("FOO.BAR_BAZ", False), ("HELPER_FN()", False)]:
            with self.subTest(s=s):
                self.assertEqual(mentions.is_constant(s), want)
        self.assertEqual(mentions.classify("GITHUB_TOKEN"), "name")
        self.assertIsNone(mentions.classify("JSON"))

    def test_left_alone(self) -> None:
        for s in ("npm install", "true", "main", "HOME", "https://x.io/a.py", "*.md",
                  "--flag", "3.11", "/etc/hosts", "<name>", "$HOME", "a=b", ".", "Node.js", "and/or",
                  "true/false", "docs/guide", "example.com",
                  "v1_2", "py3_11", "v8.x", "v3.beta", "e.g", "i.e", "x.y", "T.x"):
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

    def test_noisy_skips_versions_abbreviations_and_product_names(self) -> None:
        text = "On iPhone and macOS, e.g. over gRPC or mTLS, py3_11 and v1_2 call getData and ios_bridge.\n"
        noisy = {m.text for m in mentions.extract("a.md", text, noisy=True) if m.noisy}
        self.assertEqual(noisy, {"getData", "ios_bridge"})

    def test_segments(self) -> None:
        m = mentions.Mention("a.md", 1, "RetryPolicy.backoff()", "name")
        self.assertEqual(m.segments, ("RetryPolicy", "backoff"))


class RemovalNoteTest(unittest.TestCase):
    """Names in a removal note are marked, never dropped: every span is still a mention."""
    CASES = {
        "`X_a` is removed in favor of `Y_b`.": {"X_a"},
        "- Removes `A_a`, `B_b` and `C_c`.": {"A_a", "B_b", "C_c"},
        "`old_x` was renamed to `new_y`.": {"old_x"},
        "`old_x` is replaced by `new_y`.": {"old_x"},
        "Use `X_a`; `Z_c` no longer exists.": {"Z_c"},
        "`X.max_r` is removed. Set `X.cap_r` instead.": {"X.max_r"},
        "Removed in 2.0: `old_x`.": {"old_x"},
        "| <pre>x</pre> | Renamed to `v2_x` |": set(),
        "Renames `old_x` to `new_y`.": {"old_x"},
        "Phase 4: selective renames (`v_ne`) fold into the `v_max` cleanup.": set(),
        "This PR removes unused `rm_a`.": {"rm_a"},
        "Removes two helpers: `rm_b`.": {"rm_b"},
        "Drops some `rm_c`.": {"rm_c"},
        # A present-tense removal word with no object after it describes behaviour, not a removal.
        "`flush_x()` removes stale entries.": set(),
        "`sweep_y()` deletes old rows nightly.": set(),
        # Loose on purpose: these mark a live name, which costs nothing, since a live name
        # yields no finding and marked drift is still reported.
        "`X_a` is not removed.": {"X_a"},
        "`cleanup()` deleted the temp files.": {"cleanup()"},
        # An instruction marks too: its drift is checked by hand instead of blocking.
        "Remove `old_cfg.yml` before running.": {"old_cfg.yml"},
        # Controls: no removal word in the clause, so nothing is marked.
        "`X_a` (deprecated)": set(),
        "Call `remove_user()` then `X_a`.": set(),
        "See [guide](https://x.com/removed-items) for `foo_bar()`.": set(),
        "| `foo_bar()` | returns the removed item |": set(),
    }

    def test_long_line_stays_fast(self) -> None:
        start = time.perf_counter()
        mentions.extract("a.md", "](" * 50000 + " removed " + " and ".join(["`a_b`"] * 1000))
        self.assertLess(time.perf_counter() - start, 1.0)

    def test_cases(self) -> None:
        for line, want in self.CASES.items():
            found = mentions.extract("a.md", line)
            self.assertEqual(len(found), line.count("`") // 2, line)
            self.assertEqual({m.text for m in found if m.noted}, want, line)


class RemovalSectionTest(unittest.TestCase):
    def test_list_items_under_a_removal_lead_in_are_noted(self) -> None:
        text = ("- `kept_a` works as before.\n"
                "- Missing support: these features are no longer supported.\n"
                "  - `gone_hook` hook\n"
                "    - `gone_deeper` too\n"
                "  - `gone_format` format\n"
                "- `kept_b` is new.\n"
                "- Removed `old_x`. Also:\n"
                "  - `kept_c` option\n"
                "\n"
                "Then the list ends.\n"
                "  - `kept_d` here\n")
        noted = {m.text for m in mentions.extract("a.md", text) if m.noted}
        self.assertEqual(noted, {"gone_hook", "gone_deeper", "gone_format", "old_x"})

    def test_a_removal_note_covers_its_name_across_the_block(self) -> None:
        """A version-history block names a flag, then notes its removal on another line."""
        text = ("> - Introduced in 15.1 with a flag named `my_flag`. Disabled by default.\n"
                "> - Feature flag `my_flag` removed in 16.0.\n"
                "\n"
                "- Introduced behind `other_flag`.\n"
                "- Generally available. Feature flag `other_flag` removed.\n"
                "\n"
                "Call `my_flag` here, a block apart.\n")
        noted = [(m.line, m.text) for m in mentions.extract("a.md", text) if m.noted]
        self.assertEqual(noted, [(1, "my_flag"), (2, "my_flag"), (4, "other_flag"), (5, "other_flag")])

    def test_section_under_a_removal_heading_is_noted_to_the_next_peer_heading(self) -> None:
        text = ("# Guide\n\n`a_one` here.\n\n## Removed deprecated features\n\n- `b_two`\n"
                "- `c_three` is replaced by `d_four`\n\n### Detail\n\n`e_five`\n\n## Next\n\n`f_six`\n"
                "- [refactor: remove `g_seven`](https://x.io/1)\n")
        noted = {m.text for m in mentions.extract("a.md", text) if m.noted}
        self.assertEqual(noted, {"b_two", "c_three", "e_five", "g_seven"})

    def test_a_wrapped_note_is_read_across_its_lines(self) -> None:
        text = ("This release removes the\n`old_opt` option, and adds `new_opt`.\nSee the\n"
                "guide. `kept_x` stays.\n\n`next_y` follows.\n")
        self.assertEqual({m.text for m in mentions.extract("a.md", text) if m.noted}, {"old_opt", "new_opt"})

    def test_a_list_item_starts_a_new_note(self) -> None:
        text = "- Removed\n  `wrapped_a`\n- Added `b_two`\n1. Replaced the\n2. `c_three` stays\n"
        self.assertEqual({m.text for m in mentions.extract("a.md", text) if m.noted}, {"wrapped_a"})

    def test_a_name_noted_under_a_heading_stays_noted_where_its_section_repeats_it(self) -> None:
        text = ("## `old_api`\n\n`old_api` is removed in 2.0.\n\nMigrate from `old_api` by hand; `other_b` too.\n\n"
                "## Next\n\n`old_api` again.\n")
        found = [(m.text, m.noted) for m in mentions.extract("a.md", text)]
        self.assertEqual(found, [("old_api", False), ("old_api", True), ("old_api", True), ("other_b", False),
                                 ("old_api", False)])
        # `x` and `x()` are one name; an empty heading before carries nothing in.
        text = "## A\n## `b_x()`\n\n`b_x()` is removed.\n\nUse `b_x` here; `c_y` too.\n"
        self.assertEqual([(m.text, m.noted) for m in mentions.extract("a.md", text)],
                         [("b_x()", False), ("b_x()", True), ("b_x", True), ("c_y", False)])

    def test_a_note_in_a_later_paragraph_never_reaches_back(self) -> None:
        text = "## Guide\n\nCall `x_one`.\n\n`x_one` is removed.\n\nThen `x_one` again.\n"
        self.assertEqual([m.noted for m in mentions.extract("a.md", text)], [False, True, False])

    def test_issue_numbers_a_paragraph_cites(self) -> None:
        self.assertEqual(mentions.issue_numbers("See #1234, GH-56, bpo-789, issue 42 and "
                                                "https://github.com/o/r/pull/77, :ticket:`2448`. Not &#1234; a#99, #7, #00 or #0123."),
                         {"1234", "56", "789", "42", "77", "2448"})
        found = mentions.extract("a.md", "`x_one` went away\nin #314.\n\n`y_two` stays.\n")
        self.assertEqual([(m.text, m.issues) for m in found], [("x_one", {"314"}), ("y_two", frozenset())])

    def test_fenced_heading_starts_no_section(self) -> None:
        text = "```\n# Removed\n```\n`a_one`\n"
        self.assertEqual([m.noted for m in mentions.extract("a.md", text)], [False])


class PlaceTest(unittest.TestCase):
    def test_attributes_override_the_built_in_rules(self) -> None:
        cases = {
            ("docs/a.md", None): "doc",
            ("blog/a.md", None): "history",
            ("blog/a.md", ("unset", "unspecified")): "doc",
            ("notes/a.md", ("set", "unspecified")): "history",
            ("vendor/x/README.md", None): "third-party",
            ("vendor/x/README.md", ("unspecified", "unset")): "doc",
            ("docs/a.md", ("unspecified", "set")): "ignored",
            ("src/a.py", None): "not-doc",
        }
        for (path, a), kind in cases.items():
            attrs = dict(zip(scope.ATTRIBUTES, a, strict=True)) if a else None
            with self.subTest(path=path, attrs=a):
                self.assertEqual(scope.place(path, attrs).kind, kind)

    def test_a_named_ignored_directory_is_read(self) -> None:
        attrs = {p: {"gage-history": "unspecified", "gage-ignore": "set"} for p in ("ex/a.md", "ex", "ex/x.md")}
        self.assertEqual(scope.docs(["ex/a.md"], scope.Scope(), attrs), [])
        self.assertEqual(scope.docs(["ex/a.md"], scope.Scope(paths=("ex",)), attrs), ["ex/a.md"])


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

    def test_release_fragments_and_whats_new_are_history(self) -> None:
        tracked = ["Misc/NEWS.d/3.11.0a1.rst", "Doc/whatsnew/3.13.rst", "Doc/library/os.rst", "memory/archive/old.md"]
        self.assertEqual(scope.docs(tracked, scope.Scope()), ["Doc/library/os.rst"])

    def test_releases_is_history_only_for_versions_and_at_the_root(self) -> None:
        # A forge's feature named Releases keeps its user guide and API reference under
        # `releases/`; Django keeps one file per version there.
        tracked = ["RELEASES.md", "docs/releases/4.2.rst", "docs/releases/v1.0.md", "docs/releases/5.x/5.0.md",
                   "docs/releases/index.rst", "doc/user/project/releases/index.md", "doc/api/releases.md"]
        self.assertEqual(scope.history_left_out(tracked, scope.Scope()),
                         ["RELEASES.md", "docs/releases/4.2.rst", "docs/releases/5.x/5.0.md", "docs/releases/v1.0.md"])
        self.assertEqual(scope.history_rule("docs/releases/4.2.rst"), "a version's notes, under a releases/ directory")
        self.assertIsNone(scope.history_rule("doc/user/project/releases/index.md"))
        # Naming the directory reads its notes, as naming any history directory does.
        self.assertEqual(scope.docs(tracked, scope.Scope(paths=("docs/releases",))),
                         ["docs/releases/4.2.rst", "docs/releases/5.x/5.0.md", "docs/releases/index.rst",
                          "docs/releases/v1.0.md"])
        self.assertEqual(scope.place(scope.probe("docs/releases")).kind, "history")

    def test_the_builtin_rules_keep_releases_to_versions_and_the_root(self) -> None:
        rules = {line.split()[0] for line in scope.builtin_rules()}
        self.assertTrue({"/RELEASES*", "**/releases/[0-9]*", "**/releases/v[0-9]*/**"} <= rules)
        self.assertNotIn("**/releases/**", rules)
        self.assertNotIn("RELEASES*", rules)

    def test_a_deprecation_timeline_is_history(self) -> None:
        tracked = ["docs/internals/deprecation.rst", "docs/deprecations.md", "docs/deprecated-apis.md"]
        self.assertEqual(scope.history_left_out(tracked, scope.Scope()),
                         ["docs/deprecations.md", "docs/internals/deprecation.rst"])

    def test_third_party_docs_only_when_asked(self) -> None:
        tracked = ["README.md", "vendor/lib/README.md", "web/node_modules/x/README.md", "docs/vendor.md"]
        self.assertEqual(scope.docs(tracked, scope.Scope()), ["README.md", "docs/vendor.md"])
        self.assertEqual(scope.docs(tracked, scope.Scope(paths=("vendor/lib",))), ["vendor/lib/README.md"])
        self.assertEqual(scope.docs(tracked, scope.Scope(paths=("vendor/lib/README.md",))), ["vendor/lib/README.md"])


class ResolveTest(unittest.TestCase):
    def test_classes(self) -> None:
        m = lambda t, k="name": mentions.Mention("docs/a.md", 1, t, k)
        ch = Change("abc1234567", "2026-01-02")
        facts = Facts(
            tracked=["src/a.py"], present={"live_name"}, in_code={"app.json"},
            removed={"gone_name": ch, "tool_run": ch},
            path_history=[("src/old.py", Change("def4567890", "2026-01-03", renamed_to="src/new.py")),
                          ("old_dir/x.py", ch)],
            built={"tool_run"},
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

    def test_bare_names_are_placed_at_the_root_or_beside_the_doc(self) -> None:
        m = lambda t: mentions.Mention("docs/a.md", 1, t, "path")
        ch = Change("abc1234567", "2026-01-02")
        facts = Facts(tracked=["src/a.py"], present=set(), in_code=set(), removed={},
                      path_history=[("deploy/chart/values.yaml", ch), ("docs/notes.toml", ch),
                                    ("tasks.toml", ch), ("ops/deep/chart/x.yaml", ch)],
                      built=set())
        got = {(f.mention.text, f.kind) for f in resolve.resolve(
            [m("values.yaml"), m("notes.toml"), m("tasks.toml"), m("chart/"), m("deploy/chart/values.yaml")], facts)}
        self.assertEqual(got, {("values.yaml", "ambiguous-path"), ("notes.toml", "removed-path"),
                               ("tasks.toml", "removed-path"), ("chart/", "ambiguous-path"),
                               ("deploy/chart/values.yaml", "removed-path")})

    def test_only_a_template_that_can_produce_the_name_counts(self) -> None:
        code = ("perm = \"get_%s_permissions\" % kind\nif name.startswith(\"get_\"): pass\n"
                "tool = f'tool_{verb}'\nlabel = \"app_\" + kind\nx = \"_run_%s\" % y\n")
        pre = {"get_", "tool_", "app_", "run_"}
        found = [m.group(0) for m in re.finditer(resolve.template_pattern(pre), code)]
        shapes = resolve.templates(found, pre)
        self.assertEqual(shapes, {"get_": {"_permissions"}, "tool_": {""}, "app_": {"*"}})
        words = {"user", "run", "requests_total", "storage_class"}
        self.assertTrue(resolve.assemblable("get_user_permissions", shapes, words))
        self.assertFalse(resolve.assemblable("get_storage_class", shapes, words))  # Django f72f420f17
        self.assertTrue(resolve.assemblable("tool_run", shapes, words))
        self.assertTrue(resolve.assemblable("app_requests_total", shapes, words))
        self.assertFalse(resolve.assemblable("run_fast", shapes, words | {"fast"}))  # `_run_%s` builds _run_

    def test_template_grammar_covers_go_verbs_subscripts_and_skips_non_name_tails(self) -> None:
        code = ('a := fmt.Sprintf("list_%v", k)\nb = f"set_{d[\'k\']}"\nc = "report_%s.json" % k\n'
                'e = "pair_%s_%s" % (x, y)\n')
        pre = {"list_", "set_", "report_", "pair_"}
        shapes = resolve.templates([m.group(0) for m in re.finditer(resolve.template_pattern(pre), code)], pre)
        self.assertEqual(shapes, {"list_": {""}, "set_": {""}, "pair_": {"*"}})
        bare = "call(run_%s, y)\nx = $(make_$kind)\n"
        found = [m.group(0) for m in re.finditer(resolve.template_pattern({"run_", "make_"}), bare)]
        self.assertEqual(resolve.templates(found, {"run_", "make_"}), {"run_": {"*"}, "make_": {"*"}})


class AuditFixtureTest(unittest.TestCase):
    def test_every_finding_class(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            r = audit.run(fixture.build(Path(d)), scope.Scope(), noisy=True)
        pick = lambda keep: {(f.mention.doc, f.mention.text) for f in r.findings if keep(f)}
        self.assertEqual(pick(lambda f: f.certain and f.kind not in ("stale-param", "removed-label")),
                         fixture.EXPECTED_DRIFT)
        self.assertEqual(pick(lambda f: f.kind == "removed-label"), fixture.EXPECTED_LABEL)
        self.assertEqual(pick(lambda f: f.kind == "unknown-label"), fixture.EXPECTED_LABEL_UNKNOWN)
        self.assertEqual(pick(lambda f: f.kind == "stale-param"),
                         fixture.EXPECTED_STALE if structure.available() else set())
        self.assertEqual(pick(lambda f: f.kind in ("unknown-name", "unknown-path") and not f.mention.noisy),
                         fixture.EXPECTED_UNKNOWN)
        self.assertEqual(pick(lambda f: f.kind == "unknown-built"), fixture.EXPECTED_ASSEMBLED)
        self.assertEqual(pick(lambda f: f.kind == "unknown-in-tree"), fixture.EXPECTED_IN_TREE)
        self.assertEqual(pick(lambda f: f.kind == "generated-name"), fixture.EXPECTED_GENERATED)
        self.assertEqual(pick(lambda f: f.mention.noisy), fixture.EXPECTED_NOISY)
        renamed = [f for f in r.findings if f.mention.text == "src/old_name.py"]
        self.assertEqual(renamed[0].change.renamed_to if renamed[0].change else None, "src/new_name.py")


if __name__ == "__main__":
    unittest.main()
