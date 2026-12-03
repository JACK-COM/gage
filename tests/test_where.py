"""`--where`: reading the flags, narrowing a doc list by front matter, and saying why a
selection came up empty. Pure: the reader is a dict."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import where  # noqa: E402

DOCS = {
    "a.md": "---\ncategory: helpers\nstatus: live\n---\nA.\n",
    "b.md": "---\ncategory: guides\n---\nB.\n",
    "c.md": "---\ncategory: [helpers, guides]\nstatus: draft\n---\nC.\n",
    "d.md": "No front matter.\n",
    "e.md": "---\ncategory:\n  name: helpers\n---\nE.\n",
    "f.md": "+++\ncategory = \"helpers\"\n+++\nF.\n",
    "g.md": "+++\ntitle = \"x\"\n+++\nG.\n",
    "h.rst": ":category: helpers\n\nH.\n",
}


def narrow(*specs: str, docs: list[str] | None = None) -> where.Selection:
    return where.narrow(docs or sorted(DOCS), DOCS.get, where.terms(list(specs)))


class TermsTest(unittest.TestCase):
    def test_one_key_ors_its_values_and_keys_and(self) -> None:
        t = where.terms(["category=helpers", "status=live", " category = guides "])
        self.assertEqual(t, (("category", frozenset({"helpers", "guides"})), ("status", frozenset({"live"}))))
        self.assertEqual(where.describe(t), "category=guides or helpers and status=live")

    def test_a_malformed_or_nested_key_is_refused(self) -> None:
        for spec in ("category", "=helpers", "category=", "seo.title=x"):
            with self.assertRaises(where.WhereError, msg=spec):
                where.terms([spec])


class NarrowTest(unittest.TestCase):
    def test_a_scalar_or_a_list_holding_the_value_selects(self) -> None:
        s = narrow("category=helpers")
        self.assertEqual(s.docs, ["a.md", "c.md"])
        self.assertEqual(s.in_scope, len(DOCS))
        self.assertEqual(s.values["category"], {"helpers", "guides"})
        self.assertEqual(s.no_format, ["h.rst"])

    def test_keys_and(self) -> None:
        self.assertEqual(narrow("category=helpers", "status=live").docs, ["a.md"])
        self.assertEqual(narrow("category=helpers", "category=guides").docs, ["a.md", "b.md", "c.md"])

    def test_what_cannot_be_judged_is_in_doubt_never_left_out(self) -> None:
        s = narrow("category=helpers")
        doubt = dict(s.doubt)
        self.assertIn("cannot compare", doubt["e.md"])
        self.assertIn("category:", doubt["f.md"])
        self.assertEqual([d for d, _ in s.unread], ["g.md"])
        self.assertIn("could not be read", dict(where.narrow(["x.md"], lambda _: None, where.terms(["k=v"])).doubt)["x.md"])

    def test_a_false_key_decides_before_an_uncomparable_one(self) -> None:
        docs = {"x.md": "---\nstatus: draft\ncategory:\n  - a: 1\n---\n"}
        s = where.narrow(["x.md"], docs.get, where.terms(["category=helpers", "status=live"]))
        self.assertEqual((s.docs, s.doubt), ([], []))

    def test_the_line_says_what_the_gate_covered(self) -> None:
        self.assertEqual(narrow("category=helpers").line(),
                         "Selected 2 docs where category=helpers (of 8 in scope; 2 in doubt, "
                         "1 reStructuredText, whose front matter Gage does not read)")


class WhyEmptyTest(unittest.TestCase):
    def test_each_cause_is_named(self) -> None:
        self.assertIn("guides, helpers", where.why_empty(narrow("category=nope"), {}))
        many = {f"{n:02}.md": f"---\nk: v{n:02}\n---\n" for n in range(15)}
        self.assertTrue(where.why_empty(where.narrow(sorted(many), many.get, where.terms(["k=x"])), {})
                        .endswith("v10, v11 and 3 more"))
        self.assertIn("no doc in scope has kind", where.why_empty(narrow("kind=x"), {}))
        empty = {"x.md": "---\ncategory:\n---\n"}
        self.assertEqual(where.why_empty(where.narrow(["x.md"], empty.get, where.terms(["category=a"])), {}),
                         "every doc in scope that has category leaves it empty")
        odd = {"x.md": "---\ncategory: a\x1b[31m\n---\n"}  # a real escape byte
        self.assertIn("'a\\x1b[31m'", where.why_empty(where.narrow(["x.md"], odd.get, where.terms(["category=b"])), {}))
        self.assertIn("matches all of", where.why_empty(narrow("category=guides", "status=live"), {}))
        none = where.narrow(["d.md", "h.rst"], DOCS.get, where.terms(["category=helpers"]))
        self.assertIn("no doc in scope has front matter", where.why_empty(none, {}))
        self.assertIn("(1 reStructuredText", where.why_empty(none, {}))
        self.assertEqual(where.why_empty(none, {"history": 2, "ignored": 1}),
                         "3 docs match category=helpers, but scope leaves them out (history: 2, ignored: 1); "
                         "`gage scope PATH` names the rule")

    def test_merge_prefixes_a_nested_selection(self) -> None:
        inner = narrow("category=helpers", docs=["a.md", "e.md"])
        got = where.merge(narrow("category=helpers", docs=["b.md"]), inner, "api/")
        self.assertEqual((got.docs, got.doubt[0][0], got.in_scope), (["api/a.md"], "api/e.md", 3))


if __name__ == "__main__":
    unittest.main()
