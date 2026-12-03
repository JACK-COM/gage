"""Front matter for `--where`: which blocks are read, which are named as unreadable, and
which keys an unreadable block starts a line with."""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import frontmatter as fm  # noqa: E402

CATEGORY = frozenset({"helpers"})


class ParseTest(unittest.TestCase):
    def test_flat_keys_lists_and_comments_are_read(self) -> None:
        b = fm.parse("---\n# a comment\ntitle: Retry\n\ncategory: helpers  # grouped\ntags: [a, 'b']\n"
                     "aliases:\n  - one\n  - \"two\"\nLast updated: 2026-01-01\n...\nbody\n")
        self.assertEqual(b.kind, "yaml")
        self.assertEqual(b.fields, {"title": ("Retry",), "category": ("helpers",), "tags": ("a", "b"),
                                    "aliases": ("one", "two"), "Last updated": ("2026-01-01",)})

    def test_values_are_raw_text_never_yaml_semantics(self) -> None:
        b = fm.parse("---\ndraft: on\nn: 007\n---\n")
        self.assertEqual(b.fields, {"draft": ("on",), "n": ("007",)})

    def test_quoted_keys_select(self) -> None:
        for line in ('"category": helpers', "'category': helpers"):
            self.assertTrue(fm.matches(fm.parse(f"---\n{line}\n---\n"), "category", CATEGORY), line)

    def test_nested_values_under_other_keys_are_opaque(self) -> None:
        # Docusaurus, Hugo and Jekyll nest maps and fold scalars in ordinary front matter.
        b = fm.parse("---\nsidebar_custom_props:\n  badge: new\ndescription: >\n  folded\n  text\n"
                     "category: helpers\n---\n")
        self.assertEqual(b.kind, "yaml")
        self.assertTrue(fm.matches(b, "category", CATEGORY))
        self.assertIsNone(b.fields["sidebar_custom_props"])

    def test_a_nested_or_multi_line_selected_key_cannot_be_compared(self) -> None:
        for text in ("---\ncategory:\n  name: helpers\n---\n", "---\ncategory: |\n  helpers\n---\n",
                     "---\ncategory: helpers\n  and more\n---\n"):
            self.assertIsNone(fm.matches(fm.parse(text), "category", CATEGORY), text)

    def test_lists_match_by_containment_and_scalars_exactly(self) -> None:
        self.assertTrue(fm.matches(fm.parse("---\ncategory: [guides, helpers]\n---\n"), "category", CATEGORY))
        self.assertFalse(fm.matches(fm.parse("---\ncategory: Helpers\n---\n"), "category", CATEGORY))
        self.assertFalse(fm.matches(fm.parse("---\ntitle: x\n---\n"), "category", CATEGORY))

    def test_an_unclosed_fence_is_a_thematic_break(self) -> None:
        self.assertEqual(fm.parse("---\n\nIntro.\n\n```yaml\ncategory: helpers\n```\n").kind, "none")
        self.assertEqual(fm.parse("# Title\n---\ncategory: helpers\n---\n").kind, "none")
        self.assertEqual(fm.parse("+++\ncategory = 'helpers'\n").kind, "none")

    def test_toml_front_matter_is_unread_and_names_its_keys(self) -> None:
        b = fm.parse("+++\ntitle = 'x'\ncategory = 'helpers'\n+++\nbody\n")
        self.assertEqual((b.kind, b.reason), ("unread", "TOML front matter"))
        self.assertIn("category", b.heads)

    def test_a_haiku_mentioning_the_key_mid_line_is_not_front_matter(self) -> None:
        b = fm.parse("---\nyes it is absurd\nto see that `category:`\nis in this haiku\n---\n")
        self.assertEqual(b.kind, "unread")
        self.assertNotIn("category", b.heads)

    def test_a_haiku_with_a_line_starting_with_the_key_names_it(self) -> None:
        b = fm.parse("---\nyes it is absurd\ncategory: absurd\nis in this haiku\n---\n")
        self.assertEqual(b.kind, "unread")
        self.assertIn("category", b.heads)

    def test_a_byte_order_mark_and_crlf_line_ends_are_read(self) -> None:
        for text in ("\ufeff---\r\ncategory: helpers\r\n---\r\n", "---\r\ncategory: helpers\r\n---\r\n"):
            b = fm.parse(text)
            self.assertEqual((b.kind, fm.matches(b, "category", CATEGORY)), ("yaml", True), repr(text))
        self.assertIn("category", fm.parse("\ufeff+++\r\ncategory = 'x'\r\n+++\r\n").heads)
        # A lone CR is not a line end.
        self.assertEqual(fm.parse("---\rcategory: helpers\r---\r").kind, "none")

    def test_quoted_values_keep_colons_and_hashes_and_drop_a_trailing_comment(self) -> None:
        b = fm.parse("---\na: \"x: y # z\"\nb: \"helpers\" # grouped\nc:\n  - 'helpers'  # one\n"
                     "d: \"a\" \"b\"\n---\n")
        self.assertEqual(b.fields, {"a": ("x: y # z",), "b": ("helpers",), "c": ("helpers",), "d": None})

    def test_keys_may_hold_colons_not_followed_by_space_or_lead_with_a_dash(self) -> None:
        b = fm.parse("---\na:b: c\nhttp://x.com: y\n-foo: bar\n---\n")
        self.assertEqual(b.fields, {"a:b": ("c",), "http://x.com": ("y",), "-foo": ("bar",)})

    def test_inline_lists_split_outside_quotes_and_drop_a_trailing_comment(self) -> None:
        b = fm.parse("---\na: [x, \"y, z\"] # c\nb: [x, [y]]\nc: [x\nd: {x: 1}\n---\n")
        self.assertEqual(b.fields, {"a": ("x", "y, z"), "b": None, "c": None, "d": None})

    def test_values_that_cannot_be_compared_are_none(self) -> None:
        # A scalar or inline list with items under it, a list of maps, a nested list, a duplicate key, an anchor.
        b = fm.parse("---\na: x\n  - y\nb: [x]\n  - y\nc:\n  - k: 1\nd:\n  - - x\ne: one\ne: two\n"
                     "f: &anchor x\n---\n")
        self.assertEqual(b.fields, {k: None for k in "abcdef"})

    def test_an_empty_value_is_an_empty_list(self) -> None:
        b = fm.parse("---\ncategory:\n---\n")
        self.assertEqual((b.fields, fm.matches(b, "category", CATEGORY)), ({"category": ()}, False))

    def test_matches_any_of_several_values(self) -> None:
        b = fm.parse("---\ncategory: guides\n---\n")
        self.assertTrue(fm.matches(b, "category", frozenset({"helpers", "guides"})))

    def test_fences(self) -> None:
        for text in ("", "---", "---\n", "----\nk: v\n----\n", "---\nk: v\n--- # c\n"):
            self.assertEqual(fm.parse(text).kind, "none", repr(text))
        for text in ("---\n---\n", "---\n...\n", "---  \nk: v\n---  \n"):
            self.assertEqual(fm.parse(text).kind, "yaml", repr(text))

    def test_an_unreadable_block_names_the_line(self) -> None:
        self.assertEqual(fm.parse("---\n  k: v\n---\n").reason,
                         "line 2: an indented line or list item before any key")
        self.assertEqual(fm.parse("---\nk: v\nprose here\n---\n").reason, "line 3: not a key, list item or comment")

    def test_nested_keys_count_as_heads(self) -> None:
        self.assertEqual(fm.parse("---\nparams:\n  category: x\n---\n").heads, {"params", "category"})

    def test_a_long_line_parses_in_linear_time(self) -> None:
        start = time.perf_counter()
        fm.parse("---\na" + " " * 50000 + "x\nk: a" + " " * 50000 + "x\n---\n")
        self.assertLess(time.perf_counter() - start, 0.1)


if __name__ == "__main__":
    unittest.main()
