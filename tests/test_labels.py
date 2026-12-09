"""UI labels: the markers a doc declares, the catalogs a repository declares, and drift."""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gagelib import cli, labels, repo, report
from test_repo_cli import TempRepo, git


def texts(doc: str, text: str, *names: str) -> list[tuple[int, str]]:
    return [(m.line, m.text) for m in labels.extract(doc, text, names)]


class MarkerTest(unittest.TestCase):
    def test_bold_splits_menu_paths_and_skips_code(self) -> None:
        text = ("On the left sidebar, select **Settings > CI/CD**, then **Save changes**.\n"
                "Use `**not a label**` here, and **[Linked label](https://x.test)**.\n"
                "```\n**in a fence**\n```\n"
                "Select __Close__ or <strong>Open file</strong>; **https://example.com** is no label.\n")
        self.assertEqual(texts("a.md", text, "bold"),
                         [(1, "CI/CD"), (1, "Save changes"), (1, "Settings"), (2, "Linked label"),
                          (6, "Close"), (6, "Open file")])

    def test_each_marker_reads_only_its_own_form(self) -> None:
        text = ('Click *Apply*, then “Done”, then **Bold**, then <UiText>Export</UiText>.\n'
                'Choose :menuselection:`File --> Save As...` or :guilabel:`&Cancel`.\n'
                'MyST: {guilabel}`Sign in`. An attribute href="not-a-label" is skipped.\n')
        self.assertEqual(texts("a.md", text, "italic"), [(1, "Apply")])
        self.assertEqual(texts("a.md", text, "quote"), [(1, "Done")])
        self.assertEqual(texts("a.md", text, "tag-UiText"), [(1, "Export")])
        self.assertEqual(texts("a.rst", text, "guilabel"), [(2, "&Cancel"), (2, "File"), (2, "Save As..."),
                                                          (3, "Sign in")])

    def test_a_quote_inside_a_label_stays(self) -> None:
        self.assertEqual(texts("a.rst", ':guilabel:`Add as "Needing edit"` and **"Done"**.\n', "guilabel", "bold"),
                         [(1, 'Add as "Needing edit"'), (1, "Done")])

    def test_rst_literal_blocks_are_skipped(self) -> None:
        text = "Run this::\n\n    **literal**\n\nThen select **Run**.\n"
        self.assertEqual(texts("a.rst", text, "bold"), [(5, "Run")])

    def test_a_removal_note_beside_a_label_notes_it_but_the_label_itself_does_not(self) -> None:
        got = {m.text: m.noted for m in labels.extract("a.md", "The **Export** button was removed.\n"
                                                                "Select **Remove** to delete it.\n", ["bold"])}
        self.assertEqual(got, {"Export": True, "Remove": False})

    def test_marker_values_are_checked(self) -> None:
        self.assertEqual(labels.markers("bold,tag-UiText,shortcode-label:key,shortcode-docs/label,nope"),
                         (["bold", "tag-UiText", "shortcode-label:key", "shortcode-docs/label"], ["nope"]))

    def test_a_shortcode_gives_its_key_whole(self) -> None:
        text = ('On the {{< label key="Settings|Review changes" >}} step, choose {{% label key="Save draft" %}}.\n'
                'Also {{< label "Positional key" >}}, {{< label >}}Enclosed key{{< /label >}} and {{< other key="Not this" >}}.\n'
                'Shown as code: `{{< label key="In a code span" >}}`.\n')
        self.assertEqual(texts("a.md", text, "shortcode-label:key"), [(1, "Save draft"), (1, "Settings|Review changes")])
        self.assertEqual(texts("a.md", text, "shortcode-label"), [(2, "Enclosed key"), (2, "Positional key")])
        self.assertEqual({m.kind for m in labels.extract("a.md", text, ["shortcode-label:key"])}, {labels.KEY_LABEL})

    def test_a_key_is_read_whole_and_only_from_its_own_attribute(self) -> None:
        long = "Settings|" + "a very long interface string " * 4
        text = (f'{{{{< label data-key="Not this" key="Save  draft..." >}}}} and {{{{< label key="*Bold*" >}}}}\n'
                f'{{{{< label key="{long}" >}}}}\n')
        self.assertEqual(texts("a.md", text, "shortcode-label:key"),
                         [(1, "*Bold*"), (1, "Save draft..."), (2, " ".join(long.split()))])


class CatalogTest(unittest.TestCase):
    def forms(self, path: str, text: str) -> set[str]:
        return {f for s in labels.strings_in(text, labels._format(path)) for f in labels._forms(s)}

    def test_formats(self) -> None:
        cases = {
            "en.po": ('msgid ""\nmsgstr ""\n\n#: app.rb:1\nmsgid "Pipelines|Run pipeline"\nmsgstr ""\n\n'
                      'msgid ""\n"Save "\n"draft"\nmsgstr ""\n\n#~ msgid "Obsolete"\n', {"pipelines|run pipeline",
                                                                                         "run pipeline", "save draft"}),
            "Localizable.strings": ('"save.title" = "Save draft";\n', {"save.title", "save draft"}),
            "strings.xml": ('<string name="save">Save draft</string>\n', {"save draft"}),
            "en.yml": ("en:\n  buttons:\n    save: Save draft\n    close: 'Close it'\n", {"save draft", "close it"}),
            "app.properties": ("# comment\nbutton.save=Save draft\n", {"save draft"}),
            "en.json": ('{"save": "Save draft", "nested": {"close": "Close \\"it\\""}}\n',
                        {"save", "save draft", "nested", "close", 'close "it"'}),
            # each shape a line-at-a-time reading lost
            "list.yml": ("- name: Save draft\n- Close it\n- url: http://x.io # note\n", {"save draft", "close it",
                                                                                         "http://x.io"}),
            "block.yml": ("help: |\n  Read the\n  manual\nlang: C# lang\nother: >-\n  Folded\n  text\n",
                          {"read the manual", "c# lang", "folded text"}),
            "res.xml": ('<string name="a">Save &amp; exit</string>\n<string name="b"><![CDATA[Use <b>it</b>]]></string>\n'
                        "<source>\n  Spread\n  over lines\n</source>\n<!-- Commented out -->\n",
                        {"save & exit", "use <b>it</b>", "spread over lines"}),
            "cont.properties": ("save = Save \\\n    draft\nquit\\u0020now: Quit \\u00e9t\\u00e9\n! comment\n",
                                {"save draft", "quit été"}),
        }
        for path, (text, want) in cases.items():
            with self.subTest(path=path):
                self.assertEqual(self.forms(path, text), want)

    def test_a_fragment_of_markup_reads_its_text(self) -> None:
        """A diff hunk can start inside a tag and end inside one."""
        self.assertEqual(list(labels.strings_in('name="a">Save draft</string>\n<string name="b', "xml")),
                         ["Save draft"])
        self.assertEqual(list(labels.strings_in("  Spread\n  over lines", "xml")), ["Spread\n  over lines"])

    def test_normalize_and_templates(self) -> None:
        self.assertEqual(labels.normalize("  Save  As…"), "save as")
        self.assertEqual(labels.normalize("&Cancel"), labels.normalize("_Cancel"))
        cats = labels.Catalogs(held={"run"})
        self.assertTrue(cats.holds("Run:"))
        self.assertTrue(labels.template("delete %{name}").fullmatch("delete project"))
        for bare in ("%{name}", "%s", "%{a} of %{b}", "{0} ({1})", "50% off"):
            with self.subTest(bare=bare):
                self.assertIsNone(labels.template(bare))
        # indexed by a word no placeholder touches, so "items" (against %{count}) is never the key
        held = labels.Catalogs()
        for form in ("delete %{name}", "%{count}items in cart"):
            held.add(form)
        self.assertEqual((held.holds("Delete project"), held.holds("3items in cart"), held.holds("Delete")),
                         (True, True, False))


class LabelAuditTest(TempRepo):
    def audit(self, *extra: str) -> dict:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root), *extra])
        return json.loads(out.getvalue())

    def setUp(self) -> None:
        super().setUp()
        self.commit({".gitattributes": "locale/*.po gage-catalog\ndocs/** gage-label=bold\n",
                     "locale/en.po": 'msgid "Pipelines|Run pipeline"\nmsgstr ""\n\nmsgid "Save draft"\nmsgstr ""\n\n'
                                     'msgid "Delete %{name}"\nmsgstr ""\n',
                     "app.py": "x = 1\n"}, "one")
        self.commit({"locale/en.po": 'msgid "Pipelines|Run pipeline"\nmsgstr ""\n\nmsgid "Delete %{name}"\nmsgstr ""\n'},
                    "drops Save draft")
        self.commit({"docs/guide.md": "Select **Run pipeline**, then **Save draft**, then **Delete project**.\n"
                                      "This is **really** important.\n",
                     "notes.md": "Bold here is **Save draft** but undeclared.\n"}, "docs")

    def test_a_label_a_catalog_lost_is_dated_drift(self) -> None:
        got = self.audit()
        kinds = {(f["doc"], f["text"]): f["kind"] for f in got["findings"]}
        self.assertEqual(kinds, {("docs/guide.md", "Save draft"): "removed-label",
                                 ("docs/guide.md", "really"): "unknown-label"})
        self.assertEqual({(l["docs"], l["labels"], l["catalogs"]) for l in [got["labels"]]}, {(1, 4, 1)})
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--root", str(self.root)])
        self.assertIn("UI labels: 4 in 1 doc marking them (gage-label), against 1 catalog", out.getvalue())
        self.assertIn("left the interface's catalogs in", out.getvalue())

    def test_a_template_a_catalog_lost_dates_the_label_it_stood_for(self) -> None:
        self.commit({"locale/en.po": 'msgid "Pipelines|Run pipeline"\nmsgstr ""\n'}, "drops Delete %{name}")
        kinds = {f["text"]: f["kind"] for f in self.audit()["findings"]}
        self.assertEqual(kinds["Delete project"], "removed-label")

    def test_a_label_in_a_catalog_deleted_since_dates_to_the_deletion(self) -> None:
        self.commit({"locale/old.po": 'msgid "Legacy export"\nmsgstr ""\n'}, "adds old")
        self.commit({"locale/old.po": None, "docs/legacy.md": "Use **Legacy export**.\n"}, "drops old")
        kinds = {f["text"]: f["kind"] for f in self.audit()["findings"]}
        self.assertEqual(kinds["Legacy export"], "removed-label")

    def test_drift_needs_the_quote_exact_and_liveness_any_case(self) -> None:
        self.commit({"docs/case.md": "Select **save draft**, then **RUN PIPELINE**.\n"}, "case")
        kinds = {(f["doc"], f["text"]): f["kind"] for f in self.audit()["findings"]}
        self.assertEqual(kinds[("docs/case.md", "save draft")], "unknown-label")
        self.assertNotIn(("docs/case.md", "RUN PIPELINE"), kinds)

    def test_scope_shows_the_declarations(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["scope", "--root", str(self.root)])
        self.assertIn("UI labels: 1 catalog (gage-catalog), 2 strings", out.getvalue())
        self.assertIn("  catalog      locale/en.po", out.getvalue())
        self.assertIn("  gage-label=bold: 1 doc", out.getvalue())

    def test_a_marked_catalog_git_does_not_track_is_named(self) -> None:
        # Only tracked files are read: an unstaged catalog once read as "No file is marked".
        self.commit({".gitattributes": "locale/*.po gage-catalog\nui/*.po gage-catalog\ndocs/** gage-label=bold\n",
                     "locale/en.po": None}, "untracks")
        (self.root / "ui").mkdir()
        (self.root / "ui" / "fr.po").write_text('msgid "Save draft"\nmsgstr ""\n')
        self.assertEqual(self.audit()["labels"]["untracked_catalogs"], ["ui/fr.po"])
        for argv in (["scope"], ["audit", "--all"]):
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                cli.main([*argv, "--root", str(self.root)])
            with self.subTest(argv=argv):
                self.assertIn("Marked gage-catalog but not tracked by git, so not read: ui/fr.po. "
                              "Stage it (git add) to read it.", out.getvalue())
                self.assertNotIn("No file is marked gage-catalog", out.getvalue())

    def test_an_unmarked_translation_keeps_no_label_live(self) -> None:
        # Translations lag their source: one still holding a dropped msgid once kept the label live.
        self.commit({"locale/fr/app.po": 'msgid "Save draft"\nmsgstr "Enregistrer"\n',
                     "ui/Base.lproj/App.STRINGS": '"Save draft" = "Save draft";\n'}, "lagging translations")
        kinds = {f["text"]: f["kind"] for f in self.audit()["findings"]}
        self.assertEqual(kinds["Save draft"], "removed-label")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["scope", "--root", str(self.root)])
        self.assertIn("Read as echoes, their strings keeping no label live: locale/fr/app.po, "
                      "ui/Base.lproj/App.STRINGS.", out.getvalue())

    def test_minus_gage_echo_reads_a_translation_as_code(self) -> None:
        self.commit({"locale/fr/app.po": 'msgid "Save draft"\nmsgstr ""\n'}, "lagging translation")
        self.assertIn("Save draft", {f["text"] for f in self.audit()["findings"]})
        self.commit({".gitattributes": "locale/*.po gage-catalog\ndocs/** gage-label=bold\n"
                                       "locale/fr/app.po -gage-echo\n"}, "opts back in")
        self.assertNotIn("Save draft", {f["text"] for f in self.audit()["findings"]})

    def test_gage_echo_takes_any_file_out(self) -> None:
        self.commit({"snap/page.html": "<button>Save draft</button>\n"}, "snapshot")
        self.assertNotIn("Save draft", {f["text"] for f in self.audit()["findings"]})
        self.commit({".gitattributes": "locale/*.po gage-catalog\ndocs/** gage-label=bold\nsnap/** gage-echo\n"},
                    "marks the snapshot")
        self.assertEqual({f["text"]: f["kind"] for f in self.audit()["findings"]}["Save draft"], "removed-label")

    def test_scope_lists_only_the_translations_nothing_marks(self) -> None:
        # A file marked either way, or with a value git reads as neither, is the writer's choice.
        self.commit({".gitattributes": "locale/*.po gage-catalog\ndocs/** gage-label=bold\n"
                                       "a.po gage-echo\nb.po -gage-echo\nc.po gage-echo=yes\n",
                     "a.po": "", "b.po": "", "c.po": "", "d.po": ""}, "marked every way")
        self.assertEqual(labels.echoes(self.root, repo.tracked(self.root)), ["d.po"])

    def test_code_in_a_format_catalogs_share_still_shows_a_label(self) -> None:
        # `_format` reads .ts and .yml as catalogs too, but they are code unless marked.
        self.commit({"web/app.ts": 'const label = "Save draft";\n'}, "ts")
        self.assertNotIn("Save draft", {f["text"] for f in self.audit()["findings"]})

    def test_an_obsolete_entry_keeps_no_label_live(self) -> None:
        # msgmerge keeps a dropped msgid as `#~ msgid`; the interface no longer shows it.
        self.commit({"locale/en.po": 'msgid "Pipelines|Run pipeline"\nmsgstr ""\n\nmsgid "Delete %{name}"\nmsgstr ""\n'
                                     '\n#~ msgid "Save draft"\n#~ msgstr ""\n'}, "obsoletes Save draft")
        self.assertEqual({f["text"]: f["kind"] for f in self.audit()["findings"]}.get("Save draft"), "removed-label")

    def test_gage_echo_leaves_code_names_alone(self) -> None:
        # An echo shows no label; a name it defines is still the code's.
        self.commit({".gitattributes": "locale/*.po gage-catalog\ndocs/** gage-label=bold\nsnap/** gage-echo\n",
                     "snap/helper.py": "def save_all():\n    pass\n",
                     "docs/api.md": "Call `save_all()` before closing.\n"}, "echo defines a name")
        self.assertNotIn("save_all()", {f["text"] for f in self.audit()["findings"]})

    def test_echo_line_lists_five_paths_and_counts_the_rest(self) -> None:
        line = report.echo_line([f"locale/{c}.po" for c in "abcdefg"])
        self.assertIn("locale/a.po, locale/b.po, locale/c.po, locale/d.po, locale/e.po and 2 more.", line)
        self.assertNotIn("locale/f.po", line)

    def test_listed_names_the_first_n_and_counts_the_rest(self) -> None:
        self.assertEqual(report.listed(list("abcd"), 3), "a, b, c and 1 more")
        self.assertEqual(report.listed(list("abc"), 3), "a, b, c")
        self.assertEqual(report.listed(list("abcdef")), "a, b, c, d, e and 1 more")

    def test_every_echo_format_keeps_no_label_live(self) -> None:
        # One file per suffix, an upper-case one and one at the root: a suffix `_ECHO_SPEC`
        # missed would keep "Save draft" live.
        files = {f"x/t{s}": '"Save draft"\n' for s in labels.ECHO_SUFFIXES}
        self.commit({**files, "x/UP.PO": '"Save draft"\n', "root.po": '"Save draft"\n'}, "every format")
        self.assertEqual({f["text"]: f["kind"] for f in self.audit()["findings"]}["Save draft"], "removed-label")
        self.assertEqual(labels.echoes(self.root, repo.tracked(self.root)),
                         sorted([*files, "x/UP.PO", "root.po"]))

    def test_every_echo_format_is_one_format_reads_as_a_catalog(self) -> None:
        # ECHO_SUFFIXES repeats keys of `_format`; a suffix in one list only would drift silently.
        for s in labels.ECHO_SUFFIXES:
            with self.subTest(suffix=s):
                self.assertNotEqual(labels._format("x" + s), "quoted")

    def test_echoes_agrees_with_the_shown_pathspec_per_attribute_state(self) -> None:
        # `echoes` (Python) and `_shown`'s pathspec (git) are two readings of one predicate.
        states = {"set": "gage-echo", "unset": "-gage-echo", "valued": "gage-echo=yes", "unspecified": ""}
        attrs, files, hidden_listed = ["locale/*.po gage-catalog", "docs/** gage-label=bold"], {}, {}
        for name, attr in states.items():
            for cat in (False, True):
                path = f"p/{name}{'_cat' if cat else ''}.po"
                files[path] = f'"lit {name} {cat}"\n'
                marks = " ".join(m for m in (attr, "gage-catalog" if cat else "") if m)
                if marks:
                    attrs.append(f"{path} {marks}")
                # hidden: set, or unspecified (an echo format's default); listed: unspecified, uncatalogued
                hidden_listed[path] = (attr in ("gage-echo", ""), attr == "" and not cat)
        self.commit({".gitattributes": "\n".join(attrs) + "\n", **files}, "every state")
        _, exact = labels.shown(self.root, repo.WORKTREE)
        listed = set(labels.echoes(self.root, repo.tracked(self.root)))
        for path, (hidden, in_list) in hidden_listed.items():
            with self.subTest(path=path):
                self.assertEqual(files[path].strip().strip('"') not in exact, hidden)
                self.assertEqual(path in listed, in_list)

    def test_scope_prints_no_echo_line_without_cause(self) -> None:
        self.commit({"locale/fr/app.po": 'msgid "Save draft"\nmsgstr ""\n'}, "lagging translation")
        for name, attrs in (("no gage-label", "locale/*.po gage-catalog\n"),
                            ("no echoes", "locale/*.po gage-catalog\ndocs/** gage-label=bold\n"
                                          "locale/fr/app.po -gage-echo\n")):
            self.commit({".gitattributes": attrs}, name)
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                cli.main(["scope", "--root", str(self.root)])
            with self.subTest(case=name):
                self.assertNotIn("Read as echoes", out.getvalue())

    def test_a_check_never_lists_untracked_files(self) -> None:
        # `check` reads the index or commits, where an untracked file plays no part.
        with unittest.mock.patch.object(repo, "untracked", side_effect=AssertionError("listed untracked files")):
            labels.check_labels(self.root, repo.tracked(self.root), ["docs/guide.md"],
                                lambda ds: {d: (self.root / d).read_text() for d in ds}, repo.INDEX)

    def test_no_declaration_reads_no_labels(self) -> None:
        self.commit({".gitattributes": None}, "undeclare")
        got = self.audit()
        self.assertEqual(got["findings"], [])
        self.assertEqual(got["labels"]["docs"], 0)

    def test_a_marker_that_is_no_marker_is_named(self) -> None:
        self.commit({".gitattributes": "locale/*.po gage-catalog\ndocs/** gage-label=bolded\n"}, "typo")
        got = self.audit()
        self.assertIn("bolded names no marker", " ".join(got["labels"]["errors"]))


class CodeLiteralTest(TempRepo):
    """Interface text nobody translated is live while the code shows it whole."""
    def setUp(self) -> None:
        super().setUp()
        self.commit({".gitattributes": "en.po gage-catalog\ndocs/** gage-label=bold\n",
                     "en.po": 'msgid "Save"\nmsgstr ""\n',
                     "billing.html": "<label for=x>Payment schedule</label>\n<p>Payment options</p>\n"
                                     "<button>\n    Billing cycle\n</button>\n",
                     # `schedule` stays in code, so only the label exposure reads docs/a.md
                     "app.py": "def invoice_total(payment, schedule, label, x): return payment\n",
                     "docs/a.md": "Pick from **Payment schedule**, then **Save**; see **Invoice total**.\n"
                                  "Choose **Billing cycle**.\n"}, "one")

    def test_a_literal_in_code_is_live_and_an_identifier_is_not(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--root", str(self.root)])
        self.assertEqual([(f["text"], f["kind"]) for f in json.loads(out.getvalue())["findings"]],
                         [("Invoice total", "unknown-label")])

    def test_removing_the_literal_blocks_and_reads_the_doc(self) -> None:
        (self.root / "billing.html").write_text("<p>Payment options</p>\n<button>\n    Billing cycle\n</button>\n",
                                                encoding="utf-8")
        git(self.root, "add", "-A")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["check", "--json", "--root", str(self.root)])
        got = json.loads(out.getvalue())
        self.assertEqual((code, [(f["text"], f["reason"]) for f in got["flags"]]),
                         (1, [("Payment schedule", "label-gone")]))


class CodeMarkerTest(TempRepo):
    """Under `code`, the catalogs decide whether a code span is UI text or code."""
    def setUp(self) -> None:
        super().setUp()
        self.commit({".gitattributes": "en.json gage-catalog\ndocs/** gage-label=code\n",
                     "en.json": '{"save": "Save", "old": "Archive"}\n', "app.py": "def load_config():\n    pass\n"}, "one")
        self.commit({"en.json": '{"save": "Save"}\n'}, "drops Archive")
        self.commit({"docs/a.md": "Click `Save`, then `Archive`. Call `load_config()` or `missing_fn()`.\n"}, "docs")

    def test_catalogs_tell_ui_text_from_code(self) -> None:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            cli.main(["audit", "--all", "--json", "--unknown", "--root", str(self.root)])
        kinds = sorted((f["text"], f["kind"]) for f in json.loads(out.getvalue())["findings"])
        # `Save` is held: no `unknown-name`. `Archive` left the catalog: dated as a label, not a
        # name. `missing_fn()` is in no catalog: a name as always, never a label warning.
        self.assertEqual(kinds, [("Archive", "removed-label"), ("missing_fn()", "unknown-name")])


class LabelCheckTest(TempRepo):
    def run_check(self, *args: str) -> tuple[int, dict]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["check", "--json", *args, "--root", str(self.root)])
        return code, json.loads(out.getvalue())

    def setUp(self) -> None:
        super().setUp()
        self.commit({".gitattributes": "locale/*.po gage-catalog\ndocs/** gage-label=bold\n",
                     "locale/en.po": 'msgid "Settings|General"\nmsgstr ""\n\nmsgid "Save draft"\nmsgstr ""\n\n'
                                     'msgid "Old button"\nmsgstr ""\n',
                     "app.py": "x = 1\n", "docs/a.md": "Select **Settings > General**, then **Save draft**.\n",
                     "docs/b.md": "Nothing marked.\n"}, "one")
        self.commit({"locale/en.po": 'msgid "Settings|General"\nmsgstr ""\n\nmsgid "Save draft"\nmsgstr ""\n'},
                    "drops Old button")

    def stage(self, files: dict[str, str]) -> None:
        for path, text in files.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8")
        git(self.root, "add", "-A")

    def test_a_catalog_change_dropping_a_cited_label_blocks_and_reads_only_that_doc(self) -> None:
        self.stage({"locale/en.po": 'msgid "Settings|General"\nmsgstr ""\n'})
        code, got = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual([(f["doc"], f["text"], f["reason"]) for f in got["flags"]],
                         [("docs/a.md", "Save draft", "label-gone")])
        self.assertEqual(got["docs"], 1)

    def test_an_added_line_citing_a_lost_label_blocks_and_an_unknown_one_warns(self) -> None:
        self.stage({"docs/c.md": "Select **Old button** or **Never there**. **Settings**.\n"})
        code, got = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(sorted((f["text"], f["reason"], f["blocking"]) for f in got["flags"]),
                         [("Never there", "label-unknown", False), ("Old button", "cites-drift", True),
                          ("Settings", "label-unknown", False)])  # a gettext namespace, never a label itself

    def test_a_string_a_hunk_cuts_still_leaves_with_its_catalog_read_whole(self) -> None:
        """A YAML list catalog and an XML element spread over lines: the strings a change
        takes out are read from each file whole, so the narrowed check sees what a full
        read flags."""
        self.commit({".gitattributes": "locale/*.po gage-catalog\nui/* gage-catalog\ndocs/** gage-label=bold\n",
                     "ui/en.yml": "- name: Rename %{thing}\n- name: Keep\n",
                     "ui/res.xml": "<source>\n  Spread over\n  lines\n</source>\n<source>Keep</source>\n",
                     "docs/c.md": "Use **Rename project** and **Spread over lines**.\n",
                     # every word stays in the code, so only the label narrowing can reach docs/c.md
                     "words.py": "Rename = thing = Spread = over = lines = 1\n"}, "adds ui catalogs")
        self.stage({"ui/en.yml": "- name: Keep\n", "ui/res.xml": "<source>\n  Spread more\n  lines\n</source>\n"
                                                                    "<source>Keep</source>\n"})
        _, got = self.run_check()
        flagged = sorted((f["doc"], f["text"], f["reason"]) for f in got["flags"])
        self.assertEqual(flagged, [("docs/c.md", "Rename project", "label-gone"),
                                   ("docs/c.md", "Spread over lines", "label-gone")])
        self.assertTrue(got["narrowed"])
        with unittest.mock.patch.dict(os.environ, {"GAGE_CHECK_READ_ALL": "1"}):
            _, full = self.run_check()
        self.assertEqual(full["flags"], got["flags"])

    def test_a_template_leaving_reads_the_doc_citing_what_it_stood_for(self) -> None:
        self.commit({"locale/en.po": 'msgid "Settings|General"\nmsgstr ""\n\nmsgid "Save draft"\nmsgstr ""\n\n'
                                     'msgid "Delete %{name}"\nmsgstr ""\n',
                     "docs/d.md": "Select **Delete project**.\n",
                     # the words removed stay in code, so only the label narrowing reads docs/d.md
                     "app.py": 'Delete = name = msgid = "Delete"\n'}, "template")
        self.stage({"locale/en.po": 'msgid "Settings|General"\nmsgstr ""\n\nmsgid "Save draft"\nmsgstr ""\n'})
        code, got = self.run_check()
        self.assertEqual([(f["doc"], f["text"], f["reason"]) for f in got["flags"]],
                         [("docs/d.md", "Delete project", "label-gone")])

    def test_a_lagging_translation_keeps_no_label_live_in_a_check(self) -> None:
        # `check` reads the index and commits, never the work tree `audit` reads.
        self.commit({"locale/fr/app.po": 'msgid "Save draft"\nmsgstr "Enregistrer"\n'}, "lagging translation")
        self.stage({"locale/en.po": 'msgid "Settings|General"\nmsgstr ""\n'})
        _, staged = self.run_check()
        git(self.root, "commit", "-q", "-m", "drops Save draft")
        _, committed = self.run_check("HEAD~1..HEAD")
        for name, got in (("index", staged), ("commit", committed)):
            with self.subTest(rev=name):
                self.assertIn(("docs/a.md", "Save draft", "label-gone"),
                              [(f["doc"], f["text"], f["reason"]) for f in got["flags"]])

    def test_a_label_quoted_in_another_case_does_not_block(self) -> None:
        self.commit({"docs/c.md": "Pick **save draft**.\n"}, "lowercase")
        self.stage({"locale/en.po": 'msgid "Settings|General"\nmsgstr ""\n'})
        code, got = self.run_check()
        self.assertEqual(sorted((f["doc"], f["text"], f["reason"]) for f in got["flags"]),
                         [("docs/a.md", "Save draft", "label-gone")])

    def test_a_shortcode_key_must_match_exactly_and_blocks_when_its_key_leaves(self) -> None:
        self.commit({".gitattributes": "locale/*.po gage-catalog\ndocs/** gage-label=bold\n"
                                       "keys/** gage-label=shortcode-label:key\n",
                     "keys/k.md": 'Open {{< label key="Settings|General" >}}, then {{< label key="Save draft" >}}.\n',
                     "words.py": "Save = draft = Settings = General = 1\n"}, "keys")
        self.assertEqual(self.run_check("HEAD~1..HEAD")[1]["flags"], [])   # both keys held, context included
        self.stage({"keys/c.md": 'Pick {{< label key="save draft" >}} or {{< label key="General" >}}.\n'})
        _, got = self.run_check()
        # another case, or a key without its context, is no key the catalog holds
        self.assertEqual(sorted((f["text"], f["reason"]) for f in got["flags"]),
                         [("General", "label-unknown"), ("save draft", "label-unknown")])
        git(self.root, "reset", "-q", "--hard")
        self.stage({"keys/d.md": '{{< label key="Old button" >}}, {{< label key="Save draft..." >}}.\n'})
        _, got = self.run_check()
        # a key the catalog lost earlier is dated drift; punctuation counts in a key
        self.assertEqual(sorted((f["text"], f["reason"]) for f in got["flags"]),
                         [("Old button", "cites-drift"), ("Save draft...", "label-unknown")])
        git(self.root, "reset", "-q", "--hard")
        self.stage({"locale/en.po": 'msgid "Save draft"\nmsgstr ""\n'})
        code, got = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn(("keys/k.md", "Settings|General", "label-gone"),
                      [(f["doc"], f["text"], f["reason"]) for f in got["flags"]])

    def test_a_catalog_addition_reads_no_doc(self) -> None:
        self.stage({"locale/en.po": 'msgid "Settings|General"\nmsgstr ""\n\nmsgid "Save draft"\nmsgstr ""\n\n'
                                    'msgid "New"\nmsgstr ""\n'})
        code, got = self.run_check()
        self.assertEqual((code, got["docs"], got["flags"]), (0, 0, []))


if __name__ == "__main__":
    unittest.main()
