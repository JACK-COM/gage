"""Mentions against the code and its history. Drift is something the code once had and no
longer has, so a mention resolves as live (the code has it now), drifted (the code had it,
and history says which commit removed, deleted or renamed it), or unknown (the code never
had it: another system's name, or a typo). Drift a person must confirm is set apart: a name
the code may still build at runtime, and a bare file name matching only a deep path. Pure:
the caller supplies every fact."""
from __future__ import annotations

import posixpath
from collections.abc import Iterable
from dataclasses import dataclass

from .mentions import Mention
from .model import Change, Facts

DRIFTED = ("removed-name", "removed-path")


@dataclass(frozen=True)
class Finding:
    mention: Mention
    kind: str              # "removed-name", "removed-path", "generated-name", "ambiguous-path",
                           # "unknown-name" or "unknown-path"
    missing: str           # the segment or path the code lacks
    change: Change | None = None

    @property
    def certain(self) -> bool:
        """Decidable drift from a marked mention outside a removal note; the only kind
        `check` may block on."""
        return self.kind in DRIFTED and not (self.mention.noisy or self.mention.noted)

    @property
    def noted(self) -> bool:
        """Drift a removal note cites on purpose ("`X` is removed"): a person checks it."""
        return self.kind in DRIFTED and self.mention.noted and not self.mention.noisy


def words(mentions: Iterable[Mention]) -> set[str]:
    """Every name segment the code must be searched for."""
    return {seg for m in mentions for seg in m.segments}


def path_texts(mentions: Iterable[Mention]) -> set[str]:
    """Path mentions as written, searched as plain text: a path the code names as a string
    (`app.json`) is a runtime file, not a missing one."""
    return {m.text.rstrip("/").removeprefix("./") for m in mentions if m.kind == "path"}


def splits(name: str) -> list[tuple[str, str]]:
    """Ways a snake_case name could be assembled at runtime from a literal prefix and a
    word: `tool_run` from `tool_` and `run`."""
    return [(name[:i + 1], name[i + 1:]) for i, c in enumerate(name) if c == "_" and 0 < i < len(name) - 1]


def literal_forms(prefix: str) -> list[str]:
    """How a prefix looks when code builds a name from it: opening a string or template
    (`"tool_`, `'tool_`, `` `tool_ ``) or followed by a placeholder (`tool_{`, `tool_%`,
    `tool_$`). A bare `tool_` inside another identifier is not evidence."""
    return [f'"{prefix}', f"'{prefix}", f"`{prefix}", f"{prefix}{{", f"{prefix}%", f"{prefix}$"]


def assemblable(name: str, literal_prefixes: set[str], suffixes: set[str]) -> bool:
    return any(pre in literal_prefixes and rest in suffixes for pre, rest in splits(name))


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


def _within(path: str, cands: tuple[str, str]) -> bool:
    """`path` is inside a directory a candidate names."""
    return any(("/" + path).find("/" + c + "/") != -1 for c in cands)


def _anchored(path: str, cands: tuple[str, str]) -> bool:
    """`path` is a candidate itself, or inside one: the doc's words place it."""
    return any(path == c or path.startswith(c + "/") for c in cands)


def placed(m: Mention, files: Iterable[str]) -> bool:
    """Whether a path mention gives a parent directory (`config/app.yml`), or matches one
    of `files` at the root or beside its doc, itself or as a directory there. A bare name
    (`values.yaml`, `chart/`) matching only deeper paths might mean another system's."""
    cands = _candidates(m)
    return "/" in cands[0] or any(_anchored(f, cands) for f in files)


def path_live(m: Mention, files: set[str], dirs: set[str], in_code: set[str]) -> bool:
    cands = _candidates(m)
    if cands[0] in in_code:
        return True
    return any(_matches(f, cands) for f in files) or any(_matches(d, cands) for d in dirs)


def dead_paths(mentions: Iterable[Mention], tracked: list[str], in_code: set[str]) -> list[Mention]:
    files = set(tracked)
    dirs = _dirs(files)
    return [m for m in mentions if m.kind == "path" and not path_live(m, files, dirs, in_code)]


def resolve(mentions: list[Mention], facts: Facts) -> list[Finding]:
    """Every mention that is not live, classified by what history says about it."""
    files = set(facts.tracked)
    dirs = _dirs(files)
    out = []
    for m in mentions:
        if m.kind == "path":
            if path_live(m, files, dirs, facts.in_code):
                continue
            cands = _candidates(m)
            hits = [(old, c) for old, c in facts.path_history if _matches(old, cands) or _within(old, cands)]
            where = next((c for old, c in hits if _anchored(old, cands)), None)
            if where or (hits and "/" in cands[0]):
                out.append(Finding(m, "removed-path", m.text, where or hits[0][1]))
            elif hits:
                # A bare name (`values.yaml`, `chart/`) matching only a path deep in the
                # tree may mean another system's of that name; only a person can tell.
                out.append(Finding(m, "ambiguous-path", m.text, hits[0][1]))
            else:
                out.append(Finding(m, "unknown-path", m.text))
            continue
        gone = [s for s in m.segments if s not in facts.present]
        if not gone:
            continue
        drifted = next((s for s in gone if s in facts.removed), None)
        if drifted and assemblable(drifted, facts.literal_prefixes, facts.suffixes):
            out.append(Finding(m, "generated-name", drifted, facts.removed[drifted]))
        elif drifted:
            out.append(Finding(m, "removed-name", drifted, facts.removed[drifted]))
        else:
            out.append(Finding(m, "unknown-name", gone[0]))
    return out
