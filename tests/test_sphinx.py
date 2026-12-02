"""Reading a Sphinx conf.py: parsed, never run."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import scope, sphinx  # noqa: E402


class SuffixesTest(unittest.TestCase):
    def test_literal_forms(self) -> None:
        self.assertEqual(sphinx.suffixes('source_suffix = ".txt"\n'), ({".txt": "restructuredtext"}, True))
        self.assertEqual(sphinx.suffixes("source_suffix = ['.rst', '.md']\n")[0],
                         {".rst": "restructuredtext", ".md": "markdown"})
        self.assertEqual(sphinx.suffixes('source_suffix = {".txt": "restructuredtext"}\n'
                                         'source_suffix[".ipynb"] = "jupyter_notebook"\n')[0],
                         {".txt": "restructuredtext", ".ipynb": "jupyter_notebook"})

    def test_absent_is_the_default_and_computed_is_none(self) -> None:
        self.assertEqual(sphinx.suffixes("extensions = []\n"), ({".rst": "restructuredtext"}, True))
        self.assertEqual(sphinx.suffixes("import os\nsource_suffix = os.environ['S']\nextensions = []\n"), (None, True))

    def test_a_settings_module_named_conf_is_not_sphinx(self) -> None:
        self.assertFalse(sphinx.suffixes("DEBUG = True\nINSTALLED_APPS = []\n")[1])
        self.assertFalse(sphinx.suffixes("def broken(:\n")[1])

    def test_rules_scope_each_suffix_to_its_conf_directory(self) -> None:
        r = sphinx.rules({"docs/conf.py": 'source_suffix = {".txt": "restructuredtext", ".ipynb": "nb"}\n',
                          "app/conf.py": "DEBUG = True\n",
                          "Doc/conf.py": "import x\nsource_suffix = x.S\nhtml_theme = 'a'\n"}, scope.DOC_SUFFIXES)
        self.assertEqual((r.rst, r.other, set(r.confs)), ({"docs": (".txt",), "Doc": ()}, {"docs": (".ipynb",), "Doc": ()},
                                                          {"Doc/conf.py", "docs/conf.py"}))
        self.assertEqual(len(r.notes), 1)

    def test_a_change_the_literal_reading_cannot_follow_is_computed(self) -> None:
        for text in ("extensions = []\nsource_suffix = ['.rst']\nsource_suffix += ['.txt']\n",
                     "extensions = []\nsource_suffix = {'.rst': 'restructuredtext'}\nsource_suffix.update(x)\n",
                     "extensions = []\nif x:\n    source_suffix = '.txt'\n"):
            self.assertEqual(sphinx.suffixes(text), (None, True), text)
        self.assertEqual(sphinx.excludes("exclude_patterns = ['_build', 'drafts/*']\n"), ("_build", "drafts/*"))


class ConfigureTest(unittest.TestCase):
    def tearDown(self) -> None:
        scope.configure({})

    def test_extra_suffixes_are_docs_only_under_their_directory(self) -> None:
        scope.configure({"docs": (".txt",)}, {"docs": (".ipynb",)}, ("docs/conf.py",))
        self.assertTrue(scope.is_rst("docs/topics/sql.txt"))
        self.assertFalse(scope.is_doc("requirements.txt"))
        self.assertIn("docs/**/*.txt", scope.DOC_GLOBS)
        self.assertIn("docs/conf.py", scope.NOT_CODE_GLOBS)
        self.assertEqual(scope.unread(["docs/a.ipynb", "nb/b.ipynb"], scope.Scope()), ["docs/a.ipynb"])
        scope.configure({})
        self.assertFalse(scope.is_doc("docs/topics/sql.txt"))
        self.assertNotIn("docs/**/*.txt", scope.DOC_GLOBS)

    def test_the_nearest_conf_governs(self) -> None:
        scope.configure({"docs": (".txt",), "docs/sub": ()})
        self.assertTrue(scope.is_rst("docs/a.txt"))
        self.assertFalse(scope.is_rst("docs/sub/a.txt"))

    def test_a_root_conf_reads_no_project_files_or_excluded_paths(self) -> None:
        scope.configure({"": (".txt",)}, excludes={"": ("drafts", "_templates/*")})
        self.assertTrue(scope.is_rst("guide/intro.txt"))
        for path in ("requirements.txt", "requirements-dev.txt", "LICENSE.txt", "CMakeLists.txt",
                     "_build/html/a.txt", "drafts/b.txt", "_templates/c.txt"):
            self.assertFalse(scope.is_rst(path), path)
        self.assertTrue(scope.is_rst("my_build/p.txt"))

    def test_pattern_classes_translate_as_sphinx_does(self) -> None:
        # Expected values from sphinx.util.matching 9.2.0.
        for pat, path, hit in (("[a-c]/d", "b/d", True), ("[!a-z]*", "x", False), ("[!a-z]*", "-", True),
                               ("[!a-z]*", "/", False), ("[]x]", "x", True), ("[]x]", "]", True),
                               ("foo/", "foo", False), ("a/**/b", "a/x/b", True), ("*.txt", "d/x.txt", False)):
            p = scope.sphinx_pattern(pat)
            self.assertEqual(bool(p and p.match(path)), hit, (pat, path))
        self.assertIsNone(scope.sphinx_pattern("[!][]"))  # Sphinx cannot compile it either

    def test_exclude_patterns_match_as_sphinx_does(self) -> None:
        scope.configure({"docs": (".txt",)}, excludes={"docs": ("**/priv.txt", "*.tmp.txt", "old/**")})
        for path, read in (("docs/priv.txt", True), ("docs/a/priv.txt", False), ("docs/x.tmp.txt", False),
                           ("docs/d/x.tmp.txt", True), ("docs/old/a/b.rst", False), ("docs/new.rst", True)):
            self.assertEqual(scope.is_rst(path), read, path)


if __name__ == "__main__":
    unittest.main()
