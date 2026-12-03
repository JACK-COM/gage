"""The reStructuredText reader: what it extracts, what it skips, and what it marks noted."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import mentions  # noqa: E402


def read(text: str, noisy: bool = False) -> list[tuple[int, str, bool, bool]]:
    return [(m.line, m.text, m.noisy, m.noted) for m in mentions.extract("docs/api.rst", text, noisy)]


class ExtractTest(unittest.TestCase):
    def test_roles_take_the_target_without_tilde_bang_title_or_call(self) -> None:
        got = read("See :class:`~acme.Client`, :meth:`Send <acme.Client.send>`, "
                   ":func:`!acme.helper()` and :py:attr:`acme.Client.timeout`.\n", noisy=True)
        self.assertEqual([t for _, t, _, _ in got],
                         ["acme.Client", "acme.Client.send", "acme.helper", "acme.Client.timeout"])

    def test_non_code_roles_and_intersphinx_targets_are_not_read(self) -> None:
        self.assertEqual(read("See :ref:`retry_policy`, :doc:`api_guide` and :class:`python:ssl.SSLContext`.\n"), [])

    def test_double_backtick_literals_are_read_and_single_backticks_only_when_noisy(self) -> None:
        text = "Set ``max_retries`` and `connection_from_host`; see `Guide <https://x.io>`_.\n"
        self.assertEqual(read(text), [(1, "max_retries", False, False)])
        self.assertEqual(read(text, noisy=True)[-1], (1, "connection_from_host", True, False))

    def test_autodoc_targets_take_the_module_context(self) -> None:
        got = read(".. module:: acme\n\n.. autofunction:: decode_gzip\n\n"
                   ".. autoclass:: acme.Client\n   :members:\n   :caption: uses ``not_this``\n\n"
                   ".. py:function:: get_session(url, params=None)\n")
        self.assertEqual([(n, t) for n, t, _, _ in got], [(3, "acme.decode_gzip"), (5, "acme.Client"), (9, "get_session")])

    def test_code_blocks_literal_blocks_doctests_comments_and_grammar_are_skipped(self) -> None:
        text = ("Before::\n\n    ``in_literal``\n\n"
                ".. code-block:: python\n\n    from acme import ``in_code``\n\n"
                ">>> import in_doctest_x\n\n"
                ".. a comment naming ``in_comment``\n   still the comment ``in_comment_body``\n\n"
                ".. productionlist::\n   rule: `in_grammar`\n\n"
                "After ``live_name``.\n")
        self.assertEqual([t for _, t, _, _ in read(text, noisy=True)], ["live_name"])

    def test_deprecation_bodies_and_removal_sections_are_noted(self) -> None:
        text = (".. deprecated:: 2.0\n   ``old_name`` goes away.\n\nThen ``kept_name``.\n\n"
                "Removed features\n================\n\n``gone_name`` left.\n\n"
                "Usage\n=====\n\n``live_name`` stays.\n")
        got = {t: noted for _, t, _, noted in read(text)}
        self.assertEqual(got, {"old_name": True, "kept_name": False, "gone_name": True, "live_name": False})

    def test_a_removal_clause_is_noted_up_to_its_successor(self) -> None:
        got = {t: noted for _, t, _, noted in read("``old_call`` was removed in favor of ``new_call``.\n")}
        self.assertEqual(got, {"old_call": True, "new_call": False})

    def test_a_wrapped_note_is_read_across_its_lines_and_stops_at_an_item(self) -> None:
        text = ("This release removes the\n``old_opt`` option.\n\n``kept_x`` stays.\n\n"
                "- Removed\n  ``wrapped_a``\n- Added ``b_two``\n")
        got = {t: noted for _, t, _, noted in read(text)}
        self.assertEqual(got, {"old_opt": True, "kept_x": False, "wrapped_a": True, "b_two": False})

    def test_a_present_tense_cue_needs_an_object_across_blanked_literals(self) -> None:
        # A blanked literal keeps a marker, so `removes ``old_y``` still has an object.
        got = {t: noted for _, t, _, noted in read("``flush_x()`` removes stale entries.\n\nThis removes ``old_y``.\n")}
        self.assertEqual(got, {"flush_x()": False, "old_y": True})

    def test_an_argument_less_directive_body_is_read(self) -> None:
        got = read(".. note::\n\n   uses ``body_x``\n\n.. seealso::\n\n   :func:`acme.helper`\n")
        self.assertEqual([t for _, t, _, _ in got], ["body_x", "acme.helper"])

    def test_other_language_domains_are_not_read(self) -> None:
        text = (".. c:function:: PyList_New(n)\n\n.. js:module:: foo\n\n.. autofunction:: bar_baz\n\n"
                "See :cpp:class:`Foo::Bar`, :js:func:`fetch_data` and :py:func:`acme.run_it`.\n")
        self.assertEqual([t for _, t, _, _ in read(text)], ["bar_baz", "acme.run_it"])

    def test_a_none_module_resets_the_context(self) -> None:
        got = read(".. module:: acme\n\n.. py:currentmodule:: None\n\n.. autoclass:: Client\n")
        self.assertEqual([t for _, t, _, _ in got], ["Client"])

    def test_line_numbers_count_only_newlines_and_tabs_indent_eight(self) -> None:
        self.assertEqual(read("a\x0cb\n``live_a``\n")[0][0], 2)
        self.assertEqual(read("  .. code-block:: py\n\n\t``x_in``\n\n``x_out``\n")[0][1], "x_out")

    def test_versionchanged_notes_only_its_removal_clauses(self) -> None:
        got = {t: noted for _, t, _, noted in read(
            ".. versionchanged:: 2.0\n   Added ``new_opt``; removed ``old_opt``.\n")}
        self.assertEqual(got, {"new_opt": False, "old_opt": True})

    def test_names_the_docs_own_examples_define_are_not_mentions(self) -> None:
        text = (".. code-block:: python\n\n    def dictfetchall(cursor):\n        pass\n\n"
                ">>> class MultiEmailField(Field): pass\n\n"
                "Call ``dictfetchall()`` and ``MultiEmailField.clean()``, not ``acme.fetch_all``.\n")
        got = {m.text: m.local for m in mentions.extract("docs/api.rst", text)}
        self.assertEqual(got, {"dictfetchall()": True, "MultiEmailField.clean()": True, "acme.fetch_all": False})

    def test_only_top_level_parameters_are_read_from_a_signature(self) -> None:
        from gagelib import rst
        self.assertEqual(rst._params("foo(a, b=f(x, y), c: Dict[str, int]=None, *args, **kw) -> X"),
                         {"a", "b", "c", "args", "kw"})
        self.assertEqual(rst._params("foo(a[, b[, c]])"), {"a", "b", "c"})
        self.assertEqual(rst._params("split([sep[, maxsplit]])"), {"sep", "maxsplit"})
        self.assertEqual(rst._params("range([start,] stop[, step])"), {"start", "stop", "step"})

    def test_an_unlinked_role_is_read_only_when_noisy(self) -> None:
        text = "See :attr:`!the_answer` and :meth:`!~acme.old` beside :func:`acme.live`.\n"
        self.assertEqual([t for _, t, _, _ in read(text)], ["acme.live"])
        self.assertEqual([(t, loud) for _, t, loud, _ in read(text, noisy=True)],
                         [("the_answer", True), ("acme.old", True), ("acme.live", False)])

    def test_a_directive_signatures_parameters_are_doc_local(self) -> None:
        text = ".. class:: FileResponse(open_file, *args, as_attachment=False, **kwargs)\n\n   Reads ``open_file``.\n"
        self.assertEqual({m.text: m.local for m in mentions.extract("docs/a.rst", text)},
                         {"FileResponse": False, "open_file": True})

    def test_markdown_examples_define_names_too(self) -> None:
        text = ("```js\nconst fetcher = make()\n```\n```toml\nmax_retries = 3\n```\n"
                "Pass `fetcher.run()` to `acme.start`; set `max_retries`.\n")
        got = {m.text: m.local for m in mentions.extract("docs/a.md", text)}
        self.assertEqual(got, {"fetcher.run()": True, "acme.start": False, "max_retries": False})

    def test_country_domains_and_data_files(self) -> None:
        self.assertEqual([mentions.classify(t) for t in ("djangocon.eu", "volcano.tif", "tnsnames.ora", "tensor.to()",
                                                         "ssl_opts.ca", "self.ch")],
                         [None, "path", "path", "name", "name", "name"])


if __name__ == "__main__":
    unittest.main()
