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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import repo, structure
from .mentions import Mention

WORKERS = 8
_TEST_PATH = re.compile(r"(?:^|/)(?:tests?|spec|__tests__|testing)/|(?:^|/)test_[^/]*$|(?:^|/)tests?\.\w+$"
                        r"|_test\.\w+$|\.(?:spec|test)\.\w+$")


@dataclass(frozen=True)
class Definition:
    path: str
    start: int  # 1-based, inclusive
    end: int    # the signature's last line


@dataclass(frozen=True)
class Suspect:
    mention: Mention
    definition: Definition
    sha: str          # the latest commit to change the definition
    changed: int      # its committer time
    written: int      # when the doc line was last written


def definitions(root: Path, mentions: list[Mention]) -> dict[Mention, Definition]:
    """The one definition each mention names, by its last part, in the repository's own
    code outside its tests. A dotted mention's parent part must enclose it
    (`Response.content` inside class `Response`) or name its file or a directory on its
    path (`utils.quote` in utils.py); a mention left with more than one candidate, or
    none, names nothing; so does an undotted name that is neither a call (`render()`) nor
    a class (`Paginator`)."""
    files = structure.texts(root, [p for p in structure.own_code(root) if not _TEST_PATH.search(p)], repo.WORKTREE)
    found_all, _ = structure.definitions(files)
    by_name: dict[str, list[structure.Defined]] = {}
    for d in found_all:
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
            found = [c for c in found if parent in _places(c.path) or any(
                p.path == c.path and p.start < c.start <= p.last for p in by_name.get(parent, []))]
        sites = {Definition(c.path, c.start, c.signature) for c in found}
        if len(sites) == 1:
            out[m] = sites.pop()
    return out


def _places(path: str) -> set[str]:
    """The module names a file answers to: its stem and its directories."""
    parts = path.split("/")
    return {*parts[:-1], parts[-1].rsplit(".", 1)[0]}


def _blame(root: Path, path: str, ranges: set[tuple[int, int]]) -> dict[int, tuple[str, int]]:
    try:
        return repo.blame(root, path, ranges)
    except repo.RepoError:  # a path git cannot blame (deleted, or beyond its end): no lead
        return {}


def find(root: Path, live: list[Mention]) -> list[Suspect]:
    """Suspects among `live`: mentions with no finding, whose name is defined once in the
    repository's own code and whose signature changed after the doc line was written.
    Blame reads the work tree, as the mentions' line numbers do."""
    defs = definitions(root, live)
    cited = [m for m in defs if m.doc != defs[m].path]
    if not cited:
        return []
    jobs: dict[str, set[tuple[int, int]]] = {}
    for m in cited:
        jobs.setdefault(m.doc, set()).add((m.line, m.line))
        jobs.setdefault(defs[m].path, set()).add((defs[m].start, defs[m].end))
    with ThreadPoolExecutor(WORKERS) as pool:
        times = dict(zip(jobs, pool.map(lambda p: _blame(root, p, jobs[p]), jobs), strict=True))
    out = []
    for m in cited:
        d = defs[m]
        written = times.get(m.doc, {}).get(m.line)
        span = [s for i in range(d.start, d.end + 1) if (s := times.get(d.path, {}).get(i))]
        latest = max(span, key=lambda s: s[1], default=None)
        if written and latest and latest[1] > written[1]:
            out.append(Suspect(m, d, latest[0], latest[1], written[1]))
    return sorted(out, key=lambda s: (s.mention.doc, s.mention.line, s.mention.text))
