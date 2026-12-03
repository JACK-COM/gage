"""Changed and cited: doc lines naming a live name whose definition changed after the line
was written. The name still exists, so nothing is drift, but the doc may describe what the
code used to do; a person reads both. Never blocking, and opt-in (`audit --suspects`),
because it blames every cited doc and definition.

A definition counts by its signature: a function's or method's header up to its body, a
class's, type's or module's first line. A changed signature is what makes a doc's account
wrong, while a body changes for reasons the doc never described. Blame reads past
whitespace and the commits `.git-blame-ignore-revs` names, so a mass reformat dates
nothing. A name defined more than once in the repository's own code, or only in its
tests, is left out: which definition the doc means is a guess."""
from __future__ import annotations

import re
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import _languages as table
from . import repo, structure
from .mentions import Mention

WORKERS = 8
# A kind whose signature can run over several lines; any other counts by its first line.
_CALLABLE = re.compile(r"function|method|variable_declarator")
# The line ending a signature: a Python header's colon, or a brace opening a body.
_HEADER_END = re.compile(r"(?::|\{|=>|=)\s*(?:#.*|//.*)?$")
_TEST_PATH = re.compile(r"(?:^|/)(?:tests?|spec|__tests__|testing)/|(?:^|/)test_[^/]*$|(?:^|/)tests?\.\w+$|_test\.\w+$|\.(?:spec|test)\.\w+$")


@dataclass(frozen=True)
class Definition:
    path: str
    start: int  # 1-based, inclusive
    end: int


@dataclass(frozen=True)
class Suspect:
    mention: Mention
    definition: Definition
    sha: str          # the latest commit to change the definition
    changed: int      # its committer time
    written: int      # when the doc line was last written


@dataclass(frozen=True)
class _Def:
    name: str
    definition: Definition
    last: int  # the node's last line, 1-based: what it encloses


def _all_definitions(root: Path) -> list[_Def]:
    """Every definition in the repository's own code, outside its tests."""
    if not structure.available():
        return []
    files = structure.texts(root, structure.own_code(root), repo.WORKTREE)
    langs = {lang for p in files if (lang := structure.language_of(p))}
    hits, _ = structure._scan_all({lang: table.definition_rules(lang) for lang in langs}, files)
    out = []
    for h in hits:
        lang = structure.language_of(h["file"])
        if not lang or _TEST_PATH.search(h["file"]):
            continue
        entry = table.LANGUAGES[lang]["definition"][int(h["ruleId"].rsplit("-", 1)[1])]
        name = _name(h, entry)
        if name:
            start = h["range"]["start"]["line"] + 1
            out.append(_Def(name, Definition(h["file"], start, start + _signature_lines(h, entry) - 1),
                            h["range"]["end"]["line"] + 1))
    return out


def definitions(root: Path, mentions: list[Mention]) -> dict[Mention, Definition]:
    """The one definition each mention names, by its last part. A dotted mention's parent
    part must enclose it (`Response.content` inside class `Response`) or name its file or a
    directory on its path (`utils.quote` in utils.py); a mention left with more than one
    candidate, or none, names nothing."""
    by_name: dict[str, list[_Def]] = {}
    for d in _all_definitions(root):
        by_name.setdefault(d.name, []).append(d)
    out: dict[Mention, Definition] = {}
    for m in mentions:
        if m.kind != "name" or not m.segments:
            continue
        found = by_name.get(m.segments[-1], [])
        if len(m.segments) == 1 and not (m.text.endswith("()") or m.text[:1].isupper()):
            continue  # a bare lowercase word (`can_delete`) is as often an option or a field as a definition
        if len(m.segments) > 1:
            parent = m.segments[-2]
            found = [c for c in found if parent in _places(c.definition.path) or any(
                p.definition.path == c.definition.path and p.definition.start < c.definition.start <= p.last
                for p in by_name.get(parent, []))]
        if len({c.definition for c in found}) == 1:
            out[m] = found[0].definition
    return out


def _places(path: str) -> set[str]:
    """The module names a file answers to: its stem and its directories."""
    parts = path.split("/")
    return {*parts[:-1], parts[-1].rsplit(".", 1)[0]}


def _signature_lines(hit: dict[str, object], entry: dict[str, object]) -> int:
    """How many lines a definition's signature takes: up to the line opening its body."""
    if not _CALLABLE.search(str(entry.get("kind", ""))):
        return 1
    lines = str(hit.get("text", "")).split("\n")
    return next((i + 1 for i, line in enumerate(lines[:40]) if _HEADER_END.search(line)), 1)


def _name(hit: dict[str, object], entry: dict[str, object]) -> str | None:
    """The defined name: ast-grep reports the whole node, so the name is the first word
    after the node's keyword that the entry's name rule would accept."""
    text = re.sub(r"@\w+(?:\([^)]*\))?\s*", "", str(hit.get("text", "")))  # decorators, attributes
    words = re.findall(r"[A-Za-z_]\w*", text.split("\n", 1)[0])
    keywords = {"def", "async", "class", "func", "fun", "function", "interface", "type", "enum", "struct",
                "protocol", "object", "typealias", "module", "const", "let", "var", "export", "default",
                "public", "private", "internal", "open", "final", "static", "abstract", "data", "sealed",
                "self", "get", "set", "override", "mutating", "inline", "suspend", "declare", "readonly",
                "protected", "fileprivate", "indirect", "lateinit", "companion", "annotation", "inner",
                "value", "actor", "extension", "case", "infix", "operator", "tailrec", "external"}
    if entry.get("kind") == "method_declaration" and text.startswith("func ("):  # Go receiver
        text = text.split(")", 1)[1] if ")" in text else text
        words = re.findall(r"[A-Za-z_]\w*", text.split("\n", 1)[0])
    return next((w for w in words if w not in keywords), None)


def _blame_times(root: Path, path: str, ranges: Iterable[tuple[int, int]]) -> dict[int, tuple[str, int]]:
    """For each line in `ranges` of `path` at HEAD, the commit that last changed it and its
    committer time. A line the work tree changed but no commit holds is left out."""
    args = ["blame", "--porcelain", "-w"]
    if (root / ".git-blame-ignore-revs").is_file():
        args += ["--ignore-revs-file", ".git-blame-ignore-revs"]
    for a, b in sorted(set(ranges)):
        args += ["-L", f"{a},{b}"]
    try:
        raw = repo._git(root, *args, "HEAD", "--", path).decode("utf-8", "replace")
    except repo.RepoError:
        return {}
    times: dict[str, int] = {}
    out: dict[int, tuple[str, int]] = {}
    sha = ""
    line = 0
    for row in raw.split("\n"):
        head = row.split(" ")
        if len(head) >= 3 and len(head[0]) in (40, 64) and all(c in "0123456789abcdef" for c in head[0]):  # SHA-1 or SHA-256
            sha, line = head[0], int(head[2])
        elif row.startswith("committer-time "):
            times[sha] = int(row.split(" ", 1)[1])
        elif row.startswith("\t") and sha and not sha.startswith("0000000"):
            out[line] = (sha, times.get(sha, 0))
    return out


def find(root: Path, live: list[Mention]) -> list[Suspect]:
    """Suspects among `live`: mentions with no finding, whose name's last part is defined
    once in the repository's own code and was changed after the doc line was written."""
    defs = definitions(root, live)
    cited = [m for m in defs if m.doc != defs[m].path]
    if not cited:
        return []
    by_doc: dict[str, set[tuple[int, int]]] = {}
    for m in cited:
        by_doc.setdefault(m.doc, set()).add((m.line, m.line))
    by_def: dict[str, set[tuple[int, int]]] = {}
    for d in {defs[m] for m in cited}:
        by_def.setdefault(d.path, set()).add((d.start, d.end))
    with ThreadPoolExecutor(WORKERS) as pool:
        doc_times = dict(zip(by_doc, pool.map(lambda p: _blame_times(root, p, by_doc[p]), by_doc)))
        def_times = dict(zip(by_def, pool.map(lambda p: _blame_times(root, p, by_def[p]), by_def)))
    out = []
    for m in cited:
        d = defs[m]
        written = doc_times.get(m.doc, {}).get(m.line)
        span = [def_times.get(d.path, {}).get(i) for i in range(d.start, d.end + 1)]
        latest = max((s for s in span if s), key=lambda s: s[1], default=None)
        if written and latest and latest[1] > written[1]:
            out.append(Suspect(m, d, latest[0], latest[1], written[1]))
    return sorted(out, key=lambda s: (s.mention.doc, s.mention.line, s.mention.text))
