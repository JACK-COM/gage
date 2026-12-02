"""Which tracked files a run reads as documentation. Pure: takes the tracked list and
returns a subset, so `audit` and `check` share one selector."""
from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase

DOC_SUFFIXES = (".md", ".mdx", ".markdown")
# Globs that keep documentation out of the code a mention is checked against: a name
# found only in other docs is still a name the code does not have. `:(glob)**/` matches
# the top level too. Other prose formats (.rst, .txt) still count as code until Gage reads them.
DOC_GLOBS = tuple(f"**/*{s}" for s in DOC_SUFFIXES)


@dataclass(frozen=True)
class Scope:
    paths: tuple[str, ...] = ()          # directories or files; empty means the whole repo
    only: tuple[str, ...] = ()           # globs a doc must match one of
    exclude: tuple[str, ...] = field(default=())  # globs that remove a doc

    def is_whole_repo(self) -> bool:
        return not (self.paths or self.only)


def _under(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def docs(tracked: list[str], scope: Scope) -> list[str]:
    """The documentation files in scope, sorted. `fnmatchcase`'s `*` crosses `/`, so
    `i18n/**` and `i18n/*` both cover a whole tree."""
    roots = tuple(p.removeprefix("./").rstrip("/") or "." for p in scope.paths)
    out = []
    for path in tracked:
        if not path.lower().endswith(DOC_SUFFIXES):
            continue
        if roots and "." not in roots and not _under(path, roots):
            continue
        if scope.only and not any(fnmatchcase(path, g) for g in scope.only):
            continue
        if any(fnmatchcase(path, g) for g in scope.exclude):
            continue
        out.append(path)
    return sorted(out)
