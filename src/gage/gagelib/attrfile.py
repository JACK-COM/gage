"""The lines `gage scope` writes into an attributes file. Pure: text in, text out.

Gage keeps its lines in one block between two marker comments and changes nothing outside
it: every other line keeps its bytes, its line ending and its place. Inside the block it
changes only the lines it is asked to: every other line, its own or hand-written, keeps
its text and its order. Deleting the block undoes all of Gage's rules. Text is read with
`surrogateescape`, so a file in any encoding round-trips.

Precedence: a later line wins in .gitattributes. The block goes at the end of the file, so
a rule chosen through Gage beats an older one beside it. A rule for a real path goes
before the first block rule it covers (a directory before the files and directories under
it, decided by path prefix), so a parent never overrides its child. A glob goes last and
so wins: only git matches globs exactly, so Gage does not guess their order. A
.gitattributes deeper in the tree and the repository's info/attributes still win over the
block; `gage scope` asks git after writing and says when a rule did not take effect."""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass

BEGIN = "# gage: begin. `gage scope` writes the lines down to `# gage: end`; it leaves the rest of this file alone."
END = "# gage: end"
BEGIN_LINE = re.compile(r"# gage: begin(?:[ .]|$)")
# What each choice writes. "read" unsets both attributes, so it reads a doc whichever
# built-in rule (history or third-party) would have left it out.
# "history" also unsets gage-ignore, so a history rule under an ignored directory takes
# effect; "ignore" needs no unset, since an ignored doc is ignored whatever else is set.
ATTRS = {"history": "gage-history -gage-ignore", "ignore": "gage-ignore", "read": "-gage-history -gage-ignore"}
CHOICE_OF = {frozenset(v.split()): k for k, v in ATTRS.items()}
GLOB = re.compile(r"(?<!\\)[*?\[]")  # an unescaped glob character
NEEDS_QUOTES = re.compile(r'[\s"\\#]')
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class AttrFileError(ValueError):
    """An attributes file or a pattern Gage will not write; the message is fit to print."""


@dataclass(frozen=True)
class Entry:
    pattern: str   # a .gitattributes pattern, unquoted
    choice: str    # "history", "ignore" or "read"


@dataclass
class Line:
    """One line inside the block, kept as written. `entry` is set for a line recording one
    of Gage's choices; `pattern` for any line naming a pattern, so a new rule is placed
    around hand-written ones too."""
    text: str               # with its line ending
    pattern: str | None
    entry: Entry | None
    gage_attrs: bool        # the line sets gage-history or gage-ignore at all


def pattern_for(rel: str, is_dir: bool, is_glob: bool = False) -> str:
    """The pattern for a repository-relative path: the root covers everything, a directory
    its tree, and a file at the root is anchored there, since a slashless pattern matches at
    any depth. A glob (`is_glob`) is taken as written; in a real path every character git
    would read as syntax (a backslash, a glob character, a leading `!`) is escaped."""
    if CONTROL.search(rel):
        raise AttrFileError(f"{rel!r} holds a control character, which an attributes line cannot carry")
    rel = rel.removeprefix("./")
    if is_glob:
        if rel.endswith("/"):
            raise AttrFileError(f"{rel!r} matches no file in git; write `{rel}**` for everything under it")
        if rel.startswith(("!", "[attr]")):
            raise AttrFileError(f"{rel!r} cannot be written: git reads a leading `!` or `[attr]` as syntax")
        return rel
    rel = re.sub(r"[\\*?\[]", lambda m: "\\" + m.group(0), rel)
    if rel.startswith("!"):
        rel = "\\" + rel
    if rel in ("", "."):
        return "**"
    if is_dir:
        return rel.rstrip("/") + "/**"
    return rel if "/" in rel else "/" + rel


def quote(pattern: str) -> str:
    """A pattern as git reads it: C-style quoted when it holds a space, quote, backslash or #."""
    if not NEEDS_QUOTES.search(pattern):
        return pattern
    return '"' + pattern.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t") + '"'


def _unquote(body: str) -> str | None:
    """A quoted pattern's text, or None for an escape Gage does not write (octal, `\\n`),
    so such a line is kept as written instead of being rewritten wrong."""
    out, i = [], 0
    while i < len(body):
        if body[i] == "\\":
            nxt = body[i + 1:i + 2]
            if nxt not in ("\\", '"', "t"):
                return None
            out.append("\t" if nxt == "t" else nxt)
            i += 2
        else:
            out.append(body[i])
            i += 1
    return "".join(out)


def _read_line(text: str) -> Line:
    bare = text.rstrip("\n").rstrip("\r").strip()
    pattern: str | None = None
    attrs: list[str] = []
    if bare.startswith('"'):
        m = re.fullmatch(r'"((?:[^"\\]|\\.)*)"(?:\s+(.*))?', bare)
        if m:
            pattern = _unquote(m.group(1))
            attrs = (m.group(2) or "").split()
    elif bare and not bare.startswith("#"):
        pattern, *attrs = bare.split()
    choice = CHOICE_OF.get(frozenset(attrs)) if len(set(attrs)) == len(attrs) else None
    gage = any(a.lstrip("-!").split("=")[0] in ("gage-history", "gage-ignore") for a in attrs)
    entry = Entry(pattern, choice) if pattern is not None and choice else None
    return Line(text, pattern, entry, gage)


def _lines(text: str) -> list[str]:
    """Lines split on `\\n` alone, as git splits them, each keeping its ending."""
    return re.findall(r"[^\n]*\n|[^\n]+$", text)


def _bare(line: str) -> str:
    return line.rstrip("\n").rstrip("\r")


@dataclass
class Parsed:
    before: list[str]       # lines before the block, endings kept
    block: list[Line]
    after: list[str]
    eol: str                # the file's line ending, for lines Gage adds
    had_block: bool


def parse(text: str) -> Parsed:
    """The file around and inside Gage's block. Refuses a block with no end marker or a
    second block, rather than guess where Gage's lines stop."""
    lines = _lines(text)
    crlf = sum(line.endswith("\r\n") for line in lines)
    eol = "\r\n" if crlf and crlf * 2 >= len(lines) else "\n"
    starts = [i for i, line in enumerate(lines) if BEGIN_LINE.match(_bare(line))]
    if not starts:
        return Parsed(lines, [], [], eol, False)
    if len(starts) > 1:
        raise AttrFileError("this file holds two `# gage: begin` blocks; merge them into one by hand first")
    start = starts[0]
    end = next((i for i in range(start + 1, len(lines)) if _bare(lines[i]).strip() == END), None)
    if end is None:
        raise AttrFileError("Gage's block has no `# gage: end` line; add it where Gage's lines stop, "
                            "or delete the block")
    return Parsed(lines[:start], [_read_line(t) for t in lines[start + 1:end]], lines[end + 1:], eol, True)


def sample(pattern: str) -> str | None:
    """A path the pattern covers, for asking git after a write, or None for a glob or a
    slashless name, which stand for no one path."""
    if pattern == "**":
        return "x.md"
    core = pattern.removesuffix("/**")
    if GLOB.search(core) or "/" not in pattern:
        return None
    core = re.sub(r"\\(.)", r"\1", core).lstrip("/")
    return core + "/x.md" if pattern.endswith("/**") else core


def _tree(pattern: str) -> str | None:
    """The directory a pattern Gage writes for a real path covers (`""` for the root), or
    None for a file pattern or a glob, which cover no other rule's path."""
    if pattern == "**":
        return ""
    if pattern.endswith("/**") and not GLOB.search(pattern[:-3]):
        return re.sub(r"\\(.)", r"\1", pattern[:-3]).lstrip("/")
    return None


def _path(pattern: str) -> str | None:
    """The path a non-glob pattern Gage writes names, or None for a glob or a hand-written
    slashless name."""
    if pattern == "**" or GLOB.search(pattern.removesuffix("/**")) or "/" not in pattern:
        return None
    return re.sub(r"\\(.)", r"\1", pattern.removesuffix("/**")).lstrip("/")


def _covers(parent: str, child: str) -> bool:
    """Whether the directory rule `parent` covers the path rule `child`: a path prefix, so
    exact for the patterns Gage writes for real paths."""
    tree, path = _tree(parent), _path(child)
    if tree is None or path is None or parent == child:
        return False  # nothing covers the root rule, and a glob is never placed by prefix
    return tree == "" or path == tree or path.startswith(tree + "/")


def _place(block: list[Line], pattern: str) -> int:
    """Where a new rule goes: before the first line it covers when every line covering it
    comes earlier, so a parent never overrides its child; otherwise, and for any glob, at
    the end of the block, where the newest choice wins. Ordering between globs is not computed, since
    only git can match them exactly."""
    if GLOB.search(pattern.removesuffix("/**")) and pattern != "**":
        return len(block)
    lines = [(i, ln.pattern) for i, ln in enumerate(block) if ln.pattern]
    last_parent = max((i for i, q in lines if _covers(q, pattern)), default=-1)
    first_child = min((i for i, q in lines if _covers(pattern, q)), default=len(block))
    return first_child if last_parent < first_child else len(block)


def render(p: Parsed) -> str:
    """The file with Gage's block holding `p.block`, or without a block when it is empty."""
    before = list(p.before)
    if before and not before[-1].endswith("\n"):
        before[-1] += p.eol  # the block starts on a line of its own
    if not p.block:
        if p.had_block and before and _bare(before[-1]) == "" and not p.after:
            before.pop()  # the blank line Gage put before its block
        return "".join(before + p.after)
    head = ([p.eol] if before and _bare(before[-1]).strip() and not p.had_block else []) + [BEGIN + p.eol]
    return "".join(before + head + [ln.text for ln in p.block] + [END + p.eol] + p.after)


def edit(text: str, set_to: dict[str, str] | None = None,
         remove: set[str] | frozenset[str] = frozenset()) -> str:
    """`text` with each pattern in `set_to` given its choice and each pattern in `remove`
    dropped from Gage's lines. Returns `text` itself when nothing changes, so a file Gage
    has no business with is never rewritten. Refuses to set a pattern that a hand-written
    block line already gives a gage attribute, since only a person can merge the two."""
    p = parse(text)
    set_to = set_to or {}
    for pattern in set_to:
        clash = next((ln for ln in p.block if ln.pattern == pattern and not ln.entry and ln.gage_attrs), None)
        if clash:
            raise AttrFileError(f"the block already sets a gage attribute for {pattern} by hand "
                                f"({_bare(clash.text).strip()}); change that line instead")
    changed = False
    for pattern in remove:
        mine = [ln for ln in p.block if ln.entry and ln.entry.pattern == pattern]
        p.block = [ln for ln in p.block if not any(ln is m for m in mine)]
        changed = changed or bool(mine)
    for pattern, choice in set_to.items():
        line = Line(f"{quote(pattern)} {ATTRS[choice]}{p.eol}", pattern, Entry(pattern, choice), True)
        at = [i for i, ln in enumerate(p.block) if ln.entry and ln.entry.pattern == pattern]
        if len(at) == 1 and p.block[at[0]].entry == line.entry:
            continue
        if at:  # one line per pattern: the first copy takes the choice, the rest go
            p.block[at[0]] = line
            p.block = [ln for i, ln in enumerate(p.block) if i not in at[1:]]
        else:
            p.block.insert(_place(p.block, pattern), line)
        changed = True
    return render(p) if changed else text


def entries(text: str) -> list[Entry]:
    return [ln.entry for ln in parse(text).block if ln.entry]


def diff(old: str, new: str, name: str) -> str:
    """A unified diff of the change, for a person to read before it is written. A line
    ending change shows, since the lines are compared with their endings."""
    return "".join(difflib.unified_diff(_lines(old), _lines(new), name, name))
