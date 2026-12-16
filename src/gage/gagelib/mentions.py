"""What a document says about the code: the code names and file paths it mentions, with
where it mentions them. Pure: text in, mentions out.

Only code-shaped text is judged. A plain lowercase word in backticks (`true`, `main`), a
bare capital word (`HOME`) or a domain (`example.com`) could be a value, a command, an
environment variable or a host, so it is never reported; precision on the first run is
what makes a team keep the tool.

Names match by segment, not by qualified path: `RetryPolicy.max_retries` is live when
both segments occur somewhere in the code, together or not. That trades recall for a
check that needs no parser and works in any language.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

# Extensions that make a span a file path rather than a dotted name (`os.path` is a name,
# `config.yml` a path). A closed list on purpose: an open `\.\w+$` reads `os.path` as a file.
FILE_EXTS = frozenset(["py", "pyi", "js", "mjs", "cjs", "mts", "cts", "jsx", "ts", "tsx", "vue", "rb", "rake", "go", "java", "kt", "kts", "swift", "c", "h", "cc", "cpp", "hpp", "rs", "php", "cs", "css", "scss", "sass", "less", "html", "htm", "md", "mdx", "markdown", "rst", "txt", "json", "yml", "yaml", "toml", "ini", "cfg", "conf", "env", "sh", "bash", "zsh", "fish", "sql", "xml", "lock", "gradle", "plist", "csv", "tsv", "svg", "png", "jpg", "jpeg", "gif", "webp", "ico", "erb", "haml",
                       # certificates and archives, never code (`key`, `log` and `pub` stay names: `settings.key`)
                       "pem", "crt", "cer", "csr", "p12", "pfx", "der", "jks", "pdf", "zip", "gz", "tgz",
                       # data, media, fonts and office files a doc names as files (`volcano.tif`, `tnsnames.ora`)
                       "tif", "tiff", "bmp", "avif", "heic", "ora", "tar", "bz2", "xz", "7z", "db", "sqlite", "sqlite3",
                       "mo", "po", "pot", "xls", "xlsx", "docx", "pptx", "mp3", "mp4", "wav", "webm", "woff", "woff2",
                       "ttf", "otf", "eot", "wasm", "patch", "diff"])
# An autodoc directive (mkdocstrings `::: pkg.Name`) names the API it renders, and the docs
# build fails without it, so it reads as a marked mention.
AUTODOC = re.compile(r"^\s*:::\s+([A-Za-z_][\w.]*)\s*$")
BARE_FILES = frozenset(["Makefile", "Dockerfile", "Gemfile", "Rakefile", "Procfile", "Brewfile", "Vagrantfile"])
# Last segments that make a dotted span a host name, never code.
# Country codes only where no common attribute shares them: `ca` (a certificate), `ch` (a
# channel), `es`, `fi`, `pl` and `se` are code names as often as hosts.
TLDS = frozenset(["com", "org", "net", "io", "dev", "ai", "app", "co", "uk", "us", "edu", "gov", "info", "biz", "me",
                  "eu", "de", "fr", "jp", "cn", "ru", "nl", "au", "br", "cz", "kr", "tw", "nz"])

# A version, never a name: `v1_2`, `py3_11`, `v8.x`, `v3.beta`. A real name may hold digits
# (`api_v1`, `release_2_0`, `v2_x`), so only a version head followed by version parts
# qualifies, and an `x` wildcard only after a dot.
VERSION = re.compile(r"(?:v|py|python)\d+(?:[._]\d+|\.x|[._](?:alpha|beta|rc|dev)\d*)*", re.IGNORECASE)
# A product name in prose (`iPhone`, `gRPC`, `macOS`): a lowercase head of one or two letters
# before a capital, or a word ending in OS. Prose under --noisy only: in backticks `xPos` is
# as likely code, and a removed one is real drift.
PRODUCT_WORD = re.compile(r"[a-z]{1,2}[A-Z]\w*|[a-z]+OS")
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
NAME = re.compile(rf"^{IDENT}(?:(?:\.|::|#){IDENT})*(?:\(\))?$")
SEGMENT_SPLIT = re.compile(r"\.|::|#")
SPAN = re.compile(r"(`+)(.+?)(?<!`)\1(?!`)")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
LINE_SUFFIX = re.compile(r":\d+(?::\d+)?$")
# A product name spelled as a file (`Node.js`, `Vue.js`): a capitalised stem before a
# script extension, which a repository path almost never has.
PRODUCT = re.compile(r"^[A-Z][A-Za-z0-9]*\.(?:js|ts)$")
# A removal note cites the removed name on purpose ("`X` is removed", "Renames `X`"). Names
# in a clause holding a removal word, up to a phrase naming the successor ("in favor of
# `Y`", "use `Y`"), are marked `noted`. A mark only demotes drift to a finding a person
# checks; it never hides one, and a live name yields no finding either way, so a loose
# match costs a warning where a block was due, never silence. "Deprecated" is not a removal
# word: a deprecated name still exists, so a doc calling a removed one deprecated drifted.
# "Remove" is one, though instructions use it too ("Remove `x.yml` before running"): such a
# line's drift is shown for a person to check rather than blocking, the cost the rule accepts.
SPAN_MARK = "\x01"  # where a blanked code span began; no reader treats it as markup
# A present-tense form is also a plural noun ("selective renames" in a plan), so it is a
# cue only with an object after it: "Renames `X`", "removes unused `x`", "drops these".
REMOVAL = re.compile(r"\b(?:remove|removed|removing|removal|deleted|dropped|retired|renamed|replaced"
                     r"|superseded|no longer (?:exists?|supported|available))\b"
                     r"|\b(?:removes|deletes|drops|renames|replaces)\b"
                     # an object: a code span within three words ("removes unused `x`"), or a determiner
                     r"(?=\s+(?:[\w-]+:?\s+){0,3}[`\x01]|\s+(?:the|its|a|an|all|support|this|these|those|that)\b)",
                     re.IGNORECASE)
SUCCESSOR = re.compile(r"\bin favou?r of\b|\breplaced (?:by|with)\b|\bto\b|\buse\b|->|\u2192", re.IGNORECASE)
# A heading holding a removal word ("## Removed deprecated features") makes its whole
# section a removal note, down to the next heading at its level or above. ATX headings
# only; front matter is not skipped, so a `# removed` comment there opens a section.
HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]")
# Clauses end at ; ! ? | and at a full stop that is not inside a version number (2.0).
CLAUSE = re.compile(r"(?:[^;.!?|]|(?<=\d)\.(?=\d))+")
# An issue or pull request number: `#1234`, `GH-1234`, `bpo-1234`, `issue 1234`, `.../pull/1234`,
# Sphinx's :ticket:`1234`. A doc citing the number its removal commit names cites the removal on purpose.
ISSUE = re.compile(r"(?:(?<![\w&/])#|\b(?:gh|bpo|issues?|pr|pulls?|ticket)[-\s/]?#?|:ticket:`)([1-9]\d{1,6})\b",
                   re.IGNORECASE)


def issue_numbers(text: str) -> frozenset[str]:
    return frozenset(m.group(1) for m in ISSUE.finditer(text))


# A list item starts a new paragraph for removal notes: "- Removed `a`" never notes the next
# item. `#.` is reStructuredText's auto-numbered item.
ITEM = re.compile(r"^\s*(?:[-*+]|#\.|\d+[.)])\s")
LINKS = re.compile(r"\]\([^()]*\)|https?://\S+")  # `[^()]` keeps a run of unclosed `](` linear
# Prose tokens worth judging under --noisy: dotted, snake_case or camelCase only.
# A definition in a doc's own example (`def dictfetchall(cursor):`, `class MultiEmailField`,
# `const fetcher = ...`): the doc made the name, so citing it is not a claim about the code.
# Keywords only: a bare `name = value` line is as often a config example (`max_retries = 3`)
# or a keyword argument, which is the doc's claim about the code, not its own name.
DEFINES = re.compile(r"^\s*(?:(?:async\s+)?def|class|function|func|fn|const|let|var|type|interface|struct|enum)"
                     r"\s+([A-Za-z_]\w*)")
NOISY = re.compile(rf"(?<![\w`/.-])({IDENT}(?:(?:\.|::){IDENT})+|[a-z0-9]+_[a-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*)(?:\(\))?(?![\w`/-])")


@dataclass(frozen=True)
class Mention:
    doc: str          # repository-relative path of the document
    line: int         # 1-based
    text: str         # the span as written, without backticks or a :line suffix
    kind: str         # "name" or "path"
    noisy: bool = False
    noted: bool = False  # in a removal note: drift here is cited on purpose, so a person checks it
    issues: frozenset[str] = frozenset()  # issue numbers its paragraph cites (`#1234`, `gh-1234`)
    local: bool = False  # its head names something the doc's own example defines

    @property
    def constant(self) -> bool:
        return self.kind == "name" and is_constant(self.text)

    @property
    def segments(self) -> tuple[str, ...]:
        """A name's parts (`RetryPolicy.max_retries` has two); a path has none."""
        if self.kind != "name":
            return ()
        return tuple(SEGMENT_SPLIT.split(self.text.removesuffix("()")))


def is_constant(name: str) -> bool:
    """An all-capitals name of two or more words (`MAX_RETRIES`, `GITHUB_TOKEN`): a constant,
    or an environment variable another system reads. The code lacking one proves nothing, so
    an audit never judges it; a change that takes it out of the code does, so `check` can. A
    call (`ASSERT_EQ()`) or a qualified name is code and is judged as any other."""
    return bool(re.fullmatch(IDENT, name)) and "_" in name.strip("_") and name.replace("_", "").isupper() \
        and not VERSION.fullmatch(name)


def code_shaped(name: str) -> bool:
    """A name worth judging: qualified, snake_case, camelCase, PascalCase, or a call."""
    core = name.removesuffix("()")
    parts = SEGMENT_SPLIT.split(core)
    if VERSION.fullmatch(core) or all(len(p) == 1 for p in parts):
        return False  # a version (`v1_2`), or an abbreviation or placeholder (`e.g`, `x.y`)
    if len(parts) > 1:
        return parts[-1].lower() not in TLDS
    if name.endswith("()"):
        return True
    if core.replace("_", "").isupper():
        return False  # an acronym, or a constant: see `is_constant`
    return "_" in core.strip("_") or any(c.isupper() for c in core)


def classify(span: str) -> str | None:
    """"path", "name" or None for a span that is neither (a command, a value, a URL)."""
    s = LINE_SUFFIX.sub("", span.strip())
    if not s or any(c in s for c in " \t*?[]{}<>$=~\"'") or "://" in s or s.startswith(("-", "/")):
        return None
    tail = s.rstrip("/").rsplit("/", 1)[-1]
    ext = tail.rsplit(".", 1)[-1].lower() if "." in tail else ""
    if PRODUCT.match(s):
        return None
    if ext in FILE_EXTS or tail in BARE_FILES or ("/" in s and s.endswith("/") and s.strip("./")):
        return "path"
    if "/" in s:
        return None  # `and/or`, `docs/guide`: a slash alone does not make a path
    if NAME.match(s) and (code_shaped(s) or is_constant(s)):
        return "name"
    return None


def defined(line: str) -> set[str]:
    """The name a line of example code defines, if any."""
    m = DEFINES.match(line)
    return {m.group(1)} if m else set()


def doc_local(found: list[Mention], local: set[str]) -> list[Mention]:
    """`found`, marking names whose head the doc's own examples define (`dictfetchall()`,
    `MultiEmailField.clean()` after `class MultiEmailField`). `resolve` skips one only when
    the code lacks that head too: a doc that sketches `class Settings` and cites
    `Settings.timeout` still makes a claim about the repository's own Settings."""
    return [replace(m, local=True) if m.kind == "name" and m.segments[0] in local else m for m in found]


def _prose(line: str) -> str:
    """`line` with code spans and link targets blanked, so `remove_user` or a URL never
    reads as a removal word; blanking keeps every offset. A span leaves a marker, SPAN_MARK,
    which tells REMOVAL an object follows ("Removes `x`")."""
    return LINKS.sub(lambda m: " " * len(m.group(0)), SPAN.sub(span_blank, line))


def span_blank(m: re.Match[str]) -> str:
    """A code span blanked to SPAN_MARK and spaces, at the same length."""
    return SPAN_MARK + " " * (len(m.group(0)) - 1)


def _noted(line: str, in_note: bool = False) -> list[tuple[int, int]]:
    """Character ranges of `line` whose names sit in a removal note; see REMOVAL. Inside a
    removal section (`in_note`) every clause is one, still up to its successor phrase."""
    prose = _prose(line)
    out = []
    for clause in CLAUSE.finditer(prose):
        removal = REMOVAL.search(prose, clause.start(), clause.end())
        if removal or in_note:
            successor = SUCCESSOR.search(prose, removal.start() if removal else clause.start(), clause.end())
            out.append((clause.start(), successor.end() if successor else clause.end()))
    return out


def extract(doc: str, text: str, noisy: bool = False) -> list[Mention]:
    """Mentions in a markdown document, skipping fenced code blocks: a fence holds
    examples, and an example may name a thing that only exists in the example. Fences
    follow CommonMark: the closer uses the opener's character, is at least as long, and
    carries no info string; a backtick opener whose info string holds a backtick is not
    a fence."""
    from . import scope
    if scope.is_rst(doc):
        from . import rst  # rst builds on this module's classify, so it imports here
        return rst.extract(doc, text, noisy)
    scan = _MarkdownScan(doc, noisy)
    for n, line in enumerate(text.split("\n"), 1):
        scan.feed(n, line)
    scan.flush()
    scan.end_block()
    return doc_local(scan.out, scan.local)


class _MarkdownScan:
    """The state `extract` carries from line to line of a markdown document.

    A removal note can wrap ("removes the\n`foo` option"), so notes are read a paragraph at
    a time: its lines joined, with a list item or heading starting a new one. A name noted in
    the first paragraph under a heading stays noted where its section repeats it.

    Open list items are (indent, is a lead-in note). An item whose last clause is a removal
    note ("These are no longer supported.") makes every item nested under it one, as a
    removal heading does its section; "Removed `x`. Also:" passes nothing down.

    A block (lines up to a blank line, heading or fence) noting a name's removal notes it on
    every line: a version-history block names a flag, then says "Feature flag `x` removed"."""

    def __init__(self, doc: str, noisy: bool) -> None:
        self.doc, self.noisy = doc, noisy
        self.out: list[Mention] = []
        self.fence: tuple[str, int] | None = None
        self.local: set[str] = set()     # names the doc's own examples define
        self.section: int | None = None  # the level of the removal heading whose section this is
        self.para: list[str] = []
        self.marks: list[tuple[int, int, int]] = []  # (index in `out`, line in `para`, column)
        self.para_note = False
        self.repeated: set[str] = set()  # names noted in this heading's first paragraph
        self.first = False               # the next paragraph is the first under a heading
        self.items: list[tuple[int, bool]] = []  # open list items as (indent, is a lead-in note)
        self.para_item: int | None = None  # the indent of the item this paragraph opens, if it does
        self.block: list[tuple[int, str]] = []  # (index in `out`, name) for the open block
        self.block_noted: set[str] = set()

    def end_block(self) -> None:
        out = self.out
        for i, key in self.block:
            if key in self.block_noted and not out[i].noted:
                out[i] = replace(out[i], noted=True)
        self.block.clear()
        self.block_noted.clear()

    def flush(self) -> None:
        para, out = self.para, self.out
        if not para:
            return
        joined = "\n".join(para)
        if self.para_item is not None:
            prose = _prose(joined)
            clauses = [c for c in CLAUSE.finditer(prose) if c.group(0).strip()]
            lead = bool(clauses) and bool(REMOVAL.search(prose, clauses[-1].start(), clauses[-1].end()))
            self.items.append((self.para_item, lead or self.para_note))
            self.para_item = None
        ranges = _noted(joined, self.para_note) if self.para_note or REMOVAL.search(_prose(joined)) else []
        starts = [0]
        for line in para[:-1]:
            starts.append(starts[-1] + len(line) + 1)
        noted_here = set()
        cited = issue_numbers(joined)
        for i, li, col in self.marks:
            at = starts[li] + col
            key = out[i].text.removesuffix("()")   # `x` and `x()` are one name
            noted = any(a <= at < b for a, b in ranges) or key in self.repeated
            out[i] = replace(out[i], issues=cited or out[i].issues, noted=noted or out[i].noted)
            self.block.append((i, key))
            if noted:
                noted_here.add(key)
                self.block_noted.add(key)
        if self.first:
            self.repeated.update(noted_here)
            self.first = False
        para.clear()
        self.marks.clear()

    def _fence(self, line: str) -> bool:
        """Whether `line` opens, closes or sits inside a fence, and so is not prose; opening
        a fence flushes the open paragraph and block."""
        m = FENCE.match(line)
        if m:
            marker, info = m.group(1), m.group(2)
            if self.fence is None:
                if not (marker[0] == "`" and "`" in info):
                    self.flush()
                    self.end_block()
                    self.fence = (marker[0], len(marker))
                    return True
            elif marker[0] == self.fence[0] and len(marker) >= self.fence[1] and not info.strip():
                self.fence = None
                return True
        if self.fence:
            self.local |= defined(line)
            return True
        return False

    def _structure(self, line: str, heading: re.Match[str] | None, item: re.Match[str] | None,
                   indent: int) -> None:
        """Close the paragraph, block, list items and removal section that `line` ends."""
        if heading or not line.strip() or item:
            self.flush()
        if heading or not line.strip():
            self.end_block()
        if heading:
            self.items.clear()
        elif item:
            while self.items and self.items[-1][0] >= indent:
                self.items.pop()
        elif line.strip() and not self.para and indent == 0:
            self.items.clear()  # a paragraph at the margin ends the list
        if heading:
            level = len(heading.group(1))
            if self.section is not None and level <= self.section:
                self.section = None
            if self.section is None and REMOVAL.search(_prose(line)):
                self.section = level
            self.repeated.clear()

    def _mentions(self, n: int, line: str) -> None:
        out = self.out
        autodoc = AUTODOC.match(line)
        if autodoc and classify(autodoc.group(1)):
            out.append(Mention(self.doc, n, autodoc.group(1), "name"))
        for span in SPAN.finditer(line):
            kind = classify(span.group(2))
            if kind:
                self.marks.append((len(out), len(self.para) - 1, span.start()))
                out.append(Mention(self.doc, n, LINE_SUFFIX.sub("", span.group(2).strip()), kind))
        if self.noisy:
            prose = SPAN.sub(" ", LINKS.sub(" ", line))
            for tok in NOISY.finditer(prose):
                if code_shaped(tok.group(0)) and not PRODUCT_WORD.fullmatch(tok.group(0).removesuffix("()")):
                    out.append(Mention(self.doc, n, tok.group(0), "name", noisy=True))

    def feed(self, n: int, line: str) -> None:
        if self._fence(line):
            return
        heading = HEADING.match(line)
        item = ITEM.match(line)
        indent = len(line) - len(line.lstrip())
        self._structure(line, heading, item, indent)
        if line.strip():
            if not self.para:
                self.para_note = (self.section is not None and not heading) or \
                    bool(item and any(note for _, note in self.items))
                self.para_item = indent if item else None
            self.para.append(line)
        self._mentions(n, line)
        if heading:
            self.flush()
            self.first = True
