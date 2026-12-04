"""Which tracked files a run reads as documentation. Pure: takes the tracked list and
returns a subset, so `audit` and `check` share one selector."""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Literal

DOC_SUFFIXES = (".md", ".mdx", ".markdown", ".rst")
# Doc formats Gage does not read yet; a run names how many it passed over, so a clean
# result over them is never mistaken for a checked one.
UNREAD_SUFFIXES = (".adoc", ".asciidoc")

# Globs that keep documentation out of the code a mention is checked against: a name
# found only in other docs is still a name the code does not have. `:(glob)**/` matches
# the top level too. Other prose formats (.rst, .txt) still count as code until Gage reads them.
_BASE_DOC_GLOBS = tuple(f"**/*{s}" for s in DOC_SUFFIXES)
# Lists, not tuples, on purpose: `configure` extends them in place with a Sphinx project's
# own suffixes (`docs/**/*.txt`), so every holder of the list (audit.CODE_ONLY, the pathspecs
# history is read through) sees one run's rules. git applies a path glob at every revision,
# so a doc that was always a `.txt` never reads as code in history either.
DOC_GLOBS: list[str] = list(_BASE_DOC_GLOBS)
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
# Generated or rendered documentation that is not the repository's code either: a roff man
# page (`django-admin.1`). Its history never dates drift.
RENDERED_DOC_GLOBS = tuple(f"**/man/**/*.{n}" for n in range(1, 10))
# Documentation in a format Gage does not read (LaTeX, Texinfo, SGML): a repository that
# once kept its docs so (CPython until 2007) deleted every name they held with the tree.
PROSE_SOURCE_GLOBS = ("**/*.tex", "**/*.texi", "**/*.sgml",
                      # A backup or merge leftover copies another file, so deleting it removes nothing.
                      "**/*.bak", "**/*.bak[-.]*", "**/*.orig", "**/*~")
NOT_CODE_GLOBS: list[str] = DOC_GLOBS + list(THIRD_PARTY_GLOBS) + list(RENDERED_DOC_GLOBS) + list(PROSE_SOURCE_GLOBS)
_RST_DIRS: dict[str, tuple[str, ...]] = {}    # Sphinx directory -> extra suffixes read as rst
_OTHER_DIRS: dict[str, tuple[str, ...]] = {}  # Sphinx directory -> suffixes another parser reads
_EXCLUDE_RES: dict[str, tuple[re.Pattern[str], ...]] = {}  # Sphinx directory -> its `exclude_patterns`, compiled
# A Locket store's answer for one run (`configure_locket`): tracked Markdown docs its corpus
# leaves out, the directories holding only such docs, and its ledgers. A directory probe
# (`host/x.md`) reads as left out only under such a directory, so naming `host` reads it as
# naming `vendor/x` does, while naming `memory` never brings in `memory/archive`.
_LOCKET_OUT: set[str] = set()
_LOCKET_OUT_DIRS: set[str] = set()
_LOCKET_LEDGERS: set[str] = set()
# Files a Sphinx directory holds under a source suffix that are never sources: a project's
# `requirements.txt` or `LICENSE.txt` beside a root conf.py reading `.txt`.
NOT_SOURCES = re.compile(r"(requirements|constraints|license|licence|copying|notice|authors|cmakelists|robots)"
                         r"([-_.][\w.-]*)?\.\w+$", re.I)


def configure(rst: dict[str, tuple[str, ...]], other: dict[str, tuple[str, ...]] | None = None,
              confs: tuple[str, ...] = (), excludes: dict[str, tuple[str, ...]] | None = None) -> None:
    """Set one run's Sphinx rules (see `sphinx.rules`): suffixes read as reStructuredText
    under each Sphinx directory, suffixes another parser reads there, and the Sphinx
    conf.py files, which configure the docs build and whose edits never date drift."""
    _RST_DIRS.clear()
    _RST_DIRS.update(rst)
    _OTHER_DIRS.clear()
    _OTHER_DIRS.update(other or {})
    _EXCLUDE_RES.clear()
    for d, globs in (excludes or {}).items():
        # Doc discovery compiles the patterns as written (`compile_matchers`); only Sphinx's
        # `Matcher`, used elsewhere, also matches a leading `**/` pattern's tail at the top.
        _EXCLUDE_RES[d] = tuple(p for g in globs if (p := sphinx_pattern(g)) is not None)
    # A superset: is_rst narrows which of these are read, but the code search leaves them all
    # out, so a name held only in a `requirements.txt` beside a `.txt` Sphinx tree reads as
    # never seen (shown only under --unknown).
    extra = [f"{d}/**/*{s}" if d else f"**/*{s}" for d, sufs in rst.items() for s in sufs]
    DOC_GLOBS[:] = [*_BASE_DOC_GLOBS, *extra]
    NOT_CODE_GLOBS[:] = [*DOC_GLOBS, *THIRD_PARTY_GLOBS, *RENDERED_DOC_GLOBS, *PROSE_SOURCE_GLOBS, *confs]


def configure_locket(roles: dict[str, str] | None, tracked: list[str], leave_out: bool = True) -> tuple[int, int]:
    """Set one run's Locket rules from `locket roles` (None where no store is here): a
    ledger is history, and with `leave_out`, a tracked `.md` doc the store does not read is
    left out as ignored. Returns (ledgers, docs left out), for the note a run prints.

    Locket reads the work tree, so a run at a commit passes `leave_out=False`: a doc that
    commit tracks and the work tree has since lost would otherwise read as outside the
    store, and its drift would go unseen."""
    _LOCKET_OUT.clear()
    _LOCKET_OUT_DIRS.clear()
    _LOCKET_LEDGERS.clear()
    if roles is None:
        return 0, 0
    _LOCKET_LEDGERS.update(p for p, r in roles.items() if r == "ledger")
    if leave_out:
        _LOCKET_OUT.update(t for t in tracked if t.endswith(".md") and t not in roles)
        held = {d for t in tracked if t.endswith(".md") and t in roles for d in _parents(t)}
        _LOCKET_OUT_DIRS.update(d for t in _LOCKET_OUT for d in _parents(t) if d not in held)
    return len(_LOCKET_LEDGERS), len(_LOCKET_OUT)


def _parents(path: str) -> list[str]:
    """Every directory above `path`, nearest last: `a/b/c.md` gives `a`, `a/b`."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


def _locket_out(path: str) -> bool:
    return path in _LOCKET_OUT or posixpath.dirname(path) in _LOCKET_OUT_DIRS


def _under_dir(path: str, d: str) -> bool:
    return not d or path.startswith(d + "/")


def _nearest(path: str, dirs: dict[str, tuple[str, ...]]) -> str | None:
    """The deepest of `dirs` holding `path`: the conf.py that governs it."""
    held = [d for d in dirs if _under_dir(path, d)]
    return max(held, key=len) if held else None


def sphinx_pattern(pattern: str) -> re.Pattern[str] | None:
    """A Sphinx `exclude_patterns` glob as Sphinx reads it (`sphinx.util.matching`): `**`
    crosses `/`, `*`, `?` and a class do not, and a `]` first in a class is literal. None
    for a pattern Sphinx itself could not compile."""
    out, i, n = "", 0, len(pattern)
    while i < n:
        c = pattern[i]
        i += 1
        if c == "*":
            if i < n and pattern[i] == "*":
                i += 1
                out += ".*"
            else:
                out += "[^/]*"
        elif c == "?":
            out += "[^/]"
        elif c == "[":
            j = i
            if j < n and pattern[j] == "!":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out += "\\["
            else:
                stuff = pattern[i:j].replace("\\", "\\\\")
                i = j + 1
                if stuff[0] == "!":
                    stuff = "^/" + stuff[1:]
                elif stuff[0] == "^":
                    stuff = "\\" + stuff
                out += f"[{stuff}]"
        else:
            out += re.escape(c)
    try:
        return re.compile(out + r"\Z")
    except re.error:
        return None


def _excluded(rel: str, d: str) -> bool:
    """Whether a Sphinx directory's `exclude_patterns`, or a `_build` directory, rules out
    `rel` or a directory above it, as Sphinx prunes an excluded directory whole."""
    parts = rel.split("/")
    if "_build" in parts[:-1]:
        return True
    pats = _EXCLUDE_RES.get(d, ())
    return any(p.match("/".join(parts[:i])) for p in pats for i in range(1, len(parts) + 1))


def is_rst(path: str) -> bool:
    """Whether `path` is read as reStructuredText: a `.rst`, or a suffix the nearest Sphinx
    conf.py above it names (Django's `.txt`), unless its `exclude_patterns`, a `_build`
    directory or, for a named suffix, a project file name (`requirements.txt`) rules it out."""
    low = path.lower()
    d = _nearest(path, _RST_DIRS)
    rel = path[len(d) + 1:] if d else path
    if low.endswith(".rst"):
        return d is None or not _excluded(rel, d)
    if d is None or not low.endswith(_RST_DIRS[d]):
        return False
    return not NOT_SOURCES.match(posixpath.basename(rel)) and not _excluded(rel, d)


def is_doc(path: str) -> bool:
    return path.lower().endswith(DOC_SUFFIXES) or is_rst(path)
# History documents record what changed, so they name removed code on purpose: a
# changelog, release notes, a changesets queue. They are left out unless asked for.
# `history`, `news`, `changes` and `releases` are ordinary page names too, so they count
# only at the repository root, where they are a changelog by convention. A version suffix
# (`CHANGELOG-1.x`) and a locale tag (`CHANGELOG.zh-CN`) both match.
_SUFFIX = r"([-_.]v?\d[\w.]*)?(\.[a-z]{2}([-_][a-z]{2,4})?)?"
# A deprecation timeline (Django's `deprecation.txt`) lists what each release removes.
HISTORY_FILE = re.compile(rf"(changelog|release[-_]?notes|deprecations?|deprecation[-_]timeline){_SUFFIX}", re.I)
ROOT_HISTORY_FILE = re.compile(rf"(changes|history|news|releases){_SUFFIX}", re.I)
# `releases/` is also a product feature in a forge's docs (GitLab's
# `doc/user/project/releases/`), so only a version-named child of it is history (Django's
# `docs/releases/4.2.txt`).
VERSIONED_DIR = "releases"
VERSION_NAME = re.compile(r"v?\d", re.I)
# A blog announces releases, so its posts name what each release removed.
HISTORY_DIRS = frozenset({"changelog", "changelogs", "release-notes", "release_notes", "releasenotes",
                          ".changeset", ".changesets", "blog",
                          "news.d", "whatsnew",  # CPython's per-release fragments and What's New
                          "archive", "archives", "archived"})
# The attributes a repository (or a user, through core.attributesFile) sets to override
# the built-in rules: `gage-history` marks a history doc and `-gage-history` reads one the
# rules would leave out; `gage-ignore` leaves a doc out and `-gage-ignore` reads a
# third-party one. An attribute nobody set leaves the built-in rule in force.
ATTRIBUTES = ("gage-history", "gage-ignore")
NO_ATTRS = {a: "unspecified" for a in ATTRIBUTES}
Terms = tuple[tuple[str, frozenset[str]], ...]  # `--where`: each key with the values it accepts


@dataclass(frozen=True)
class Scope:
    paths: tuple[str, ...] = ()          # directories or files; empty means the whole repo
    only: tuple[str, ...] = ()           # globs a doc must match one of
    exclude: tuple[str, ...] = field(default=())  # globs that remove a doc
    history: bool = False                # read history documents too
    where: Terms = ()                    # `--where` terms, applied by `audit.plan`

    def is_whole_repo(self) -> bool:
        return not (self.paths or self.only or self.where)


def under(path: str, roots: tuple[str, ...]) -> bool:
    """Whether `path` is one of `roots` or inside one."""
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def third_party(path: str) -> bool:
    """Whether `path` matches THIRD_PARTY_GLOBS, ignoring case as the git side does. The
    leading slash lets `**/` match the top level, as git's `:(glob)` does; fnmatch's `*`
    needs a character before `/`. A repository's own `vendor/` module matches too; naming
    a path inside it brings its docs back."""
    lowered = "/" + path.lower()
    return any(fnmatchcase(lowered, g.lower()) for g in THIRD_PARTY_GLOBS)


def history_rule(path: str) -> str | None:
    """The built-in rule that makes `path` a history document, fit to print, or None: a
    changelog-like file name, a file under a release-notes, changelog or blog directory, or
    a version-named file or folder under a releases directory."""
    *dirs, name = path.split("/")
    stem = name.rsplit(".", 1)[0] if is_doc(path) or name.lower().endswith(UNREAD_SUFFIXES) else name
    if HISTORY_FILE.fullmatch(stem) or (not dirs and ROOT_HISTORY_FILE.fullmatch(stem)):
        return f"a changelog by its name, {name}"
    hit = next((d for d in dirs if d.lower() in HISTORY_DIRS), None)
    if hit is None and _versioned_notes([*dirs, name]):
        return f"a version's notes, under a {VERSIONED_DIR}/ directory"
    return f"under {'an' if hit[0] in 'aeiou' else 'a'} {hit}/ directory" if hit else None


def history(path: str) -> bool:
    """Whether `path` is a history document by the built-in rules; see `history_rule`."""
    return history_rule(path) is not None


Kind = Literal["doc", "history", "ignored", "third-party", "not-doc"]
LEFT_OUT: tuple[Kind, ...] = ("history", "ignored", "third-party")


@dataclass(frozen=True)
class Verdict:
    kind: Kind
    rule: str   # why, fit to print: the attribute or built-in rule that decided


def place(path: str, attrs: dict[str, str] | None = None) -> Verdict:
    """How a run treats `path` before any selector: an attribute that is set or unset
    decides; otherwise the built-in rules do."""
    a = attrs or NO_ATTRS
    if not is_doc(path):
        return Verdict("not-doc", "not Markdown, MDX or reStructuredText")
    if a.get("gage-ignore") == "set":
        return Verdict("ignored", "the gage-ignore attribute is set")
    if a.get("gage-ignore") != "unset" and a.get("gage-history") != "set" and _locket_out(path):
        return Verdict("ignored", "Locket: outside the store's corpus (`locket roles`); -gage-ignore reads it")
    if a.get("gage-ignore") != "unset" and third_party(path):
        return Verdict("third-party", "built-in: a vendored directory; -gage-ignore reads it")
    if a.get("gage-history") == "set":
        return Verdict("history", "the gage-history attribute is set")
    if a.get("gage-history") != "unset" and path in _LOCKET_LEDGERS:
        return Verdict("history", "Locket: a ledger, which appends dated entries; -gage-history reads it")
    if a.get("gage-history") != "unset" and history(path):
        return Verdict("history", f"built-in: {history_rule(path)}; -gage-history reads it")
    if third_party(path):
        return Verdict("doc", "read: -gage-ignore overrides the built-in vendored rule")
    if history(path):
        return Verdict("doc", "read: -gage-history overrides the built-in history rule")
    return Verdict("doc", "read")


def _versioned_notes(parts: list[str]) -> bool:
    """Whether a path's `releases/` directory holds it under a version's name."""
    return any(d.lower() == VERSIONED_DIR and VERSION_NAME.match(parts[i + 1]) for i, d in enumerate(parts[:-1]))


def probe(root: str) -> str:
    """The path asked about for a directory given on the command line: a doc inside it. In
    a `releases/` directory the doc is named for a version, so naming the directory reads
    its notes and `gage scope` groups them under it."""
    root = root.rstrip("/")
    return root + ("/0.md" if root.rsplit("/", 1)[-1].lower() == VERSIONED_DIR else "/x.md")


def attr_paths(tracked: list[str], scope: Scope) -> list[str]:
    """Every path whose attributes `select` needs: the docs, and each given path as a file
    and as a directory."""
    roots = [r for r in _roots(scope) if r != "."]
    return [p for p in tracked if is_doc(p)] + roots + [probe(r) for r in roots]


def builtin_rules() -> list[str]:
    """The built-in rules as .gitattributes lines to copy and negate. They approximate the
    rules: Gage matches ignoring case and only a version or locale after a changelog's name
    (`CHANGELOG-1.x`, not `CHANGELOG-guide`), and git patterns honour case."""
    hist = ["CHANGELOG*", "RELEASE-NOTES*", "RELEASE_NOTES*", "RELEASENOTES*",
            "/CHANGES*", "/HISTORY*", "/NEWS*", "/RELEASES*"] + [f"**/{d}/**" for d in sorted(HISTORY_DIRS)] + [
            f"**/{VERSIONED_DIR}/{v}[0-9]*{d}" for v in ("", "v") for d in ("", "/**")]
    third = [g for g in THIRD_PARTY_GLOBS if g.endswith("/**")]  # lockfiles hold no docs
    return [f"{p:<22} gage-history" for p in hist] + [f"{p:<22} gage-ignore" for p in third]


def docs(tracked: list[str], scope: Scope, attrs: dict[str, dict[str, str]] | None = None) -> list[str]:
    """The documentation files in scope, sorted. Without `attrs` no attribute applies; a
    run gets them from `audit.select`."""
    return select(tracked, scope, attrs or {})[0]


def history_left_out(tracked: list[str], scope: Scope, attrs: dict[str, dict[str, str]] | None = None) -> list[str]:
    """The history documents the scope would read with `history` set, sorted."""
    return select(tracked, scope, attrs or {})[1]


def _roots(scope: Scope) -> tuple[str, ...]:
    return tuple(p.removeprefix("./").rstrip("/") or "." for p in scope.paths)


def select(tracked: list[str], scope: Scope, attrs: dict[str, dict[str, str]]) -> tuple[list[str], list[str]]:
    """(docs, history docs left out). `fnmatchcase`'s `*` crosses `/`, so `i18n/**` and
    `i18n/*` both cover a whole tree. A doc that is history, ignored or third-party is read
    only under a path given inside its own kind (`vendor/x/`, `CHANGELOG.md`, an ignored
    directory) or, for history, with `history`."""
    out, left_out = [], []
    for path, why in left_out_by(tracked, scope, attrs).items():
        if why is None:
            out.append(path)
        elif why == "history":
            left_out.append(path)
    return sorted(out), sorted(left_out)


def left_out_by(paths: list[str], scope: Scope, attrs: dict[str, dict[str, str]]) -> dict[str, str | None]:
    """Each path with the first rule, in `select`'s order, that leaves it out of a run, or
    None when the run reads it: what an empty `--where` names as the cause."""
    roots = _roots(scope)
    named = {k: tuple(r for r in roots if r != "." and k in (place(r, attrs.get(r)).kind,
                                                              place(probe(r), attrs.get(probe(r))).kind))
             for k in LEFT_OUT}

    def why(path: str) -> str | None:
        v = place(path, attrs.get(path))
        if v.kind == "not-doc":
            return "not a doc"
        if roots and "." not in roots and not under(path, roots):
            return "outside the paths named"
        if v.kind in ("ignored", "third-party") and not under(path, named[v.kind]):
            return v.kind
        if scope.only and not any(fnmatchcase(path, g) for g in scope.only):
            return "--only"
        if any(fnmatchcase(path, g) for g in scope.exclude):
            return "--exclude"
        if v.kind == "history" and not scope.history and not under(path, named["history"]):
            return "history"
        return None
    return {p: why(p) for p in paths}


def unread(tracked: list[str], sel: Scope) -> list[str]:
    """Docs in a format Gage does not read that the run would otherwise have read: under its
    paths, matching --only and not --exclude, outside third-party code, and history only
    with --history. Attributes are not consulted, so a `gage-ignore` directory still counts."""
    roots = _roots(sel)
    out = []
    for t in tracked:
        near = _nearest(t, _OTHER_DIRS)
        other = near is not None and bool(_OTHER_DIRS[near]) and t.lower().endswith(_OTHER_DIRS[near])
        if not (t.lower().endswith(UNREAD_SUFFIXES) or other) or third_party(t):
            continue
        if roots and "." not in roots and not under(t, roots):
            continue
        if sel.only and not any(fnmatchcase(t, g) for g in sel.only):
            continue
        if any(fnmatchcase(t, g) for g in sel.exclude) or (history(t) and not sel.history):
            continue
        out.append(t)
    return out
