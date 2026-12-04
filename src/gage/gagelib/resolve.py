"""Mentions against the code and its history. Drift is something the code once had and no
longer has, so a mention resolves as live (the code has it now), drifted (the code had it,
and history says which commit removed, deleted or renamed it), or unknown (the code never
had it: another system's name, or a typo). Drift a person must confirm is set apart: a name
the code may still build at runtime, and a bare file name matching only a deep path. Pure:
the caller supplies every fact."""
from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable
from dataclasses import dataclass

from . import _languages
from .mentions import Mention
from .model import Change, Facts

DRIFTED = ("removed-name", "removed-path", "stale-param", "removed-label")
# A name a doc invents to stand for any name: metasyntactic (`foo`, `spam`), the reader's own
# (`your_func`, `MyModel`), or a numbered generic (`app1`, `date2`). Live in the code, it is
# live like any name; absent, it is the doc's example, and once in history it is shown for a
# person to check, since a test's `foo` leaving the code dates nothing the doc claimed.
# Narrow on purpose: a real name it matched (`get_bar`, `MySQLdb`, `db2`) would lose its block.
PLACEHOLDER_NAME = re.compile(
    r"[Ff]oo|bar|baz|qux|quux|spam|eggs|foobar|FooBar|xyzzy"
    r"|(?:your|my|example|foo)_\w+"
    r"|(?:My|Your)[A-Z][a-z]\w*"
    r"|(?:app|model|field|date|user|item|value|obj|arg|param|name|key|table|file|func|thing|var|col|row"
    r"|node|server|host|form|view|page|task|event|method|project)[1-9]")


@dataclass(frozen=True)
class Finding:
    mention: Mention
    kind: str              # "removed-name", "removed-path", "generated-name", "foreign-name", "ambiguous-path",
                           # "vendored-name", "commented-name", "stale-param" (which params adds),
                           # "placeholder-name", or "shadowed-path" (which audit.shadowed adds),
                           # "unknown-name", "unknown-own", "unknown-built", "unknown-in-tree" or
                           # "unknown-path"
    missing: str           # the segment or path the code lacks
    change: Change | None = None
    function: str | None = None  # a stale parameter's function or class

    @property
    def certain(self) -> bool:
        """Decidable drift from a marked mention outside a removal note; the only kind
        `check` may block on."""
        return self.kind in DRIFTED and not (self.mention.noisy or self.mention.noted)

    @property
    def noted(self) -> bool:
        """Drift a removal note cites on purpose ("`X` is removed"): a person checks it."""
        return self.kind in DRIFTED and self.mention.noted and not self.mention.noisy


def module_qualifier(m: Mention, segment: str, packages: set[str]) -> str | None:
    """The qualifier of a dotted name whose `segment` left the code, when the qualifier could
    be another project's module: all lowercase and not this repository's own package
    (`httplib` in `httplib.IncompleteRead`). The qualifier itself may be what left: code
    that dropped its `import http.client as httplib` took another project's module name,
    never the doc's. None for an unqualified name, a class or object qualifier
    (`RetryPolicy.max_retries`) or the repository's own package."""
    segs = m.segments
    if len(segs) < 2 or segment not in segs or segs[0] in packages or not segs[0].islower():
        return None
    return segs[0]


def held_under(qualifier: str, paths: Iterable[str]) -> bool:
    """Whether a path names the qualifier as a directory or a file stem (`httplib.py`,
    `httplib/`): the evidence that a removed name was the qualifier's, not a namesake's."""
    q = qualifier.lower().replace("-", "_")
    return any(part.rsplit(".", 1)[0].replace("-", "_") == q for p in paths for part in p.lower().split("/"))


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


# A placeholder a template fills: printf (`%s`, `%(x)s`), format and f-string (`{x}`),
# JavaScript template (`${x}`) and shell (`$x`).
PLACEHOLDER = (r"(?:%(?:\(\w*\))?[-#0 +]*\d*(?:\.\d+)?[a-zA-Z]|\{(?:[^{}\"'\n]|\[[\"'][^\"'\n]*[\"']\])*\}"
               r"|\$\{[^}\n]*\}|\$\w+)")


def template_pattern(prefixes: Iterable[str]) -> str:
    """A PCRE matching each way code builds a name from one of `prefixes`: the prefix
    straight before a placeholder, with any fixed tail and the closing quote
    (`get_%s_permissions"`), or a quoted prefix joined with `+` (`"tool_" + verb`). A bare
    `"get_"` in a comparison builds nothing, and neither does `_get_%s`."""
    alt = "|".join(re.escape(p) for p in sorted(prefixes, key=len, reverse=True))
    return (rf"(?<!\w)(?:{alt}){PLACEHOLDER}\w*(?:(?:[.\-/:]|{PLACEHOLDER})[^\s\"'`()\[\],;]*)?[\"'`]?"
            rf"|([\"'])(?:{alt})\1\s*\+")


def templates(matches: Iterable[str], prefixes: Iterable[str]) -> dict[str, set[str]]:
    """Each prefix's template tails from `template_pattern`'s matches: the fixed text after
    the placeholder (`_permissions`), "" where the placeholder ends the name, or "*" where
    the name runs on past what a match shows (a `+`, a second placeholder)."""
    ordered = sorted(prefixes, key=len, reverse=True)
    out: dict[str, set[str]] = {}
    for raw in matches:
        concat = raw[:1] in ("\"", "'")
        text = raw[1:] if concat else raw
        pre = next((p for p in ordered if text.startswith(p)), None)
        if pre is None:
            continue
        if concat:
            out.setdefault(pre, set()).add("*")
            continue
        rest = re.sub(rf"^{PLACEHOLDER}", "", text[len(pre):])
        closed = rest[-1:] != "" and rest[-1] in "\"'`"
        tail = rest[:-1] if closed else rest
        if re.match(rf"\w*{PLACEHOLDER}", tail):
            out.setdefault(pre, set()).add("*")  # a second placeholder (`get_%s_%s`): open
        elif re.fullmatch(r"\w*", tail):
            out.setdefault(pre, set()).add(tail if closed else "*")
        # else it runs on past the name (`report_%s.json`) and builds no name of this shape
    return out


def fills(name: str, built: dict[str, set[str]]) -> list[str]:
    """The words a template would have to fill to produce `name`: `user` for
    `get_user_permissions` from `get_%s_permissions"`."""
    out = []
    for pre, rest in splits(name):
        for tail in built.get(pre, ()):
            if tail == "*" or tail == "":
                out.append(rest)
            elif rest.endswith(tail) and len(rest) > len(tail):
                out.append(rest[:-len(tail)])
    return out


def joins(name: str) -> list[tuple[str, ...]]:
    """Ways `name` splits at underscores into two or three literals a library joins with
    `_`, as Prometheus joins a namespace, a subsystem and a name."""
    cuts = [i for i, c in enumerate(name) if c == "_" and 0 < i < len(name) - 1]
    out: list[tuple[str, ...]] = [(name[:i], name[i + 1:]) for i in cuts]
    out += [(name[:i], name[i + 1:j], name[j + 1:]) for i in cuts for j in cuts if j > i + 1]
    return out


def assemblable(name: str, built: dict[str, set[str]], words: set[str]) -> bool:
    """Whether a template in the code can produce `name` from a word the code holds."""
    return any(w in words for w in fills(name, built))


CONTAINERS = ("src", "lib", "packages", "crates", "pkg", "modules")
# Top-level directories that hold code but are never a package's public name.
NOT_PACKAGES = frozenset(["tests", "test", "testing", "docs", "doc", "scripts", "script", "examples", "example",
                          "bench", "benches", "benchmarks", "tools", "e2e", "fixtures", "ci", "build", "dist",
                          "bin", "playground", "samples", "sample", "demo", "demos", "hack", "internal"])
# Every extension the language table reads is code, so a row it gains is code here too.
CODE_EXTS = frozenset(["py", "pyi", "js", "mjs", "cjs", "jsx", "ts", "tsx", "vue", "rb", "go", "java", "kt",
                       "swift", "c", "h", "cc", "cpp", "hpp", "rs", "php", "cs", "scala", "ex", "exs", "dart",
                       "kts", "mts", "cts", "rake", *_languages.BY_EXT])


def packages(tracked: Iterable[str]) -> set[str]:
    """Names the repository's own code lives under: top-level directories holding code, and
    those one level inside a conventional container (`src/httpx`, `packages/vite`). A
    dotted name starting with one (`httpx.Mounts`) is this repository's API, never
    another system's."""
    out: set[str] = set()
    for t in tracked:
        parts = t.split("/")
        if len(parts) < 2 or parts[-1].rsplit(".", 1)[-1] not in CODE_EXTS:
            continue
        if parts[0] in CONTAINERS:
            if len(parts) > 2:
                out.add(parts[1])
        elif not parts[0].startswith("."):
            out.add(parts[0])
    names = {p.replace("-", "_") for p in out}
    return {p for p in names if p.isidentifier() and p not in NOT_PACKAGES}


def dirs_of(files: set[str]) -> set[str]:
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


def bare_path(m: Mention) -> str:
    """The repository-relative path a path mention names, without a trailing slash: its
    text, or for a path that climbs (`../key.json`), the path from its doc's directory."""
    raw, beside = _candidates(m)
    return (beside if raw.startswith("../") else raw).rstrip("/")


def path_live(m: Mention, files: set[str], dirs: set[str], in_code: set[str]) -> bool:
    cands = _candidates(m)
    if cands[0] in in_code:
        return True
    return any(_matches(f, cands) for f in files) or any(_matches(d, cands) for d in dirs)


def dead_paths(mentions: Iterable[Mention], tracked: list[str], in_code: set[str]) -> list[Mention]:
    files = set(tracked)
    dirs = dirs_of(files)
    return [m for m in mentions if m.kind == "path" and not path_live(m, files, dirs, in_code)]


def resolve(mentions: list[Mention], facts: Facts) -> list[Finding]:
    """Every mention that is not live, classified by what history says about it."""
    files = set(facts.tracked)
    dirs = dirs_of(files)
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
            elif ("/" in (here := bare_path(m)) and posixpath.dirname(here) in dirs
                  and here not in facts.ignored):
                # Never in history, but its directory is here: the classic broken link.
                out.append(Finding(m, "unknown-in-tree", m.text))
            else:
                out.append(Finding(m, "unknown-path", m.text))
            continue
        if m.local and m.segments[0] not in facts.present:
            continue  # the doc's own example defines it, and the code never had it
        gone = [s for s in m.segments if s not in facts.present]
        if not gone:
            continue
        drifted = next((s for s in gone if s in facts.removed), None)
        # An example (`MyModel.save`, `app1.views`), unless a real removed name drifted
        # inside it: `foo.real_gone()` is still drift.
        example = PLACEHOLDER_NAME.fullmatch(m.segments[0]) or all(PLACEHOLDER_NAME.fullmatch(s) for s in gone)
        real = next((s for s in gone if s in facts.removed and not PLACEHOLDER_NAME.fullmatch(s)), None)
        if real is None and (example or drifted):   # only a placeholder left the code
            if drifted:
                out.append(Finding(m, "placeholder-name", drifted, facts.removed[drifted]))
            continue
        drifted = real or drifted
        if drifted and facts.removed[drifted].vendored:
            # Moved into bundled code, which later dropped it: a vendor change, never drift.
            out.append(Finding(m, "vendored-name", drifted, facts.removed[drifted]))
        elif drifted and drifted in facts.built:
            out.append(Finding(m, "generated-name", drifted, facts.removed[drifted]))
        elif drifted and m.text in facts.foreign and not m.noted:
            out.append(Finding(m, "foreign-name", drifted, facts.removed[drifted]))
        elif drifted:
            out.append(Finding(m, "removed-name", drifted, facts.removed[drifted]))
        elif commented := next((s for s in gone if s in facts.commented), None):
            # Only code comments hold it, and no commit took it out of the code: a concept the
            # comments discuss, or a name gone before the history read.
            out.append(Finding(m, "commented-name", commented))
        elif "." in m.text and m.text.split(".", 1)[0] in facts.packages:
            out.append(Finding(m, "unknown-own", gone[0]))
        elif gone[0] in facts.built:
            # Never a literal anywhere, but the code builds it from a prefix and a word
            # that remain (a metric from a namespace and a name): probably live.
            out.append(Finding(m, "unknown-built", gone[0]))
        else:
            out.append(Finding(m, "unknown-name", gone[0]))
    return out
