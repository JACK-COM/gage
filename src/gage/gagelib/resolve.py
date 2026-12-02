"""Mentions against the code and its history. Drift is something the code once had and no
longer has, so a mention resolves three ways: live (the code has it now), drifted (the code
had it, and history says which commit removed, deleted or renamed it), or unknown (the code
never had it: another system's name, or a typo). Pure: the caller supplies every fact."""
from __future__ import annotations

import posixpath
from collections.abc import Iterable
from dataclasses import dataclass

from .mentions import Mention
from .repo import Change

DRIFTED = ("removed-name", "removed-path")


@dataclass(frozen=True)
class Finding:
    mention: Mention
    kind: str              # "removed-name", "removed-path", "generated-name", "unknown-name", "unknown-path"
    missing: str           # the segment or path the code lacks
    change: Change | None = None

    @property
    def certain(self) -> bool:
        """Decidable drift from a marked mention; the only kind `check` may block on."""
        return self.kind in DRIFTED and not self.mention.noisy


def words(mentions: Iterable[Mention]) -> set[str]:
    """Every name segment the code must be searched for."""
    return {seg for m in mentions for seg in m.segments}


def path_texts(mentions: Iterable[Mention]) -> set[str]:
    """Path mentions as written, searched as plain text: a path the code names as a string
    (`augur.json`) is a runtime file, not a missing one."""
    return {m.text.rstrip("/").removeprefix("./") for m in mentions if m.kind == "path"}


def splits(name: str) -> list[tuple[str, str]]:
    """Ways a snake_case name could be assembled at runtime from a literal prefix and a
    word: `locket_audit` from `locket_` and `audit`."""
    return [(name[:i + 1], name[i + 1:]) for i, c in enumerate(name) if c == "_" and 0 < i < len(name) - 1]


def assemblable(name: str, prefixes: set[str], suffixes: set[str]) -> bool:
    """True when some prefix of `name` appears in the code as text and the rest as a word,
    so the name may be built at runtime (an f-string, a format call) rather than gone."""
    return any(pre in prefixes and rest in suffixes for pre, rest in splits(name))


def _dirs(files: set[str]) -> set[str]:
    out: set[str] = set()
    for f in files:
        while "/" in f:
            f = posixpath.dirname(f)
            out.add(f)
    return out


def _candidates(m: Mention) -> tuple[str, str]:
    raw = m.text.rstrip("/").removeprefix("./")
    return raw, posixpath.normpath(posixpath.join(posixpath.dirname(m.doc), raw))


def _matches(path: str, cands: tuple[str, str]) -> bool:
    return any(path == c or path.endswith("/" + c) for c in cands)


def path_live(m: Mention, files: set[str], dirs: set[str], in_code: set[str]) -> bool:
    cands = _candidates(m)
    if cands[0] in in_code:
        return True
    return any(_matches(f, cands) for f in files) or any(_matches(d, cands) for d in dirs)


def resolve(mentions: list[Mention], tracked: list[str], present: set[str], in_code: set[str],
            removed: dict[str, Change], path_history: list[tuple[str, Change]],
            prefixes: set[str] | None = None, suffixes: set[str] | None = None) -> list[Finding]:
    """Every mention that is not live, classified by what history says about it."""
    files = set(tracked)
    dirs = _dirs(files)
    prefixes, suffixes = prefixes or set(), suffixes or set()
    out = []
    for m in mentions:
        if m.kind == "path":
            if path_live(m, files, dirs, in_code):
                continue
            cands = _candidates(m)
            hit = next((c for old, c in path_history if _matches(old, cands)), None)
            out.append(Finding(m, "removed-path" if hit else "unknown-path", m.text, hit))
            continue
        gone = [s for s in m.segments if s not in present]
        if not gone:
            continue
        drifted = next((s for s in gone if s in removed), None)
        if drifted and assemblable(drifted, prefixes, suffixes):
            out.append(Finding(m, "generated-name", drifted, removed[drifted]))
        elif drifted:
            out.append(Finding(m, "removed-name", drifted, removed[drifted]))
        else:
            out.append(Finding(m, "unknown-name", gone[0]))
    return out
