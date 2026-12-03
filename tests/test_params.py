"""Stale docstring parameters: which documented names the signature beneath lacks."""
from __future__ import annotations

import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "gage"))

from gagelib import params  # noqa: E402

HAS_AST_GREP = shutil.which("ast-grep") is not None


def stale(files: dict[str, str]) -> set[tuple[str, str]]:
    return {(s.function, s.param) for s in params.stale(files)}


class PythonTest(unittest.TestCase):
    def test_each_docstring_style_names_its_parameters(self) -> None:
        text = '''def sphinx(a):
    """:param a: kept
    :param int gone_s: typed
    :keyword extra: what **kwargs would take, never a parameter
    """

def google(a):
    """Args:
        a (int): kept
        gone_g: old
            gone_wrap: a wrapped description line, not an item
    Returns:
        gone_r: a return value
    """

def numpy(a):
    """
    Parameters
    ----------
    a : int
    gone_n, b : str
        described

    Returns
    -------
    gone_ret : int
    """
'''
        self.assertEqual(stale({"m.py": text}),
                         {("sphinx", "gone_s"), ("google", "gone_g"), ("numpy", "gone_n"), ("numpy", "b")})

    def test_the_line_is_the_doc_line_naming_the_parameter(self) -> None:
        got = params.stale({"m.py": 'x = 1\n\ndef f(a):\n    """Do.\n\n    :param b: old\n    """\n'})
        self.assertEqual([(s.line, s.defined) for s in got], [(6, 3)])

    def test_open_signatures_and_doubles_are_left_out(self) -> None:
        text = '''def kw(a, **kwargs):
    """:param b: through kwargs"""

def star(*args):
    """:param b: through args"""

class P:
    @property
    def v(self):
        """:param gone: getter"""
    @v.setter
    def v(self, value):
        pass
'''
        self.assertEqual(stale({"m.py": text}), set())

    def test_a_class_docstring_is_read_against_its_init(self) -> None:
        text = '''class A:
    """Args:
        a: kept
        gone_a: old
    """
    def __init__(self, a):
        pass

class Fields:
    """Args:
        x: a dataclass field, with no __init__ to read
    """
    x: int
'''
        self.assertEqual(stale({"m.py": text}), {("A", "gone_a")})

    def test_a_section_opening_the_docstring_ends_at_the_next(self) -> None:
        text = 'def f(a):\n    """Args:\n        a: kept\n    Returns:\n        r: a value\n    """\n'
        self.assertEqual(stale({"m.py": text}), set())

    def test_examples_and_wrapped_lines_name_no_parameter(self) -> None:
        text = ('def f(a):\n    """Use it so::\n\n        :param zzz: inside a literal block\n\n'
                '    Args:\n        a: see https://example.com/a\n        https://example.com/b: a wrapped URL\n    """\n')
        self.assertEqual(stale({"m.py": text}), set())

    def test_unparseable_python_is_skipped(self) -> None:
        self.assertEqual(stale({"m.py": "def f(:\n"}), set())


@unittest.skipUnless(HAS_AST_GREP, "reads doc comments through ast-grep")
class StructuredTest(unittest.TestCase):
    def test_jsdoc(self) -> None:
        text = '''/**
 * @param {string} a kept
 * @param [opts.x] a dotted key reads as its root
 * @param gone_t old
 */
export function f<T>(a: string, opts?: Opts): T {}

/** @param gone_r a rest parameter may take it */
function r(...xs) {}

/** @param gone_d a destructured parameter may take it */
function d({ a }) {}

/** @param gone_args read through `arguments` */
function v() { return arguments[0] }

/**
 * @param a kept
 * @param gone_arrow old
 */
const h = async (a) => a;

/** @param staticImportedUrls kept past an inline comment */
function m(a, /** @internal */ staticImportedUrls) {}
'''
        self.assertEqual(stale({"b.ts": text}), {("f", "gone_t"), ("h", "gone_arrow")})

    def test_brackets_in_defaults_and_comparisons_split_nothing(self) -> None:
        cases = {
            "q.ts": "/** @param b kept */\nfunction f(a = ')', b = 1) {}\n",
            "t.ts": "/** @param b kept */\nfunction f(a = `)`, b = 1) {}\n",
            "lt.ts": "/** @param b kept */\nfunction f(a = '<', b = 1) {}\n",
            "br.ts": "/** @param b kept */\nfunction f(a = '{', b = 1) {}\n",
            "cmp.ts": "/** @param b kept */\nfunction f(a = x < y, b = 1) {}\n",
            "cb.ts": "/** @param b kept */\nfunction f(cb: (x: number) => void, b = 1) {}\n",
            "k.kt": '/** @param b kept */\nfun f(a: String = ")", b: Int = 1) = a\n',
            "ann.kt": '/** @param b kept */\nfun f(@Named("x,y") a: Int, b: Int) = a\n',
            "s.swift": '/// - Parameter b: kept\nfunc f(a: String = ")", b: Bool = 1 < 2) {}\n',
            "r.rb": "# @param b kept\ndef f(a = ')', b = 1)\nend\n",
            "h.rb": "# @param b kept\ndef f(a = '#', b = 1)\nend\n",
        }
        for path, text in cases.items():
            with self.subTest(path=path):
                self.assertEqual(stale({path: text}), set())

    def test_forwarding_and_structural_jsdoc_are_left_out(self) -> None:
        self.assertEqual(stale({"f.rb": "# @param b through ...\ndef f(...)\n  g(...)\nend\n"}), set())
        text = ("/**\n * @overload\n * @param z another overload\n */\n/** @param y the other */\nfunction f(a, y) {}\n\n"
                "/**\n * @callback Cb\n * @param zzz the callback's\n */\nfunction g(a) {}\n\n"
                "// @param line_comment a line comment is no JSDoc\nfunction h(a) {}\n\n"
                "/** @param b read from the type, not the list */\nconst k: (a: number) => void = (a, b) => {}\n")
        self.assertEqual(stale({"o.js": text}), set())

    def test_ruby_without_parentheses(self) -> None:
        self.assertEqual(stale({"n.rb": "# @param a kept\n# @param gone old\ndef f a, &blk\nend\n"}), {("f", "gone")})

    def test_overloads_are_left_out(self) -> None:
        text = '''/** @param b only in the second */
function o(a: string): void;
function o(a: number, b: number): void;
function o(a: any, b?: any) {}
'''
        self.assertEqual(stale({"o.ts": text}), set())

    def test_kdoc_reads_generics_receivers_and_constructors(self) -> None:
        text = '''/**
 * @param T the type
 * @param a kept
 * @param gone_k old
 */
fun <T> f(a: T): T = a

/** @param gone_ext old */
fun String.ext(x: Int) = x

/**
 * @param a kept
 * @param gone_ctor old
 */
class Box(val a: Int)
'''
        self.assertEqual(stale({"c.kt": text}), {("f", "gone_k"), ("ext", "gone_ext"), ("Box", "gone_ctor")})

    def test_swift_reads_labels_and_names(self) -> None:
        text = '''/// Does it.
/// - Parameters:
///   - x: kept
///   - gone_sw: old
/// - Parameter with: an argument label counts
/// - Returns: z
func f(_ x: Int, with y: Int) -> Int { x }
'''
        self.assertEqual(stale({"d.swift": text}), {("f", "gone_sw")})

    def test_swift_initializers_are_read(self) -> None:
        text = '''struct S {
    /// - Parameters:
    ///   - a: kept
    ///   - gone_init: old
    init(a: Int, label b: String) {}

    /// - Parameter x: kept
    init?(x: Int) {}
}
'''
        self.assertEqual(stale({"i.swift": text}), {("init", "gone_init")})

    def test_yard_takes_a_type_on_either_side(self) -> None:
        text = '''# @param a [String] kept
# @param [Integer] gone_rb old
def f(a, b = 1, &blk)
end

# @param gone_splat options may take it
def g(**opts)
end
'''
        self.assertEqual(stale({"e.rb": text}), {("f", "gone_rb")})


if __name__ == "__main__":
    unittest.main()
