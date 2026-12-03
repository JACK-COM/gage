"""Stale parameters: a docstring or doc comment naming a parameter the function beneath it
no longer takes. The doc sits on the code it describes, and both are read from the same
text, so the answer is decided, never guessed: drift a change can block on.

Python is read with the standard library's `ast`; Swift, Kotlin, TypeScript, JavaScript
and Ruby with ast-grep's comment and definition rules, the doc comment being the comment
block that ends on the line above a definition. Go has no parameter convention and is not
read. A function that takes `*args`, `**kwargs`, a rest or vararg-style spread, or a
destructured parameter may accept names its signature never spells, so it is left out, as
is any name defined twice in one file (overloads, property setters): which signature the
doc means is a guess."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from . import resolve, structure
from .mentions import Mention


@dataclass(frozen=True)
class Stale:
    path: str
    line: int       # the doc line naming the parameter
    param: str
    function: str
    defined: int    # the definition's first line

    @property
    def key(self) -> tuple[str, str, str]:
        """What stays the same when lines move: a change compares its two sides by this."""
        return self.path, self.function, self.param


def finding(s: Stale) -> resolve.Finding:
    """`s` as a finding: certain drift at the doc line naming the parameter."""
    return resolve.Finding(Mention(s.path, s.line, s.param, "name"), "stale-param", s.param, function=s.function)


def stale(files: dict[str, str]) -> list[Stale]:
    """Every documented parameter in `files` (path to text) the signature beneath lacks."""
    out: list[Stale] = []
    python = {p: t for p, t in files.items() if structure.language_of(p) == "python"}
    for p, t in python.items():
        out += _python(p, t)
    other = {p: t for p, t in files.items() if structure.language_of(p) in _DOC_PARAM}
    if other:
        out += _structured(other)
    return sorted(out, key=lambda s: (s.path, s.line, s.param))


# --- Python ---------------------------------------------------------------------------

# Sphinx fields: `:param x:`, `:param int x:`, `:arg x:`. `:keyword:` documents what **kwargs takes.
_SPHINX = re.compile(r"^\s*:(?:param|parameter|arg|argument)\s+(?:[^:]*\s)?\**([A-Za-z_]\w*)\s*:")
_GOOGLE_HEAD = re.compile(r"^(\s*)(?:Args|Arguments|Parameters|Params):\s*$")
_GOOGLE_ITEM = re.compile(r"^\**([A-Za-z_]\w*)\s*(?:\([^)]*\))?\s*:(?!//)")
_SECTION = re.compile(r"^[A-Z][A-Za-z ]*:\s*$")  # the next Google section: `Returns:`, `Raises:`
_NUMPY_HEAD = re.compile(r"^(\s*)Parameters\s*$")
_DASHES = re.compile(r"^\s*-{3,}\s*$")
_NUMPY_ITEM = re.compile(r"^\**([A-Za-z_]\w*(?:\s*,\s*\**[A-Za-z_]\w*)*)\s*(?::.*)?$")


def _python(path: str, text: str) -> list[Stale]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out: list[Stale] = []
    for scope_node in ast.walk(tree):
        body = getattr(scope_node, "body", None)
        if not isinstance(body, list):
            continue
        defs = [n for n in body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        twice = {n.name for n in defs if sum(d.name == n.name for d in defs) > 1}
        for node in defs:
            if node.name in twice:
                continue
            target = node if not isinstance(node, ast.ClassDef) else next(
                (n for n in node.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.name == "__init__"), None)
            if target is None or not isinstance(target, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            a = target.args
            if a.vararg or a.kwarg:
                continue
            taken = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs)}
            doc = node.body[0] if node.body else None
            if not (isinstance(doc, ast.Expr) and isinstance(doc.value, ast.Constant)
                    and isinstance(doc.value.value, str)):
                continue
            for offset, name in _python_doc_params(doc.value.value):
                if name not in taken:
                    out.append(Stale(path, doc.value.lineno + offset, name, node.name, node.lineno))
    return out


def _python_doc_params(doc: str) -> list[tuple[int, str]]:
    """(line offset in `doc`, name) for each parameter it documents: Sphinx fields, a
    Google `Args:` section, or a NumPy `Parameters` section."""
    lines = doc.expandtabs().split("\n")
    # Dedented as `inspect.cleandoc` does, but keeping every line, so offsets stay true:
    # the first line carries no indentation of its own.
    margin = min((len(x) - len(x.lstrip()) for x in lines[1:] if x.strip()), default=0)
    lines = [lines[0].strip(), *(x[margin:] for x in lines[1:])]
    # A literal block (a line ending `::`, then deeper lines) is an example: blank it,
    # keeping its lines so offsets stay true.
    block: int | None = None
    for k, x in enumerate(lines):
        indent = len(x) - len(x.lstrip())
        if block is not None and x.strip() and indent <= block:
            block = None
        if block is not None:
            lines[k] = ""
        elif x.rstrip().endswith("::"):
            block = indent
    out: list[tuple[int, str]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if m := _SPHINX.match(line):
            out.append((i, m.group(1)))
        elif g := _GOOGLE_HEAD.match(line):
            # A header on the docstring's first line has no indent of its own to end at.
            head = len(g.group(1)) if i else -1
            item_indent: int | None = None
            i += 1
            while i < len(lines):
                cur = lines[i]
                if cur.strip():
                    indent = len(cur) - len(cur.lstrip())
                    if indent <= head or (item_indent is not None and indent <= item_indent
                                          and _SECTION.match(cur.strip())):
                        break
                    if item_indent is None:
                        item_indent = indent
                    if indent == item_indent and (it := _GOOGLE_ITEM.match(cur.strip())):
                        out.append((i, it.group(1)))
                i += 1
            continue
        elif (n := _NUMPY_HEAD.match(line)) and i + 1 < len(lines) and _DASHES.match(lines[i + 1]):
            head = len(n.group(1))
            i += 2
            while i < len(lines):
                cur = lines[i]
                if cur.strip():
                    indent = len(cur) - len(cur.lstrip())
                    if indent < head or (i + 1 < len(lines) and _DASHES.match(lines[i + 1])):
                        break
                    if indent == head and (it := _NUMPY_ITEM.match(cur.strip())):
                        out += [(i, x.strip().lstrip("*")) for x in it.group(1).split(",")]
                i += 1
            continue
        i += 1
    return out


# --- Swift, Kotlin, TypeScript, JavaScript, Ruby -----------------------------------------

_IDENT = r"[A-Za-z_$][\w$]*"
# How each language's doc comment names a parameter. JSDoc: `@param {T} [name=1]`, with a
# dotted `opts.key` read as `opts`; KDoc: `@param name` or `@param[name]`; YARD: `@param
# name [T]` or `@param [T] name`; Swift: `- Parameter name:`, or an item under `- Parameters:`.
_JSDOC = re.compile(r"@(?:param|arg|argument)\s+(?:\{(?:[^{}]|\{[^{}]*\})*\}\s*)?\[?\s*(" + _IDENT + ")")
_DOC_PARAM = {
    "javascript": _JSDOC, "typescript": _JSDOC, "tsx": _JSDOC,
    "kotlin": re.compile(r"@param\s*\[?\s*(" + _IDENT + ")"),
    "ruby": re.compile(r"@param\s+(?:\[[^\]]*\]\s+)?(" + _IDENT + ")"),
    "swift": re.compile(r"^\s*[-*+]\s+Parameter\s+(" + _IDENT + r")\s*:", re.IGNORECASE),
}
_SWIFT_PARAMS = re.compile(r"^(\s*)[-*+]\s+Parameters\s*:", re.IGNORECASE)
_SWIFT_ITEM = re.compile(r"^\s*[-*+]\s+(" + _IDENT + r")\s*:")
_MARKER = re.compile(r"^\s*(?:/\*\*?|\*/|\*(?!/)|///?|#+|=begin|=end)?")
_MODIFIERS = re.compile(r"^(?:(?:public|private|protected|internal|readonly|override|open|final|val|var|vararg"
                        r"|crossinline|noinline|let)\s+)+")
_ANNOTATION = re.compile(r"@[\w.]+(?:\([^)]*\))?\s*")
# What may stand between a name and its parameter list: nothing, or in JavaScript an
# assignment or property of a function (`= async (`, `: function (`). Anything else, a
# class's body or an arrow's bare parameter, holds a parenthesis that is not the list.
_NO_LEAD = re.compile(r"^\s*$")
_JS_LEAD = re.compile(r"^\s*(?:=\s*(?:async\s+)?(?:function\b\s*\*?\s*)?|:\s*(?:async\s+)?function\b\s*\*?\s*)?$")


def _structured(files: dict[str, str]) -> list[Stale]:
    defined, _ = structure.definitions(files)
    blocks: dict[str, list[tuple[int, int, str]]] = {}
    for path, first, last, text in structure.comment_blocks(files):
        blocks.setdefault(path, []).append((first, last, text))
    out: list[Stale] = []
    counts: dict[tuple[str, str], int] = {}
    for d in defined:
        counts[(d.path, d.name)] = counts.get((d.path, d.name), 0) + 1
    for d in defined:
        lang = structure.language_of(d.path)
        # A name defined twice may carry one doc for both (a TypeScript overload list, a
        # Python property's setter). A Swift overload always has its own body and its own doc.
        if lang not in _DOC_PARAM or (counts[(d.path, d.name)] > 1 and lang != "swift"):
            continue
        doc = _doc_above(lang, blocks.get(d.path, []), d.start)
        if doc is None:
            continue
        lines = files[d.path].split("\n")
        taken = _taken(lang, "\n".join(lines[d.start - 1:min(d.last, d.start + 40)]), d.name)
        if taken is None:
            continue
        if lang in ("javascript", "typescript", "tsx") and re.search(
                r"\barguments\b", "\n".join(lines[d.start - 1:d.last])):
            continue  # reads its arguments by position, past any name it spells
        first, text = doc
        for offset, name in _doc_params(lang, text):
            if name not in taken:
                out.append(Stale(d.path, first + offset, name, d.name, d.start))
    return out


# Each language's doc comment, and whether it runs as one comment per line (`///`, `#`),
# so the lines above join it. A plain `//` or `/* */` comment is no doc.
_DOC_FORM = {"javascript": ("/**", False), "typescript": ("/**", False), "tsx": ("/**", False),
             "kotlin": ("/**", False), "swift": ("///", True), "ruby": ("#", True)}
# A JSDoc block that documents something other than the function beneath it.
_ELSEWHERE = re.compile(r"@(?:overload|callback|typedef|function|func|method|name|type)\b")


def _doc_above(lang: str, blocks: list[tuple[int, int, str]], start: int) -> tuple[int, str] | None:
    """The doc comment ending on the line above `start`, in the language's doc form;
    line-per-comment forms join the doc lines directly above."""
    form, joined = _DOC_FORM[lang]
    by_last = {last: (first, text) for first, last, text in blocks
               if text.lstrip().startswith(form) or (lang == "swift" and text.lstrip().startswith("/**"))}
    if start - 1 not in by_last:
        return None
    first, text = by_last[start - 1]
    while joined and first - 1 in by_last:
        above_first, above = by_last[first - 1]
        first, text = above_first, above + "\n" + text
    if _ELSEWHERE.search(text) and lang in ("javascript", "typescript", "tsx"):
        return None
    return first, text


def _doc_params(lang: str, text: str) -> list[tuple[int, str]]:
    lines = [_MARKER.sub("", line, count=1) for line in text.split("\n")]
    out: list[tuple[int, str]] = []
    pattern = _DOC_PARAM[lang]
    params_indent: int | None = None
    for i, line in enumerate(lines):
        if lang == "swift":
            if (h := _SWIFT_PARAMS.match(line)):
                params_indent = len(h.group(1))
                continue
            if params_indent is not None and line.strip():
                indent = len(line) - len(line.lstrip())
                if indent > params_indent and (it := _SWIFT_ITEM.match(line)):
                    out.append((i, it.group(1)))
                    continue
                if indent <= params_indent:
                    params_indent = None
        for m in pattern.finditer(line):
            out.append((i, m.group(1)))
    return out


def _taken(lang: str, sig: str, name: str) -> set[str] | None:
    """The names the signature in `sig` (starting at a definition of `name`) takes, its
    generic parameters among them; None when it has no parameter list Gage can read, or
    one that may take names it never spells."""
    sig = _mask(sig, lang)
    at = re.search(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])", sig)
    if not at:
        return None
    i = at.end()
    # Generic parameters: after the name, or before it in Kotlin (`fun <T> f`).
    taken = {g for part in re.findall(r"<([^<>]*)>", sig[:at.start()]) for g in re.findall(_IDENT, part)}
    rest = sig[i:].lstrip()
    if rest.startswith("<"):
        generic, length = _balanced(rest, "<", ">")
        if generic is None:
            return None
        taken |= {m.group(0) for m in re.finditer(_IDENT, generic) if m.group(0)[:1].isupper()}
        rest = rest[length:].lstrip()
    paren = rest.find("(")
    lead = rest[:paren] if paren >= 0 else ""
    if lang == "ruby" and (paren < 0 or lead.strip()):
        body = rest.split("\n", 1)[0]  # `def name a, b`
    elif paren < 0 or not (_JS_LEAD if lang in ("javascript", "typescript", "tsx") else _NO_LEAD).match(lead):
        return None
    else:
        inside, _ = _balanced(rest[paren:], "(", ")")
        if inside is None:
            return None
        body = inside
    for piece in _split(body):
        piece = _MODIFIERS.sub("", _ANNOTATION.sub("", piece).strip())
        if not piece:
            continue
        if lang == "ruby":
            if piece.startswith(("*", "...")):
                return None  # *rest, **options or forwarding
            piece = piece.lstrip("&")
        elif piece[0] in "{[" or piece.startswith(("...", "*", "&")):
            return None
        if lang == "swift":
            head = piece.split(":", 1)[0].split()
            taken |= {w for w in head if w != "_"}
            continue
        m = re.match(_IDENT, piece)
        if m:
            taken.add(m.group(0))
    return taken


def _mask(text: str, lang: str) -> str:
    """`text` with the inside of every string and comment blanked, newlines kept, so a
    bracket, comma or `#` in a default value (`a = ')'`) or a comment shapes nothing."""
    out = list(text)
    line_comment = "#" if lang == "ruby" else "//"
    i, n = 0, len(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "
    while i < n:
        ch = text[i]
        if lang != "ruby" and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            blank(i, end)
            i = end
        elif text.startswith(line_comment, i):
            end = text.find("\n", i)
            end = n if end < 0 else end
            blank(i, end)
            i = end
        elif ch in "'\"`":
            j = i + 1
            while j < n and text[j] != ch and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            blank(i + 1, min(j, n))
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _balanced(text: str, open_: str, close: str) -> tuple[str | None, int]:
    """The text inside the bracket `text` opens with, and the length through its closer;
    (None, 0) when it never closes. `=>` and `->` are arrows, never closers."""
    depth = 0
    for i, ch in enumerate(text):
        if ch == open_:
            depth += 1
        elif ch == close and not (close == ">" and i and text[i - 1] in "=-"):
            depth -= 1
            if depth == 0:
                return text[1:i], i + 1
    return None, 0


def _split(body: str) -> list[str]:
    """`body` split at its top-level commas. A `<` opens a generic only straight after a
    name (`Map<K, V>`); with a space before it (`a = x < y`) it compares."""
    out, depth, angle, start = [], 0, 0, 0
    for i, ch in enumerate(body):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "<" and i and (body[i - 1].isalnum() or body[i - 1] in "_$"):
            angle += 1
        elif ch == ">" and angle and not body[i - 1] in "=-":
            angle -= 1
        elif ch == "," and depth == 0 and angle == 0:
            out.append(body[start:i])
            start = i + 1
    out.append(body[start:])
    return out
