"""What a reStructuredText document says about the code. Pure: text in, mentions out.

Marked, as a backtick span is in Markdown: an autodoc or Python-domain directive's target
(`.. autoclass:: pkg.Name`), a code role's target (:class:`~pkg.Name`), and a ``literal``
that is code-shaped. Single-backtick interpreted text renders as italics unless a project
sets a code `default_role`, so it is judged only under --noisy. A role target carrying an
intersphinx prefix (`python:ssl.SSLContext`) names another project's API and is never read.

Skipped, as a Markdown fence is: code-bearing directive bodies, directive options, the
literal block after a paragraph ending `::`, doctest blocks, comments and link targets.
The body of `.. deprecated::`, `.. versionchanged::` and `.. versionremoved::` is a
removal note, as is a section whose title holds a removal word."""
from __future__ import annotations

import re
from dataclasses import replace

from .mentions import (
    CLAUSE,
    ITEM,
    REMOVAL,
    SUCCESSOR,
    Mention,
    classify,
    defined,
    doc_local,
    issue_numbers,
    span_blank,
)

DIRECTIVE = re.compile(r"^(\s*)\.\.\s+(?:([\w-]+):)?([\w-]+)::(.*)$")
OBJECTS = frozenset(["class", "function", "method", "attribute", "exception", "data", "decorator", "property",
                     "module", "classmethod", "staticmethod", "autoclass", "autofunction", "automethod",
                     "autoattribute", "autoexception", "autodata", "autodecorator", "autoproperty", "automodule"])
CONTEXT = frozenset(["module", "currentmodule"])
CODE_BODIES = frozenset(["code-block", "code", "sourcecode", "literalinclude", "doctest", "testcode", "testoutput",
                         "testsetup", "testcleanup", "ipython", "math", "raw", "graphviz", "highlight",
                         "productionlist", "grammar-snippet", "parsed-literal", "csv-table", "image", "figure", "include"])
NOTE_BODIES = frozenset(["deprecated", "versionremoved"])  # `versionchanged` notes only its removal clauses
CODE_ROLES = frozenset(["class", "meth", "func", "attr", "exc", "data", "obj", "const", "mod", "any", "file",
                        "function", "method", "attribute", "exception", "module"])
ROLE = re.compile(r"(?<![\w`]):(?:([\w-]+):)?([a-z][\w-]*):`([^`]+)`")
# Domains whose objects are Python code; a C, C++ or JavaScript domain names another language's API.
PY_DOMAINS = (None, "py")
LITERAL = re.compile(r"(?<![\w`])``(?!\s)(.+?)(?<!\s)``(?![\w`])")
INTERPRETED = re.compile(r"(?<![\w`:])`([^`<]+)`(?![`_])")
LINKS = re.compile(r"`[^`]*<[^>`]+>`__?|`[^`]+`__?|https?://\S+|\|[\w -]+\|")
OPTION = re.compile(r"^\s+:[\w-]+:")
ADORNMENT = re.compile(r"^([=\-`:'\"~^_*+#<>.])\1{2,}\s*$")
INTERSPHINX = re.compile(r"^[A-Za-z][\w-]*:(?!:)")
COMMENT = re.compile(r"^(\s*)\.\.(?:\s|$)")
PARAM = re.compile(r"^\s*\**([A-Za-z_]\w*)")


def _params(signature: str) -> set[str]:
    """The parameter names a directive's own signature declares (`FileResponse(open_file,
    as_attachment=False)`): the doc names them, so citing one is not a claim about the code."""
    inner = signature[signature.find("(") + 1:signature.rfind(")")] if "(" in signature else ""
    # Sphinx's optional form `foo(a[, b[, c]])`: its brackets group no parameter.
    inner = re.sub(r"\[\s*,", ",", inner)
    parts, depth, quote, start = [], 0, "", 0
    for k, ch in enumerate(inner):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'":
            quote = ch
        elif ch == "[" and not re.search(r"[\w\])]\s*$", inner[:k]):
            continue  # an optional marker (`split([sep])`), not a subscript
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(depth - 1, 0)  # an optional form's closing `]` has no opener left
        elif ch == "," and depth == 0:
            parts.append(inner[start:k])
            start = k + 1
    parts.append(inner[start:])
    return {m.group(1) for part in parts if (m := PARAM.match(part.lstrip(" []")))}


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _blank(m: re.Match[str]) -> str:
    return " " * len(m.group(0))


def _target(raw: str) -> str | None:
    """A role target as code: the part inside a `title <target>` form's last brackets,
    without `!`, `~` or `()`; None for another project's (an intersphinx prefix)."""
    t = raw.strip()
    if t.endswith(">") and "<" in t:
        t = t[t.rindex("<") + 1:-1]
    t = t.lstrip("!~")
    if INTERSPHINX.match(t):
        return None
    return t.removesuffix("()")


def _noted(prose: str) -> list[tuple[int, int]]:
    """Ranges of a blanked line in a removal clause, up to a successor phrase."""
    out = []
    for clause in CLAUSE.finditer(prose):
        removal = REMOVAL.search(prose, clause.start(), clause.end())
        if removal:
            successor = SUCCESSOR.search(prose, removal.start(), clause.end())
            out.append((clause.start(), successor.end() if successor else clause.end()))
    return out


def extract(doc: str, text: str, noisy: bool = False) -> list[Mention]:
    # Only `\n` ends a line, as in the Markdown reader, so line numbers match git's.
    scan = _RstScan(doc, [ln.removesuffix("\r").expandtabs(8) for ln in text.split("\n")], noisy)
    for n, line in enumerate(scan.lines, 1):
        scan.feed(n, line)
    scan.flush()
    return doc_local(scan.out, scan.local)


class _RstScan:
    """The state `extract` carries from line to line of a reStructuredText document. A
    removal note can wrap, so notes are read a paragraph at a time: consecutive prose lines
    joined, with a blank or skipped line, a list item or a directive starting a new one."""

    def __init__(self, doc: str, lines: list[str], noisy: bool) -> None:
        self.doc, self.lines, self.noisy = doc, lines, noisy
        self.out: list[Mention] = []
        self.skip_at: int | None = None       # inside a skipped block indented deeper than this
        self.skip_doctest = False
        self.literal_after: int | None = None  # a paragraph ended `::` at this indent
        self.options = False                   # directly after a directive line
        self.note_at: int | None = None        # inside a deprecation body indented deeper than this
        self.module = ""
        self.levels: list[str] = []            # adornment characters, in order of first use
        self.section: int | None = None        # a removal section's level
        self.local: set[str] = set()           # names the doc's own examples define
        self.para: list[str] = []
        self.raw: list[str] = []               # the same lines unblanked, for the issue numbers they cite
        self.marks: list[tuple[int, int, int]] = []  # (index in `out`, line in `para`, column)
        self.last = 0                          # the line `para` last took

    def flush(self) -> None:
        para, out = self.para, self.out
        if para:
            ranges = _noted("\n".join(para))
            starts = [0]
            for ln in para[:-1]:
                starts.append(starts[-1] + len(ln) + 1)
            cited = issue_numbers("\n".join(self.raw))
            for i, li, at in self.marks:
                if cited:
                    out[i] = replace(out[i], issues=cited)
                if any(a <= starts[li] + at < b for a, b in ranges):
                    out[i] = replace(out[i], noted=True)
        para.clear()
        self.raw.clear()
        self.marks.clear()

    def _skipped(self, line: str, stripped: str, ind: int) -> bool:
        """Whether `line` belongs to a doctest, a skipped block, a directive's options or a
        literal block, ending whichever of them it closes."""
        if self.skip_doctest:
            if stripped:
                self.local |= defined(stripped.removeprefix(">>>").removeprefix("...").strip())
                return True
            self.skip_doctest = False
        if self.skip_at is not None:
            if not stripped or ind > self.skip_at:
                self.local |= defined(line)
                return True
            self.skip_at = None
        if self.options and stripped and OPTION.match(line):
            return True
        self.options = False
        if self.note_at is not None and stripped and ind <= self.note_at:
            self.note_at = None
        if self.literal_after is not None and stripped:
            if ind > self.literal_after:
                self.skip_at = self.literal_after
                self.literal_after = None
                self.local |= defined(line)
                return True
            self.literal_after = None
        return False

    def _adornment(self, n: int, line: str, stripped: str) -> bool:
        """Whether `line` is a section adornment; an underline sets the section level."""
        if not ADORNMENT.match(line):
            return False
        lines = self.lines
        if n > 1 and lines[n - 2].strip() and not ADORNMENT.match(lines[n - 2]):
            ch = stripped[0]
            if ch not in self.levels:
                self.levels.append(ch)
            level = self.levels.index(ch)
            if self.section is not None and level <= self.section:
                self.section = None
            if self.section is None and REMOVAL.search(lines[n - 2]):
                self.section = level
        return True

    def _directive(self, n: int, line: str, ind: int, directive: re.Match[str]) -> str | None:
        """Read a directive line: its object a mention, its body skipped or a note. Returns
        the line with the directive blanked to its argument, or None when nothing is left."""
        domain, name, arg = directive.group(2), directive.group(3), directive.group(4).strip()
        self.options = True
        if name in CODE_BODIES:
            self.skip_at = ind
            return None
        if name in NOTE_BODIES:
            self.note_at = ind
        if domain not in PY_DOMAINS:
            return None  # another language's object, and its signature
        if name in CONTEXT:
            self.module = "" if not arg or arg.split()[0] == "None" else arg.split()[0]
            return None
        if name in OBJECTS and arg:
            self.local |= _params(arg)
            target = re.split(r"[\s(]", arg, maxsplit=1)[0]
            if name.startswith("auto") and self.module and "." not in target and name != "automodule":
                target = f"{self.module}.{target}"
            kind = classify(target)
            if kind:
                self.out.append(Mention(self.doc, n, target, kind,
                                        noted=self.section is not None or self.note_at is not None))
            return None
        return " " * (len(line) - len(directive.group(4))) + directive.group(4)

    def _spans(self, line: str) -> tuple[str, list[tuple[int, str, bool]]]:
        """(the line's prose with every span blanked, [(offset, text, noisy)] for each name)."""
        work = LINKS.sub(_blank, line)
        found: list[tuple[int, str, bool]] = []
        for m in ROLE.finditer(work):
            if m.group(1) in PY_DOMAINS and m.group(2) in CODE_ROLES:
                target = _target(m.group(3))
                # `!` suppresses the link, and a style guide uses it for names that do not
                # resolve (an illustration, another project, a removed API): judged as noisy.
                unlinked = m.group(3).startswith("!")
                if target and classify(target) and (self.noisy or not unlinked):
                    found.append((m.start(), target, unlinked))
        work = ROLE.sub(span_blank, work)
        for m in LITERAL.finditer(work):
            if classify(m.group(1)):
                found.append((m.start(), m.group(1), False))
        work = LITERAL.sub(span_blank, work)
        if self.noisy:
            for m in INTERPRETED.finditer(work):
                if classify(m.group(1)):
                    found.append((m.start(), m.group(1), True))
        return INTERPRETED.sub(_blank, work), found

    def feed(self, n: int, line: str) -> None:
        stripped = line.strip()
        ind = _indent(line)
        if self._skipped(line, stripped, ind) or not stripped or self._adornment(n, line, stripped):
            return
        if stripped.startswith(">>>"):
            self.skip_doctest = True
            self.local |= defined(stripped.removeprefix(">>>").strip())
            return
        directive = DIRECTIVE.match(line)
        if directive:
            rest = self._directive(n, line, ind, directive)
            if rest is None:
                return
            line = rest
        elif COMMENT.match(line):
            if not stripped.startswith((".. _", ".. |")):
                self.skip_at = ind  # a comment and its indented body
            return
        elif stripped.startswith("__ "):
            return
        in_note = self.section is not None or self.note_at is not None
        prose, found = self._spans(line)
        if n != self.last + 1 or directive or ITEM.match(line):
            self.flush()
        self.para.append(prose)
        self.raw.append(line)
        self.last = n
        for at, span, loud in found:
            kind = classify(span)
            if kind:
                self.marks.append((len(self.out), len(self.para) - 1, at))
                self.out.append(Mention(self.doc, n, span, kind, noisy=loud, noted=in_note))
        if not directive and stripped.endswith("::"):
            self.literal_after = ind  # a paragraph ending `::`; a directive line ends so too
