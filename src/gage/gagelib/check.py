"""`gage check`: the drift a change introduces, and nothing older. The change runs from
`base` (a commit) to `head` (the index for staged work, or a commit). Every doc in scope
is read at `head`, since a code change can make an untouched doc false.

A finding blocks when the change itself took the thing away (present at `base`, gone at
`head`), or when a doc line the change adds cites something already drifted. Drift that
was already there at `base` is the audit's business, so `base` is the ratchet and no
baseline file is kept. A doc line the change adds that names something never in the
repository warns: it is a typo or another system's name, and only a person can tell. So do
a removal the doc line itself notes ("`X` is removed"), and a deletion a bare name such as
`values.yaml` may or may not mean."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import audit, history, params, repo, resolve, scope, structure, where
from . import mentions as mentions_mod


@dataclass(frozen=True)
class Flag:
    finding: resolve.Finding
    reason: str      # "removed-here", "cites-drift", "removed-maybe-built", "removed-noted", "removed-foreign",
                     # "removed-edited", "removed-unplaced",
                     # "ambiguous-path" or "added-unknown"

    @property
    def blocking(self) -> bool:
        return self.reason in ("removed-here", "cites-drift", "param-gone")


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
    narrowed: bool = False  # the change touched only docs, adding or editing them, so only they were read
    history_cut: int | None = None  # an added name went undated within this many newest commits
    structure: bool = True  # ast-grep was on PATH, so comments were checked and a name only they hold was not live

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
        lines = head_texts.get(d, "").splitlines()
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


def run(root: Path, base: str, head: str, sel: scope.Scope, also: tuple[str, ...] = (),
        comments: bool = True, full_history: bool = False) -> CheckResult:
    """The flags a change from `base` to `head` raises. Names and paths in the nested
    repositories `also` resolve against their working trees and date by their history;
    their own docs are not checked, since the change never touched them."""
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
    change = repo.changed(root, base, head)
    # A change that only adds or edits docs leaves every other doc as true as it was: names
    # resolve against code alone, and no path any doc cites went away. Only its docs are read.
    narrowed = bool(change) and all(scope.is_doc(p) and s in ("A", "M") for s, p in change)
    if narrowed:
        mine = {p for _, p in change}
        docs = [d for d in docs if d in mine]
    found: list[mentions_mod.Mention] = []
    for doc in docs:
        if doc in texts:
            found.extend(mentions_mod.extract(doc, texts[doc]))
    added = repo.added_lines(root, base, head, scope.DOC_GLOBS)
    if comments and structure.available() and not narrowed:
        # A code comment is a doc the code carries: its backticked names resolve like a doc's.
        code = [p for p in structure.own_code(root, head) if sel.is_whole_repo() or scope.under(p, sel.paths)]
        code_texts = repo.read_many(root, code, head)
        found += structure.mentions_in(code_texts)
        texts = {**texts, **code_texts}
        added |= repo.added_lines(root, base, head, structure.CODE_GLOBS)
    on_added_lines = [m for m in found if m.line in added.get(m.doc, set())]
    # A doc path into a nested repository (`api/app/main.py`) resolves against its files.
    reach = tracked + [d + t for d in also for t in repo.tracked(root / d)]
    limit = None if full_history else CHECK_HISTORY
    facts = audit.gather(root, reach, found, rev=head, history_for=on_added_lines, also=subs, history_limit=limit)
    findings = audit.cites_its_change([root, *(n.root for n in subs)], resolve.resolve(found, facts))
    left, unplaced, base_files = _introduced(findings, facts.present, root, base)
    findings = [replace(f, missing=left[f]) if f in left else f for f in findings]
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
    if comments and structure.available() and not narrowed:
        flags += _params_gone(root, base, code_texts, added)
    cut = None
    if limit is not None and any(fl.reason == "added-unknown" for fl in flags) and (
            history.longer_than(root, limit, head) or any(history.longer_than(n.root, limit) for n in subs)):
        cut = limit
    return CheckResult(root, base, head, docs, flags, left_out, scope.unread(tracked, sel), chosen, emptied,
                       structure=structure.available(), narrowed=narrowed, history_cut=cut)
