"""Which tracked files a run reads as documentation. Pure: takes the tracked list and
returns a subset, so `audit` and `check` share one selector."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

DOC_SUFFIXES = (".md", ".mdx", ".markdown")
# Globs that keep documentation out of the code a mention is checked against: a name
# found only in other docs is still a name the code does not have. `:(glob)**/` matches
# the top level too. Other prose formats (.rst, .txt) still count as code until Gage reads them.
DOC_GLOBS = tuple(f"**/*{s}" for s in DOC_SUFFIXES)
# Files that are not the repository's own code: bundled dependencies and lockfiles. Their
# history never dates drift, so a name a vendored library dropped is not drift, and their
# docs are not the repository's. `repo` also leaves out of history whatever .gitattributes
# marks linguist-vendored or linguist-generated.
THIRD_PARTY_GLOBS = (
    "**/vendor/**", "**/node_modules/**", "**/third_party/**", "**/third-party/**",
    "**/package-lock.json", "**/npm-shrinkwrap.json", "**/yarn.lock", "**/pnpm-lock.yaml",
    "**/go.sum", "**/Cargo.lock", "**/poetry.lock", "**/uv.lock", "**/Pipfile.lock",
    "**/Gemfile.lock", "**/composer.lock",
)
NOT_CODE_GLOBS = DOC_GLOBS + THIRD_PARTY_GLOBS
# History documents record what changed, so they name removed code on purpose: a
# changelog, release notes, a changesets queue. They are left out unless asked for.
# `history`, `news` and `changes` are ordinary page names too, so they count only at the
# repository root, where they are a changelog by convention. A version suffix
# (`CHANGELOG-1.x`) and a locale tag (`CHANGELOG.zh-CN`) both match.
_SUFFIX = r"([-_.]v?\d[\w.]*)?(\.[a-z]{2}([-_][a-z]{2,4})?)?"
HISTORY_FILE = re.compile(rf"(changelog|releases|release[-_]?notes){_SUFFIX}", re.I)
ROOT_HISTORY_FILE = re.compile(rf"(changes|history|news){_SUFFIX}", re.I)
HISTORY_DIRS = frozenset({"changelog", "changelogs", "release-notes", "release_notes", "releasenotes",
                          "releases", ".changeset", ".changesets"})


@dataclass(frozen=True)
class Scope:
    paths: tuple[str, ...] = ()          # directories or files; empty means the whole repo
    only: tuple[str, ...] = ()           # globs a doc must match one of
    exclude: tuple[str, ...] = field(default=())  # globs that remove a doc
    history: bool = False                # read history documents too

    def is_whole_repo(self) -> bool:
        return not (self.paths or self.only)


def _under(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def third_party(path: str) -> bool:
    """Whether `path` matches THIRD_PARTY_GLOBS, ignoring case as the git side does. The
    leading slash lets `**/` match the top level, as git's `:(glob)` does; fnmatch's `*`
    needs a character before `/`. A repository's own `vendor/` module matches too; naming
    a path inside it brings its docs back."""
    lowered = "/" + path.lower()
    return any(fnmatchcase(lowered, g.lower()) for g in THIRD_PARTY_GLOBS)


def history(path: str) -> bool:
    """Whether `path` is a history document: a changelog-like file name, or a file under
    a release-notes or changelog directory."""
    *dirs, name = path.split("/")
    stem = name.rsplit(".", 1)[0] if name.lower().endswith(DOC_SUFFIXES) else name
    return (bool(HISTORY_FILE.fullmatch(stem)) or (not dirs and bool(ROOT_HISTORY_FILE.fullmatch(stem)))
            or any(d.lower() in HISTORY_DIRS for d in dirs))


def docs(tracked: list[str], scope: Scope) -> list[str]:
    """The documentation files in scope, sorted."""
    return _select(tracked, scope)[0]


def history_left_out(tracked: list[str], scope: Scope) -> list[str]:
    """The history documents the scope would read with `history` set, sorted."""
    return _select(tracked, scope)[1]


def _select(tracked: list[str], scope: Scope) -> tuple[list[str], list[str]]:
    """(docs, history docs left out). `fnmatchcase`'s `*` crosses `/`, so `i18n/**` and
    `i18n/*` both cover a whole tree. A bundled library's docs are not the repository's,
    and a history doc names removed code on purpose, so each is read only under a path
    given inside its own kind (`vendor/x/`, `CHANGELOG.md`) or, for history, with `history`."""
    roots = tuple(p.removeprefix("./").rstrip("/") or "." for p in scope.paths)
    vendored = tuple(r for r in roots if third_party(r + "/x"))
    historic = tuple(r for r in roots if history(r) or history(r + "/x.md"))
    out, left_out = [], []
    for path in tracked:
        if not path.lower().endswith(DOC_SUFFIXES):
            continue
        if roots and "." not in roots and not _under(path, roots):
            continue
        if third_party(path) and not _under(path, vendored):
            continue
        if scope.only and not any(fnmatchcase(path, g) for g in scope.only):
            continue
        if any(fnmatchcase(path, g) for g in scope.exclude):
            continue
        if history(path) and not scope.history and not _under(path, historic):
            left_out.append(path)
            continue
        out.append(path)
    return sorted(out), sorted(left_out)
