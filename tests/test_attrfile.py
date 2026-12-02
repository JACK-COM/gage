"""The attributes-file block `gage scope` edits. Run from the repo root:
python3 -m unittest discover -s tests -t ."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import attrfile, picker  # noqa: E402
from gagelib.attrfile import Entry  # noqa: E402


class AttrFileTest(unittest.TestCase):
    def test_patterns(self) -> None:
        self.assertEqual(attrfile.pattern_for("blog", True), "blog/**")
        self.assertEqual(attrfile.pattern_for("docs/blog/", True), "docs/blog/**")
        self.assertEqual(attrfile.pattern_for("NOTES.md", False), "/NOTES.md")
        self.assertEqual(attrfile.pattern_for("docs/a.md", False), "docs/a.md")
        self.assertEqual(attrfile.pattern_for("**/blog/**", True, is_glob=True), "**/blog/**")
        self.assertEqual(attrfile.pattern_for(".", True), "**")
        self.assertEqual(attrfile.pattern_for("[draft]/x?.md", False), "\\[draft]/x\\?.md")
        with self.assertRaises(attrfile.AttrFileError):
            attrfile.pattern_for("!x/**", True, is_glob=True)

    def test_adds_a_block_and_keeps_other_lines(self) -> None:
        text = "*.png binary\n"
        new = attrfile.edit(text, {"blog/**": "read", "ex/**": "ignore"})
        self.assertEqual(new, "*.png binary\n\n" + attrfile.BEGIN + "\nblog/** -gage-history -gage-ignore\n"
                         "ex/** gage-ignore\n# gage: end\n")
        self.assertEqual(attrfile.entries(new), [Entry("blog/**", "read"), Entry("ex/**", "ignore")])

    def test_replaces_removes_and_drops_an_empty_block(self) -> None:
        text = attrfile.edit("a binary\n", {"blog/**": "read"})
        text = attrfile.edit(text, {"blog/**": "history"})
        self.assertEqual(attrfile.entries(text), [Entry("blog/**", "history")])
        self.assertEqual(attrfile.edit(text, remove={"blog/**"}), "a binary\n")
        self.assertEqual(attrfile.edit("", remove={"x"}), "")

    def test_block_in_the_middle_keeps_lines_after_it(self) -> None:
        text = "a binary\n" + attrfile.BEGIN + "\nblog/** gage-history -gage-ignore\n# gage: end\nz binary\n"
        new = attrfile.edit(text, {"ex/**": "ignore"})
        self.assertTrue(new.endswith("# gage: end\nz binary\n"))
        self.assertEqual([e.pattern for e in attrfile.entries(new)], ["blog/**", "ex/**"])

    def test_quoted_patterns_round_trip(self) -> None:
        for pattern in ("my docs/**", 'q"uote/**', "back\\slash/**", "hash#/**"):
            with self.subTest(pattern=pattern):
                new = attrfile.edit("", {pattern: "history"})
                self.assertEqual(attrfile.entries(new), [Entry(pattern, "history")])

    def test_reworded_begin_marker_is_still_the_block(self) -> None:
        text = "# gage: begin (mine)\nblog/** gage-history -gage-ignore\n# gage: end\n"
        self.assertEqual(attrfile.edit(text, remove={"blog/**"}), "")

    def test_diff(self) -> None:
        self.assertIn("+blog/** gage-history", attrfile.diff("", attrfile.edit("", {"blog/**": "history"}), "x"))


class AttrFileSafetyTest(unittest.TestCase):
    """Each case is a way an earlier writer lost or garbled a user's file."""
    B, E = attrfile.BEGIN, attrfile.END

    def test_block_without_an_end_is_refused(self) -> None:
        text = f"a binary\n{self.B}\nblog/** gage-history\n*.x text\n# my note\nz binary\n"
        with self.assertRaises(attrfile.AttrFileError):
            attrfile.edit(text, {"ex/**": "ignore"})

    def test_two_blocks_are_refused(self) -> None:
        text = f"{self.B}\n{self.E}\n{self.B}\n{self.E}\n"
        with self.assertRaises(attrfile.AttrFileError):
            attrfile.edit(text, {"ex/**": "ignore"})

    def test_a_comment_that_starts_like_the_marker_is_not_a_block(self) -> None:
        text = "# gage: beginning notes\nz binary\n"
        self.assertEqual(attrfile.edit(text, remove={"x"}), text)
        self.assertTrue(attrfile.edit(text, {"ex/**": "ignore"}).startswith(text))

    def test_lines_gage_did_not_write_inside_the_block_are_kept(self) -> None:
        text = f"{self.B}\nblog/** gage-history text\n# why\nex/** gage-ignore\n{self.E}\n"
        new = attrfile.edit(text, remove={"ex/**"})
        self.assertEqual(new, f"{self.B}\nblog/** gage-history text\n# why\n{self.E}\n")

    def test_crlf_and_odd_separators_survive(self) -> None:
        text = "a\x0cb binary\r\n*.png binary\r\n"
        new = attrfile.edit(text, {"ex/**": "ignore"})
        self.assertTrue(new.startswith(text))
        self.assertTrue(all(line.endswith("\r\n") for line in new.splitlines(keepends=True) if "\n" in line))
        self.assertEqual(attrfile.edit(new, remove={"ex/**"}), text)

    def test_missing_final_newline(self) -> None:
        new = attrfile.edit("a binary", {"ex/**": "ignore"})
        self.assertTrue(new.startswith("a binary\n\n" + self.B))

    def test_untouched_file_is_returned_as_is(self) -> None:
        for text in ("a binary", "a\n\n\n", ""):
            self.assertEqual(attrfile.edit(text, remove={"x"}), text)

    def test_add_then_remove_restores_the_file(self) -> None:
        text = "*.png binary\n"
        self.assertEqual(attrfile.edit(attrfile.edit(text, {"a/**": "read"}), remove={"a/**"}), text)

    def test_a_parent_rule_never_overrides_its_child(self) -> None:
        text = attrfile.edit("", {"a/**": "ignore", "a/b/**": "read"})
        text = attrfile.edit(text, {"a/**": "history"})
        self.assertEqual([e.pattern for e in attrfile.entries(text)], ["a/**", "a/b/**"])

    def test_other_encodings_round_trip(self) -> None:
        text = b"# caf\xe9\n".decode("utf-8", "surrogateescape")
        new = attrfile.edit(text, {"ex/**": "ignore"})
        self.assertTrue(new.encode("utf-8", "surrogateescape").startswith(b"# caf\xe9\n"))


class AttrFileOrderTest(unittest.TestCase):
    """A rule's place in the block decides whether it wins; each case once lost."""
    B, E = attrfile.BEGIN, attrfile.END

    def patterns(self, text: str) -> list[str]:
        return [ln.pattern or "" for ln in attrfile.parse(text).block]

    def test_a_file_under_a_glob_parent_goes_after_it(self) -> None:
        text = attrfile.edit("", {"**/vendor/**": "ignore"})
        text = attrfile.edit(text, {"vendor/keep.md": "read"})
        self.assertEqual(self.patterns(text), ["**/vendor/**", "vendor/keep.md"])
        # A glob goes last, where it wins: Gage does not guess how globs and paths overlap.
        text = attrfile.edit("", {"/docs/a.md": "read"})
        text = attrfile.edit(text, {"**/docs/**": "ignore"})
        self.assertEqual(self.patterns(text), ["/docs/a.md", "**/docs/**"])

    def test_hand_written_lines_keep_their_place(self) -> None:
        text = f"{self.B}\ndocs/** gage-ignore\ndocs/a/** -gage-ignore other=1\n{self.E}\n"
        new = attrfile.edit(text, {"/README.md": "history"})
        self.assertEqual(self.patterns(new), ["docs/**", "docs/a/**", "/README.md"])
        self.assertIn("docs/a/** -gage-ignore other=1\n", new)

    def test_a_replaced_rule_keeps_its_place_and_others_their_text(self) -> None:
        text = f"{self.B}\na/**\tgage-ignore\nb/** gage-history\n{self.E}\n"
        new = attrfile.edit(text, {"a/**": "read"})
        self.assertEqual(new, f"{self.B}\na/** -gage-history -gage-ignore\nb/** gage-history\n{self.E}\n")

    def test_lines_with_escapes_gage_does_not_write_are_kept(self) -> None:
        text = f'{self.B}\n"/caf\\303\\251.md" gage-ignore\n"/a\\nb" gage-history\n{self.E}\n'
        self.assertEqual(attrfile.entries(text), [])
        self.assertTrue(attrfile.edit(text, {"x/**": "read"}).startswith(text[:-len(self.E) - 1]))

    def test_attribute_order_does_not_matter_and_a_hand_clash_is_refused(self) -> None:
        text = f"{self.B}\n/z -gage-ignore -gage-history\n/y gage-ignore other\n{self.E}\n"
        self.assertEqual(attrfile.entries(text), [Entry("/z", "read")])
        self.assertIn("/z gage-history", attrfile.edit(text, {"/z": "history"}))
        with self.assertRaises(attrfile.AttrFileError):
            attrfile.edit(text, {"/y": "history"})

    def test_patterns_git_would_misread_are_escaped_or_refused(self) -> None:
        self.assertEqual(attrfile.pattern_for("back\\slash.md", False), "/back\\\\slash.md")
        self.assertEqual(attrfile.pattern_for("!vendor", True), "\\!vendor/**")
        for bad in ("do*/", "x\n** gage-ignore", "!x/**"):
            with self.subTest(bad=bad), self.assertRaises(attrfile.AttrFileError):
                attrfile.pattern_for(bad, True, is_glob=True)
        with self.assertRaises(attrfile.AttrFileError):
            attrfile.pattern_for("a\rb.md", False)

    def test_duplicate_lines_for_a_pattern_become_one(self) -> None:
        h = attrfile.ATTRS["history"]
        text = f"{self.B}\n*.md {h}\n/a.md gage-ignore\n*.md {h}\n{self.E}\n"
        new = attrfile.edit(text, {"*.md": "ignore"})
        self.assertEqual(self.patterns(new), ["*.md", "/a.md"])
        self.assertEqual(attrfile.entries(new)[0], Entry("*.md", "ignore"))
        self.assertEqual(self.patterns(attrfile.edit(text, remove={"*.md"})), ["/a.md"])

    def test_a_directory_goes_before_the_rules_under_it(self) -> None:
        text = attrfile.edit("", {"docs/api/**": "history", "/docs/a.md": "read"})
        text = attrfile.edit(text, {"docs/**": "ignore", "**": "history"})
        self.assertEqual(self.patterns(text), ["**", "docs/**", "docs/api/**", "/docs/a.md"])


class PickerDefaultTest(unittest.TestCase):
    def test_a_block_only_pattern_can_go_back_to_default(self) -> None:
        existing = [Entry("docs/*/x.md", "ignore")]
        rows = picker.build_rows([], lambda _: "doc", existing, [])
        self.assertEqual(rows[0].options()[-1], "default")
        rows[0].cycle()  # ignore -> default
        self.assertEqual(rows[0].choice, "default")
        self.assertEqual(picker.changes(rows, existing), ({}, {"docs/*/x.md"}))

    def test_a_path_no_line_can_name_is_skipped_with_a_reason(self) -> None:
        skipped: list[str] = []
        rows = picker.build_rows(["a\rb.md"], lambda _: "doc", [], [("a\rb.md", False)], skipped)
        self.assertEqual(rows, [])
        self.assertIn("control character", skipped[0])

    def test_the_prompt_refuses_default_on_a_row_with_a_built_in_rule(self) -> None:
        rows = picker.build_rows(["docs/a.md"], lambda _: "doc", [], [("docs", True)])
        out: list[str] = []
        answers = iter(["1=d\n", "\n"])
        picker.pick_prompt(rows, lambda: next(answers), out.append)
        self.assertEqual(rows[0].choice, "read")
        self.assertTrue(any("Skipped" in line for line in out))


class PickerTest(unittest.TestCase):
    DOCS = ["README.md", "CHANGELOG.md", "docs/a.md", "docs/blog/2024/p.md", "docs/blog/2025/q.md",
            "web/node_modules/x/README.md", "a/b/c/d.md"]

    def test_candidates_stop_at_depth_unless_left_out(self) -> None:
        self.assertEqual(picker.candidates(self.DOCS), [
            ("CHANGELOG.md", False), ("a", True), ("a/b", True), ("docs", True), ("docs/blog", True),
            ("web", True), ("web/node_modules", True)])

    def rows(self, existing: list[Entry] | None = None) -> list[picker.Row]:
        from gagelib import scope
        return picker.build_rows(self.DOCS, lambda p: scope.place(p).kind, existing or [])

    def test_rows_start_at_the_current_choice_and_write_only_departures(self) -> None:
        rows = self.rows()
        by = {r.path: r for r in rows}
        self.assertEqual((by["docs/blog/"].builtin, by["docs/blog/"].choice), ("history", "history"))
        self.assertEqual(picker.changes(rows, []), ({}, set()))
        by["docs/blog/"].cycle()  # history -> ignore
        by["docs/blog/"].cycle()  # ignore -> read
        by["CHANGELOG.md"].choice = "read"
        self.assertEqual(picker.changes(rows, []), ({"docs/blog/**": "read", "/CHANGELOG.md": "read"}, set()))

    def test_returning_to_the_built_in_choice_drops_the_line(self) -> None:
        existing = [Entry("docs/blog/**", "read"), Entry("**/gen/**", "ignore")]
        from gagelib import scope
        in_force = lambda p: "doc" if p.startswith("docs/blog/") else scope.place(p).kind  # noqa: E731
        rows = picker.build_rows(self.DOCS, in_force, existing)
        by = {r.path: r for r in rows}
        self.assertEqual(by["**/gen/**"].builtin, None)  # a glob already written stays on the list
        by["docs/blog/"].choice = "history"
        self.assertEqual(picker.changes(rows, existing), ({}, {"docs/blog/**"}))

    def test_returning_to_the_built_in_choice_over_an_outside_rule_writes_a_line(self) -> None:
        from gagelib import scope
        in_force = lambda p: "doc" if p.startswith("docs/blog/") else scope.place(p).kind  # noqa: E731
        rows = picker.build_rows(self.DOCS, in_force, [])  # a hand-written line reads the blog
        by = {r.path: r for r in rows}
        by["docs/blog/"].choice = "history"
        self.assertEqual(picker.changes(rows, []), ({"docs/blog/**": "history"}, set()))

    def test_prompt(self) -> None:
        rows = self.rows()
        answers = iter(["9=i 2=h bogus\n", "\n"])
        lines: list[str] = []
        self.assertTrue(picker.pick_prompt(rows, lambda: next(answers), lines.append))
        self.assertEqual(len(rows), 7)  # so `9=i` is out of range and skipped
        self.assertEqual(rows[1].choice, "history")
        self.assertTrue(any("Skipped '9=i'" in l for l in lines))
        self.assertTrue(any("Skipped 'bogus'" in l for l in lines))
        lines.clear()
        answers = iter(["\u00b2=h\n", "\n"])
        self.assertTrue(picker.pick_prompt(rows, lambda: next(answers), lines.append))
        self.assertTrue(any("Skipped" in line for line in lines))
        self.assertFalse(picker.pick_prompt(rows, lambda: "q\n", lines.append))
        self.assertFalse(picker.pick_prompt(rows, lambda: "", lines.append))


if __name__ == "__main__":
    unittest.main()
