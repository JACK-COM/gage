"""`gage check`: the drift a change introduces, and nothing older. The change runs from
`base` (a commit) to `head` (the index for staged work, or a commit). Every doc in scope
is read at `head`, since a code change can make an untouched doc false.

A finding blocks when the change itself took the thing away (present at `base`, gone at
`head`), or when a doc line the change adds cites something already drifted. Drift that
was already there at `base` is the audit's business, so `base` is the ratchet and no
baseline file is kept. A doc line the change adds that names something never in the
repository warns: it is a typo or another system's name, and only a person can tell. So do
a removal the doc line itself notes ("`X` is removed"), and a deletion a bare name such as
`values.yaml` may or may not mean. An all-capitals name (`SYNC_TIMEOUT`) is judged only
when the change removes it, and then warns: an environment variable the code stops naming
(`HTTP_PROXY`) may be one a library or the system still reads."""
from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import audit, history, labels, params, repo, resolve, scope, structure, where
from . import mentions as mentions_mod


@dataclass(frozen=True)
class Flag:
    finding: resolve.Finding
    reason: str      # "removed-here", "cites-drift", "removed-maybe-built", "removed-noted", "removed-foreign",
                     # "removed-edited", "removed-constant", "removed-unplaced",
                     # "ambiguous-path", "added-unknown", "added-unwindowed" or "added-shallow"

    @property
    def blocking(self) -> bool:
        return self.reason in ("removed-here", "cites-drift", "param-gone", "label-gone")


@dataclass(frozen=True)
class CheckResult:
    root: Path
    base: str
    head: str
    docs: list[str]
    flags: list[Flag]
    history_left_out: list[str]
    # Docs in formats Gage does not read: a code change can drift any of them.
    unread_formats: list[str] = field(default_factory=list)
    selection: where.Selection | None = None  # what `--where` chose, on either side of the change
    emptied: bool = False  # `--where` matched docs at the base and none at the head
    narrowed: bool = False  # only the docs the change touches or that cite what it removed were read
    considered: int = 0     # the docs in scope before that narrowing
    labels: labels.Summary = field(default_factory=labels.Summary)  # UI labels read, when declared
    history_cut: int | None = None  # an added name went undated within this many newest commits
    shallow: int | None = None  # a shallow clone held this many commits that show removals, and an added name went undated
    structure: bool = True  # ast-grep was on PATH, so comments were checked and a name only they hold was not live
    refused: tuple[str, ...] = ()  # languages whose rules ast-grep refused, so their comments read as text

    @property
    def blocking(self) -> bool:
        """A drift flag that blocks, a doc `--where` could not judge, or a change that empties
        the selection: a gate never passes on what it could not see."""
        return (any(fl.blocking for fl in self.flags) or self.emptied
                or bool(self.selection and self.selection.doubt))


def _introduced(findings: list[resolve.Finding], present_head: set[str], root: Path,
                base: str) -> tuple[dict[resolve.Finding, str], set[resolve.Finding], set[str]]:
    """(taken, unplaced, base files): findings, each with the segment or path that left, for which the code at `base` still had a name segment,
    or the path, that is missing at the head of the change, so this change took it away;
    and of those paths, the bare names that matched only a path deep in the tree; and the
    files tracked at `base`."""
    gone = {f: [s for s in f.mention.segments if s not in present_head]
            for f in findings if f.mention.kind == "name"}
    paths = [f.mention for f in findings if f.mention.kind == "path"]
    # only the base's own code: a vendor bump that drops a cited name adds no drift
    present = structure.present(root, {s for segs in gone.values() for s in segs}, exclude=audit.OWN_CODE, rev=base,
                                own=True)
    in_code = structure.present(root, resolve.path_texts(paths), exclude=audit.CODE_ONLY, whole_word=False, rev=base)
    base_files = repo.tracked(root, base)
    dead_at_base = set(resolve.dead_paths(paths, base_files, in_code))
    # A name finding reports the segment this change took away, which need not be its first
    # missing one: `httplib.IncompleteRead` where only IncompleteRead was ever here.
    taken = {f: next((s for s in gone.get(f, []) if s in present), f.missing) for f in findings
             if (f.mention.kind == "name" and any(s in present for s in gone[f]))
             or (f.mention.kind == "path" and f.mention not in dead_at_base)}
    # A path history already places stays certain drift, whatever else shares its name.
    unplaced = {f for f in taken if f.mention.kind == "path" and f.kind != "removed-path"
                and not resolve.placed(f.mention, base_files)}
    return taken, unplaced, set(base_files)


def _maybe_built(findings: set[resolve.Finding], root: Path, head: str) -> set[resolve.Finding]:
    """Removed names the code at `head` may still build at runtime: a template that can
    produce the name from a word that remains. Tested here directly, since a staged removal is not in
    history yet and so never reaches `resolve`'s runtime test."""
    names = [f for f in findings if f.mention.kind == "name"]
    can = audit.built(root, {f.missing for f in names}, head)
    return {f for f in names if f.missing in can}


def _kept_on_rewrite(root: Path, base: str, base_files: set[str], candidates: list[resolve.Finding],
                     head_texts: dict[str, str]) -> set[resolve.Finding]:
    """Of `candidates` (removed names cited on lines this change touched), those whose
    line the change rewrote while keeping a citation the doc already made at the same path:
    a person read the line and kept the name, so it may be another system's on purpose.
    A citation counts as kept when one citation's name parts contain the other's
    (`useDebounce` and `watcher.useDebounce`, never `Other.backoff` and `Policy.backoff`).
    A re-wrapped or re-indented line is no rewrite, and a new or moved doc has no base."""
    docs = sorted({f.mention.doc for f in candidates} & base_files)
    if not docs:
        return set()
    texts = repo.read_many(root, docs, base)
    cited: dict[str, list[set[str]]] = {}
    in_code = structure.mentions_in({d: t for d, t in texts.items() if structure.language_of(d)})
    for d, t in texts.items():
        found = [m for m in in_code if m.doc == d] if structure.language_of(d) else mentions_mod.extract(d, t)
        cited[d] = [set(m.segments) for m in found if m.kind == "name"]
    flat = {d: " ".join(t.split()) for d, t in texts.items()}
    kept = set()
    for f in candidates:
        d, segs = f.mention.doc, set(f.mention.segments)
        if not any(segs <= c or c <= segs for c in cited.get(d, [])):
            continue
        lines = head_texts.get(d, "").split("\n")
        line = lines[f.mention.line - 1] if 0 < f.mention.line <= len(lines) else ""
        if " ".join(line.split()) in flat[d]:
            continue  # the words were already there; only the wrapping changed
        kept.add(f)
    return kept


def select_both(root: Path, base: str, head: str, sel: scope.Scope, docs: list[str],
                texts: dict[str, str]) -> tuple[where.Selection, where.Selection]:
    """(the selection to check, the base's own). `--where` reads the front matter on both sides
    of the change and checks their union, followed through renames, so editing a doc's front
    matter in the change that breaks it cannot take it past the gate. A doc in doubt on
    either side stays in doubt. The base's scope uses the head's Sphinx setup."""
    def reader(got: dict[str, str], rev: str) -> Callable[[str], str | None]:
        linked = repo.links(root, rev)   # a symlink reads as its target's name: never followed
        return lambda d: None if d in linked else got.get(d)
    at_head = where.narrow(docs, reader(texts, head), sel.where)
    base_tracked = repo.tracked(root, base)
    base_docs, _ = audit.select(root, base_tracked, sel, rev=base)
    at_base = where.narrow(base_docs, reader(repo.read_many(root, base_docs, base), base), sel.where)
    moved = repo.renamed(root, base, head)
    here = set(docs)
    chosen = set(at_head.docs) | {d for b in at_base.docs if (d := moved.get(b, b)) in here}
    judged = {d for d, _ in at_head.doubt}
    doubt = at_head.doubt + [(d, f"at the base: {w}") for b, w in at_base.doubt
                             if (d := moved.get(b, b)) in here and d not in judged and d not in chosen]
    return replace(at_head, docs=sorted(chosen), doubt=doubt), at_base


def _params_gone(root: Path, base: str, head_texts: dict[str, str], added: dict[str, set[int]]) -> list[Flag]:
    """A docstring naming a parameter its function no longer takes, where this change made
    it so: the parameter left, or the doc line naming it is new. One stale before the change
    is older drift, and stays quiet."""
    at_head = params.stale(head_texts)
    if not at_head:
        return []
    before = {s.key for s in params.stale(repo.read_many(root, sorted({s.path for s in at_head}), base))}
    return [Flag(params.finding(s), "param-gone") for s in at_head
            if s.key not in before or s.line in added.get(s.path, set())]


# A name on an added line that the code lacks is dated by history: drift if it was removed,
# which blocks, else another system's name or a typo, which warns. A name never in the code
# walks every commit to learn that, so a check reads this many of the newest by default.
CHECK_HISTORY = 20_000

# A change to one of these files changes what Gage reads or how a path resolves, so every
# doc is read.
SCOPE_FILES = frozenset({".gitattributes", ".gitignore", ".gitmodules", "conf.py", "locket.json"})
# Past this many removed identifiers (a vendored tree deleted), searching for them costs
# more than reading every doc.
MAX_REMOVED = 50_000
# The finding kinds a windowed walk can leave undated: names. Paths date from all of history.
WINDOWED = ("unknown-name", "unknown-own")
# Set to read every doc in scope, for the gate proving the narrowing loses nothing.
READ_ALL_ENV = "GAGE_CHECK_READ_ALL"


def could_go_false(root: Path, base: str, head: str, tracked: list[str]) -> set[str] | None:
    """The files a change from `base` to `head` can make false, or None for every one. A doc
    goes false only when it changes or when the code loses what it cites: a name, which
    resolves against code alone, or a path. So the reach is the files the change touches,
    the files at `head` that name an identifier its removed lines held and the code no
    longer has, those naming a path it deleted or a directory that went with it, or one
    its removed lines quoted that the code no longer does, and those quoting a label it
    took out of the interface."""
    if os.environ.get(READ_ALL_ENV):
        return None
    touched = {p for _, p in repo.changed(root, base, head)}
    gone_paths = repo.deleted_paths(root, base, head)
    if any(posixpath.basename(p) in SCOPE_FILES for p in touched | set(gone_paths)):
        return None
    removed = repo.removed_lines(root, base, head, audit.CODE_ONLY)
    words = {w for _, text in removed for w in repo.WORD.findall(text)}
    for p in gone_paths:  # a module can live only as a file or directory name
        words.update(repo.WORD.findall(p))
    if len(words) > MAX_REMOVED:
        return None
    live = repo.present(root, words, exclude=audit.CODE_ONLY, rev=head)
    live -= structure.comment_only(root, live, head, audit.CODE_ONLY)
    reach = set(touched)
    for files in repo.word_files(root, words - live, head, ()).values():
        reach |= files
    here, dirs = set(tracked), resolve.dirs_of(set(tracked))
    literals: set[str] = set()
    for p in gone_paths:
        if p in here:
            continue  # a file that changed type keeps its path
        literals |= {p, posixpath.basename(p)}
        d = posixpath.dirname(p)
        while d and d not in dirs:
            literals |= {d, posixpath.basename(d)}
            d = posixpath.dirname(d)
    # A path the code quotes is live while it does (a runtime file nobody tracks), so one a
    # removed line quoted that the code no longer holds goes false with no file deleted.
    quoted = quoted_paths(text for _, text in removed)
    if len(quoted) > MAX_REMOVED:
        return None
    literals |= quoted - structure.present(root, quoted, exclude=audit.CODE_ONLY, whole_word=False, rev=head)
    for files in repo.literal_files(root, literals, head, ()).values():
        reach |= files
    return reach | labels.exposed(root, base, head, removed, tracked)


_PATHISH = re.compile(r"[\w.@+~-]+(?:/[\w.@+~-]+)+/?|[\w@+~-][\w.@+~-]*\.[A-Za-z]\w*")


def quoted_paths(lines: Iterable[str]) -> set[str]:
    """Every path a doc could cite that `lines` hold as text: each path-shaped run and each
    stretch of its segments that reads as a path, as `config/app.yml` holds `app.yml`."""
    out: set[str] = set()
    for line in lines:
        for run in _PATHISH.findall(line):
            parts = run.strip("/").split("/")
            for i in range(len(parts)):
                for j in range(i + 1, len(parts) + 1):
                    sub = "/".join(parts[i:j])
                    if j < len(parts) or mentions_mod.classify(sub) == "path":
                        out.add(sub)
    return out


def _undated(flags: list[Flag], root: Path, head: str, subs: tuple[audit.Nested, ...],
             limit: int | None) -> tuple[list[Flag], int | None, int | None]:
    """Relabel an added-unknown flag the history could not date: a shallow clone's boundary
    or the history window may hide the removal. Returns the flags, the shallow boundary and the cut."""
    cut = None
    # A shallow clone shows no removal before its boundary, so an undated name may have left the
    # code earlier: never "never in this repository", and no window or --full-history reaches it.
    shallow = None
    if any(fl.reason == "added-unknown" and fl.finding.kind in WINDOWED for fl in flags):
        reaches = [r for r in (repo.history_reach(root, head), *(repo.history_reach(n.root) for n in subs))
                   if r is not None]
        if reaches:
            shallow = min(reaches)
            flags = [replace(fl, reason="added-shallow") if fl.reason == "added-unknown" and fl.finding.kind in WINDOWED
                     else fl for fl in flags]
    # A repository the cache answered read all of history, so the window never cut it.
    if limit is not None and any(fl.reason == "added-unknown" and fl.finding.kind in WINDOWED for fl in flags) and (
            (not history.read_whole(root) and history.longer_than(root, limit, head))
            or any(not history.read_whole(n.root) and history.longer_than(n.root, limit) for n in subs)):
        cut = limit
        # Undated only because the walk stopped at the window: never "never in this repository"
        flags = [replace(fl, reason="added-unwindowed") if fl.reason == "added-unknown" and fl.finding.kind in WINDOWED
                 else fl for fl in flags]
    return flags, shallow, cut


def run(root: Path, base: str, head: str, sel: scope.Scope, also: tuple[str, ...] = (),
        comments: bool = True, full_history: bool = False) -> CheckResult:
    """The flags a change from `base` to `head` raises. Names and paths in the nested
    repositories `also` resolve against their working trees and date by their history;
    their own docs are not checked, since the change never touched them."""
    structure.forget_refused()
    repo.forget_plain(root)
    tracked = repo.tracked(root, head)
    subs = audit.nested(root, also)   # leaves the scope configured for the last of them
    audit.configure(root, tracked, head)
    docs, left_out = audit.select(root, tracked, sel, rev=head)
    texts = repo.read_many(root, docs, head)
    chosen, emptied = None, False
    if sel.where:
        chosen, at_base = select_both(root, base, head, sel, docs, texts)
        docs = chosen.docs
        emptied = not docs and not chosen.doubt and bool(at_base.docs)
        if not docs:   # nothing to read: the caller judges the empty selection without the walk
            return CheckResult(root, base, head, [], [], left_out, scope.unread(tracked, sel), chosen, emptied,
                               structure=structure.available())
    considered = len(docs)
    exposed = could_go_false(root, base, head, tracked)
    narrowed = exposed is not None
    if exposed is not None:
        docs = [d for d in docs if d in exposed]
    found: list[mentions_mod.Mention] = []
    for doc in docs:
        if doc in texts:
            found.extend(mentions_mod.extract(doc, texts[doc]))
    added = repo.added_lines(root, base, head, scope.DOC_GLOBS)
    code_texts: dict[str, str] = {}
    read_code = comments and structure.available()
    if read_code:
        # A code comment is a doc the code carries: its backticked names resolve like a doc's.
        code = [p for p in structure.own_code(root, head) if (sel.is_whole_repo() or scope.under(p, sel.paths))
                and (exposed is None or p in exposed)]
        code_texts = repo.read_many(root, code, head)
        found += structure.mentions_in(code_texts)
        texts = {**texts, **code_texts}
        added |= repo.added_lines(root, base, head, structure.CODE_GLOBS)
    # A constant is judged only when this change removed it, which needs no history.
    on_added_lines = [m for m in found if m.line in added.get(m.doc, set()) and not m.constant]
    # A doc path into a nested repository (`api/app/main.py`) resolves against its files.
    reach = tracked + [d + t for d in also for t in repo.tracked(root / d)]
    limit = None if full_history else CHECK_HISTORY
    facts = audit.gather(root, reach, found, rev=head, history_for=on_added_lines, also=subs, history_limit=limit)
    findings = audit.cites_its_change([root, *(n.root for n in subs)], resolve.resolve(found, facts))
    left, unplaced, base_files = _introduced(findings, facts.present, root, base)
    findings = [replace(f, missing=left[f]) if f in left else f for f in findings if f in left or not f.mention.constant]
    introduced = {replace(f, missing=seg) for f, seg in left.items()}
    built = _maybe_built(introduced, root, head)
    foreign = {f for f in introduced if f.mention.kind == "name" and (q := resolve.module_qualifier(
        f.mention, f.missing, facts.packages)) and not resolve.held_under(
        q, repo.holders(root, f.missing, base, audit.OWN_CODE)) and repo.imports(root, q, base, tuple(audit.CODE_ONLY))}
    touched = [f for f in introduced if f.mention.kind == "name" and f.mention.line in added.get(f.mention.doc, set())]
    kept = _kept_on_rewrite(root, base, base_files, touched, texts)
    flags = []
    for f in findings:
        on_added = f.mention.line in added.get(f.mention.doc, set())
        if f in built:
            flags.append(Flag(f, "removed-maybe-built"))
        elif f in introduced and f.mention.noted:
            flags.append(Flag(f, "removed-noted"))
        elif f in foreign:
            flags.append(Flag(f, "removed-foreign"))
        elif f in kept:
            flags.append(Flag(f, "removed-edited"))
        elif f.mention.constant:  # the `findings` filter above kept only constants this change removed
            flags.append(Flag(f, "removed-constant"))
        elif f in unplaced:
            flags.append(Flag(f, "removed-unplaced"))
        elif f in introduced:
            flags.append(Flag(f, "removed-here"))
        elif on_added and f.kind == "ambiguous-path":
            flags.append(Flag(f, "ambiguous-path"))
        elif on_added and f.certain:
            flags.append(Flag(f, "cites-drift"))
        elif on_added and f.kind in ("unknown-name", "unknown-own", "unknown-in-tree", "unknown-path"):
            flags.append(Flag(f, "added-unknown"))
    if read_code:
        flags += _params_gone(root, base, code_texts, added)
    _, label_flags, label_summary = labels.in_change(root, base, head, docs, lambda ps: repo.read_many(root, ps, head),
                                                     added, limit)
    flags = [fl for fl in flags if (fl.finding.mention.doc, fl.finding.mention.line, fl.finding.mention.text)
             not in label_summary.spans or fl.finding.mention.kind not in ("name", "path")]
    flags += [Flag(f, reason) for f, reason in label_flags]
    flags, shallow, cut = _undated(flags, root, head, subs, limit)
    return CheckResult(root, base, head, docs, flags, left_out, scope.unread(tracked, sel), chosen, emptied,
                       structure=structure.available(), narrowed=narrowed, history_cut=cut, shallow=shallow,
                       considered=considered, labels=label_summary, refused=tuple(sorted(structure.refused())))
