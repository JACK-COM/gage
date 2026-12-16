"""`gage audit`: read the docs, gather what the repository says about their mentions,
classify. Each step is its own function so `check` can gather facts for a diff's mentions
and reuse the rest."""
from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import NamedTuple

from . import mentions as mentions_mod
from . import frontmatter, locketroles, params, repo, resolve, scope, sphinx, structure, where
from . import history as history_mod
from . import labels as labels_mod
from . import suspects as suspects_mod
from .mentions import Mention
from .model import Change, Facts

# A name is live wherever the repository ships it, bundled libraries included, but only a
# change to its own code makes it drift: a vendor bump that drops a name a doc cites does
# not, in `audit` or in `check`. Paths are another matter: a vendored file was still a file.
_CONFIGURED: list[Path | None] = [None]  # the root the global scope rules were last set for
CODE_ONLY = scope.DOC_GLOBS  # what presence searches: everything but the docs
OWN_CODE = scope.NOT_CODE_GLOBS  # what removal history searches: no docs, no third-party files


@dataclass(frozen=True)
class AuditResult:
    root: Path
    docs: list[str]
    mentions: list[mentions_mod.Mention]
    findings: list[resolve.Finding]
    unreadable: list[str]
    skipped: list[str]
    history_left_out: list[str]
    unread_formats: list[str] = field(default_factory=list)  # docs in formats Gage does not read
    selection: where.Selection | None = None  # what `--where` chose, when given
    against: tuple[Path, ...] = ()  # repositories or plain directories the docs also resolve against
    reach: int | None = None  # commits a shallow clone holds; None when history is whole
    against_docs: dict[str, tuple[Path, ...]] = field(default_factory=dict)  # docs whose front matter names their own
    against_errors: list[str] = field(default_factory=list)      # front-matter values that name no repository
    structure: bool = True  # ast-grep read the code's structure: names only in comments are not live
    suspects: list[suspects_mod.Suspect] | None = None  # changed and cited, when asked for
    labels: labels_mod.Summary = field(default_factory=labels_mod.Summary)  # UI labels read, when declared
    refused: tuple[str, ...] = ()  # languages whose rules ast-grep refused, so their comments read as text


class Plan(NamedTuple):
    """What a run would read, before it reads anything."""
    tracked: list[str]
    docs: list[str]                       # in scope, narrowed by `--where` when given
    left_out: list[str]                   # history docs left out
    selection: where.Selection | None     # what `--where` chose, when given


def select(root: Path, tracked: list[str], sel: scope.Scope,
           rev: str | None = repo.WORKTREE) -> tuple[list[str], list[str]]:
    """(docs in scope, history docs left out), with the attributes in force at `rev`."""
    attrs = repo.attributes(root, scope.attr_paths(tracked, sel), scope.ATTRIBUTES, rev=rev)
    return scope.select(tracked, sel, attrs)


def plan(root: Path, sel: scope.Scope, quiet: bool = False) -> Plan:
    tracked = repo.tracked(root)
    configure(root, tracked, None, quiet=quiet)
    docs, left_out = select(root, tracked, sel)
    if not sel.where:
        return Plan(tracked, docs, left_out, None)
    chosen = where.narrow(docs, lambda d: work_text(root, d), sel.where)
    return Plan(tracked, chosen.docs, left_out, chosen)


def _load(path: Path) -> tuple[str | None, bool]:
    """(text, is a symlink). A symlink can point outside the repository, so it is never
    followed; text that is not UTF-8 is None."""
    if path.is_symlink():
        return None, True
    try:
        return path.read_text(encoding="utf-8-sig"), False
    except (OSError, UnicodeDecodeError):
        return None, False


def work_text(root: Path, doc: str) -> str | None:
    """A doc's text in the work tree, or None for a symlink or text that is not UTF-8."""
    return _load(root / doc)[0]


def left_out_matches(root: Path, tracked: list[str], sel: scope.Scope,
                     read: Callable[[str], str | None], rev: str | None = repo.WORKTREE) -> dict[str, int]:
    """The tracked docs `--where` would select, counted by the scope rule that left each out:
    for an empty selection, what tells "scope emptied it" from "no doc says so"."""
    hits = where.narrow([t for t in tracked if scope.is_doc(t)], read, sel.where).docs
    attrs = repo.attributes(root, scope.attr_paths(hits, sel), scope.ATTRIBUTES, rev=rev) if hits else {}
    out: dict[str, int] = {}
    for why in scope.left_out_by(hits, sel, attrs).values():
        if why is not None:
            out[why] = out.get(why, 0) + 1
    return out


def read_docs(root: Path, docs: list[str], noisy: bool) -> tuple[list[mentions_mod.Mention], list[str], list[str]]:
    """(mentions, unreadable, skipped). A symlinked doc can point outside the repository,
    so it is skipped and named, never followed."""
    found: list[mentions_mod.Mention] = []
    unreadable, skipped = [], []
    for doc in docs:
        text, link = _load(root / doc)
        if link:
            skipped.append(doc)
            continue
        if text is None:
            unreadable.append(doc)
            continue
        found.extend(mentions_mod.extract(doc, text, noisy=noisy))
    return found, unreadable, skipped


def stems(tracked: list[str]) -> set[str]:
    """The module names tracked code files give: each code file's stem and the directories
    holding one (`turtledemo`, `sorting_animate` from `turtledemo/sorting_animate.py`)."""
    out: set[str] = set()
    for t in tracked:
        parts = t.split("/")
        stem, _, ext = parts[-1].rpartition(".")
        if stem and ext in resolve.CODE_EXTS and not scope.is_doc(t):
            out.update(parts[:-1])
            out.add(stem)
    return out


def gather(root: Path, tracked: list[str], found: list[mentions_mod.Mention],
           rev: str | None = repo.WORKTREE, history_for: list[mentions_mod.Mention] | None = None,
           also: tuple[Nested, ...] = (), history_limit: int | None = None) -> Facts:
    """Everything `resolve` needs about these mentions, from the code at `rev` and its
    history. History is read only for what the code lacks, and only for `history_for`
    when given (a check needs it for added lines alone), so its cost follows the drift.
    A name the working tree of a repository in `also` holds is present: a workspace's docs
    describe its nested projects, whose code the workspace's history never held."""
    want = resolve.words(found)
    # A name held only in code comments is not live; it is drift only where the code held it
    # outside comments until its dating commit (`code_removals`), else a person checks it.
    present = repo.present(root, want, exclude=CODE_ONLY, rev=rev)
    commented = structure.comment_only(root, present, rev, CODE_ONLY)
    present -= commented
    for n in also:
        present |= repo.present(n.root, want - present, exclude=n.code_only)
    # A module can live only as a file or directory name (`turtledemo/sorting_animate.py`).
    # Only an uncalled name: `test()` is a function, whatever `test/` holds, and a word any
    # called mention holds gets no credit, since `present` is shared by every mention.
    called = resolve.words([m for m in found if m.text.endswith(")")])
    present |= (resolve.words([m for m in found if not m.text.endswith(")")]) - called) & stems(tracked)
    in_code = structure.present(root, resolve.path_texts(found), exclude=CODE_ONLY, whole_word=False, rev=rev)
    for n in also:
        in_code |= repo.present(n.root, resolve.path_texts(found) - in_code, exclude=n.code_only, whole_word=False)
    subject = found if history_for is None else history_for
    own = code_removals(root, history_mod.removals(root, resolve.words(subject) - present, exclude=OWN_CODE, rev=rev,
                                            limit=history_limit),
                        commented)
    removed = dict(own)
    theirs: list[tuple[Nested, dict[str, Change]]] = []
    for n in also:  # the commit is the other repository's own, so only its history may read it
        got = {k: n.mark(root, c) for k, c in
               history_mod.removals(n.root, resolve.words(subject) - present - set(removed), exclude=n.own_code,
                             limit=history_limit).items()}
        removed |= got
        theirs.append((n, got))
    history = []
    if resolve.dead_paths(subject, tracked, in_code):
        history = history_mod.path_changes(root, rev) + [(p, n.mark(root, c)) for n in also if n.outside
                                                  for p, c in history_mod.path_changes(n.root)]
    # Names the code lacks, removed or never seen, may still be built at runtime from parts.
    never = resolve.words(subject) - present - set(removed)
    dead = [resolve.bare_path(m) for m in resolve.dead_paths(found, tracked, in_code)]
    packages = resolve.packages(tracked)
    assembled = built(root, {*removed, *never}, rev, frozenset(never))
    for n in also:
        assembled |= built(n.root, {*removed, *never} - assembled, None, frozenset(never), n.code_only)
    odd = foreign(root, subject, own, packages)
    for n, got in theirs:
        odd |= foreign(n.root, subject, got, packages, n.code_only, n.own_code)
    return Facts(tracked, present, in_code, removed, history, assembled,
                 packages, repo.ignored(root, dead), odd, commented - set(removed))


def code_removals(root: Path, dated: dict[str, Change], commented: set[str]) -> dict[str, Change]:
    """`dated`, less each commented name the dating commit's parent held nowhere outside
    comments in a language the table reads: that removal took prose or markup out, never
    known code. A name held as code until that commit left the code there, and a comment
    still citing it is drift."""
    by_sha: dict[str, set[str]] = {}
    for w in commented & set(dated):
        by_sha.setdefault(dated[w].sha, set()).add(w)
    out = dict(dated)
    for sha, words in by_sha.items():
        try:
            before = structure.code_held(root, words, f"{sha}~1", CODE_ONLY)
        except repo.RepoError:  # a root commit: nothing before it held anything
            before = set()
        for w in words - before:
            del out[w]
    return out


def built(root: Path, names: set[str], rev: str | None, never: frozenset[str] = frozenset(),
          code_only: tuple[str, ...] | None = None) -> set[str]:
    """Which of `names` a template in the code at `rev` can produce from a word the code
    holds, or, for the `never` names no commit ever held whole, which split into literals a
    library joins with `_`. A removed name was once a literal, so two quoted pieces that
    happen to exist (`"get"`, `"storage_class"`) say nothing about it."""
    prefixes = {pre for name in names for pre, _ in resolve.splits(name)}
    if not prefixes:
        return set()
    code_only = tuple(CODE_ONLY) if code_only is None else code_only
    shapes = resolve.templates(repo.matches(root, prefixes, rev, code_only), prefixes)
    needed = {w for name in names for w in resolve.fills(name, shapes)}
    words = repo.present(root, needed, exclude=code_only, rev=rev) if needed else set()
    out = {name for name in names if resolve.assemblable(name, shapes, words)}
    # Pieces a library joins with `_` (a metric's namespace, subsystem and name), each an
    # exact quoted literal: `"tempo"`, `"distributor"`, `"attributes_truncated_total"`.
    rest = {name: resolve.joins(name) for name in (names & never) - out}
    # The pieces must share a file: `"user"`, `"id"` and `"count"` as keys of unrelated
    # dicts are found somewhere in nearly any repository.
    quoted = {f"{q}{p}{q}" for js in rest.values() for j in js for p in j for q in "\"'"}
    where = repo.literal_files(root, quoted, rev, code_only) if quoted else {}
    files = {p: where.get(f'"{p}"', set()) | where.get(f"'{p}'", set()) for js in rest.values() for j in js for p in j}
    return out | {name for name, js in rest.items() if any(set.intersection(*(files[p] for p in j)) for j in js)}


@dataclass(frozen=True)
class Nested:
    """A repository nested in the audited one, or one the docs are audited against, with the
    globs its own Sphinx setup gives. Docs cite an `outside` repository's paths as its own
    (`src/app.py`), so its path history dates them; a nested one's paths carry its directory."""
    root: Path
    code_only: tuple[str, ...]
    own_code: tuple[str, ...]
    outside: bool = False

    def label(self, root: Path) -> str:
        """How a report names this repository: its directory under `root`, or its path."""
        return str(self.root) if self.outside else self.root.relative_to(root).as_posix()

    def mark(self, root: Path, c: Change) -> Change:
        """`c`, naming this repository as the one that holds its commit."""
        return replace(c, repo=self.label(root))


def nested(root: Path, dirs: tuple[str, ...]) -> tuple[Nested, ...]:
    """Each of `dirs` under `root` with its own presence and history globs. Leaves the
    scope configured for the last of them; the caller configures `root` again."""
    out = []
    for d in dirs:
        configure(root / d, repo.tracked(root / d), None, quiet=True)
        out.append(Nested(root / d, tuple(CODE_ONLY), tuple(OWN_CODE)))
    return tuple(out)


def configure(root: Path, tracked: list[str], rev: str | None, quiet: bool = False) -> None:
    """Read each Sphinx conf.py (from the work tree, or at `rev`, INDEX included) and set the run's doc
    suffixes from it, naming on stderr any whose `source_suffix` is computed."""
    _CONFIGURED[0] = root
    confs = sphinx.configs(tracked)
    if rev is None:
        texts = {c: t for c in confs if (t := _read_text(root / c)) is not None}
    else:
        texts = repo.read_many(root, confs, rev) if confs else {}
    rules = sphinx.rules(texts, scope.DOC_SUFFIXES)
    scope.configure(rules.rst, rules.other, tuple(rules.confs), rules.excludes)
    roles, locket_note = locketroles.roles(root)
    ledgers, left_out = scope.configure_locket(roles, tracked, leave_out=rev in (None, repo.INDEX))
    notes = [*rules.notes, *([locket_note] if locket_note else [])]
    if roles is not None and (ledgers or left_out):
        notes.append(f"Locket store: {ledgers} ledger{'s' * (ledgers != 1)} read as history, "
                     f"{left_out} doc{'s' * (left_out != 1)} outside its corpus left out (`gage scope` explains)")
    for note in [] if quiet else notes:
        print(f"gage: {note}", file=sys.stderr)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def foreign(root: Path, mentions: list[Mention], removed: dict[str, Change], packages: set[str],
            code_only: tuple[str, ...] | None = None, own_code: tuple[str, ...] | None = None) -> set[str]:
    """Dotted names under a module-like qualifier whose drifted segment the code held only in
    files no path of which names the qualifier, where the code imports the qualifier as a
    module: `httplib.IncompleteRead` after a vendored urllib3's IncompleteRead left. Which
    one the doc means is not decidable, so a person checks. A qualifier the code never
    imports (`client.send()`, a config section `query_frontend.search.x`) is the repository's
    own, so its drift stays certain."""
    code_only = tuple(CODE_ONLY) if code_only is None else code_only
    own_code = tuple(OWN_CODE) if own_code is None else own_code
    out: set[str] = set()
    for m in mentions:
        seg = next((s for s in m.segments if s in removed), None)
        qualifier = resolve.module_qualifier(m, seg, packages) if seg else None
        if qualifier and seg and m.text not in out:
            rev = f"{removed[seg].sha}~1"
            held = repo.holders(root, seg, rev, own_code)
            if held and not resolve.held_under(qualifier, held) and repo.imports(root, qualifier, rev, code_only):
                out.add(m.text)
    return out


AGAINST_KEY = "gage-against"


def against_target(given: Path, root: Path) -> Path:
    """A place docs may also resolve against: another repository, named by its top
    directory, or a plain directory no repository tracks, such as an installed package,
    whose names count as present and are never dated. ValueError says why `given` is
    neither."""
    given = given.expanduser().resolve()
    if not given.is_dir():
        raise ValueError("it is not a directory")
    try:
        top = repo.find_root(given)
    except repo.RepoError:
        return repo.plain_directory(given)
    if given != top and repo.ignored(top, [given.relative_to(top).as_posix()]):
        return repo.plain_directory(given)  # Homebrew's Cellar, inside a repository that ignores it
    repo.forget_plain(top)
    if top == root.resolve():
        raise ValueError("it is the repository being audited")
    if given != top:
        raise ValueError(f"it is inside the repository {top}; name its top directory")
    return top


def against_of(root: Path, docs: list[str]) -> tuple[dict[str, tuple[Path, ...]], list[str]]:
    """(each doc whose front matter names places to resolve against, under AGAINST_KEY;
    one line per value naming none). A relative path is read from the doc's directory, and
    `~` is the user's home."""
    out: dict[str, tuple[Path, ...]] = {}
    errors: list[str] = []
    for doc in docs:
        text = work_text(root, doc)
        values = frontmatter.parse(text).fields.get(AGAINST_KEY) if text is not None else None
        if not values:
            continue
        targets: list[Path] = []
        for value in values:
            path = Path(value).expanduser()
            try:
                targets.append(against_target(path if path.is_absolute() else (root / doc).parent / path, root))
            except ValueError as e:
                errors.append(f"{doc}: {AGAINST_KEY} names {value}: {e}")
        if targets:
            out[doc] = tuple(dict.fromkeys(targets))
    return out, errors


def run(root: Path, sel: scope.Scope, noisy: bool = False,
        planned: Plan | None = None,
        also: tuple[str, ...] = (), against: tuple[Path, ...] = (), comments: bool = True,
        suspects: bool = False) -> AuditResult:
    """The audit of `root`'s docs. Names and paths in the nested repositories `also`
    (directories relative to `root`) count as present, and so do those of the repository
    and plain directories `against`, a repository's history dating what it removed: for
    docs that describe code kept there.
    A doc whose front matter names its own repository under AGAINST_KEY resolves against
    that one instead."""
    structure.forget_refused()
    repo.forget_plain(root)
    tracked, docs, left_out, chosen = planned or plan(root, sel)
    found, unreadable, skipped = read_docs(root, docs, noisy)
    stale: list[resolve.Finding] = []
    if comments and structure.available():
        # A code comment is a doc the code carries: its backticked names resolve like a doc's,
        # and a docstring naming a parameter its function no longer takes has drifted.
        code = [p for p in structure.own_code(root) if sel.is_whole_repo() or scope.under(p, sel.paths)]
        code_texts = structure.texts(root, code, repo.WORKTREE)
        found += structure.mentions_in(code_texts)
        stale = [params.finding(s) for s in params.stale(code_texts)]
    found = [m for m in found if not m.constant]
    own, errors = against_of(root, docs)
    groups: dict[tuple[Path, ...], list[Mention]] = {}
    for m in found:
        groups.setdefault(own.get(m.doc, against), []).append(m)
    read = lambda paths: {p: t for p in paths if (t := work_text(root, p)) is not None}
    marked, label_findings, label_summary = labels_mod.check_labels(root, tracked, docs, read, repo.WORKTREE)
    findings: list[resolve.Finding] = list(stale) + label_findings
    for target, part in groups.items():
        findings += _resolve(root, tracked, part, also, target)
    # a code span a catalog holds is UI text, so it is no code name either way
    findings = [f for f in findings if f.mention.kind not in ("name", "path")
                or (f.mention.doc, f.mention.line, f.mention.text) not in label_summary.spans]
    flagged = {f.mention for f in findings}
    # Only mentions resolved against this repository: another one's names have no definition here.
    home = [m for m in found if m not in flagged and not own.get(m.doc, against)]
    suspected = suspects_mod.find(root, home) if suspects else None
    return AuditResult(root, docs, found + marked, findings, unreadable, skipped, left_out, scope.unread(tracked, sel),
                       chosen, against, repo.history_reach(root), own, errors, structure.available(), suspected,
                       label_summary, tuple(sorted(structure.refused())))


def _resolve(root: Path, tracked: list[str], found: list[Mention], also: tuple[str, ...],
             against: tuple[Path, ...]) -> list[resolve.Finding]:
    """Findings for `found`, resolved against `root`, the nested repositories `also`, and
    each place in `against`."""
    subs = nested(root, also)
    there: list[str] = []
    theirs: dict[Path, list[str]] = {}
    for target in against:
        theirs[target] = repo.tracked(target)
        there += theirs[target]
        configure(target, theirs[target], None, quiet=True)
        subs += (Nested(target, tuple(CODE_ONLY), tuple(OWN_CODE), outside=True),)
    if subs or _CONFIGURED[0] != root:
        # The scope's Sphinx and Locket rules are global: another repository's plan may have set them.
        configure(root, tracked, None, quiet=True)
    # A doc path into a nested repository (`api/app/main.py`) resolves against its files.
    reach = tracked + [d + t for d in also for t in repo.tracked(root / d)] + there
    findings = cites_its_change([root, *(n.root for n in subs)], resolve.resolve(found, gather(root, reach, found, also=subs)))
    for target, files in theirs.items():
        if not repo.is_plain(target):
            findings += shadowed(found, tracked, files, target)
    return findings


def cites_its_change(roots: list[Path], findings: list[resolve.Finding]) -> list[resolve.Finding]:
    """Findings whose doc paragraph cites an issue number the dating commit's subject names,
    marked noted: the doc points at the change that removed the name, so it cites it on
    purpose, and a person checks it rather than a gate blocking on it. Numbers match bare, so
    a doc citing another tracker's `#100` beside a name a commit `(#100)` removed is noted too."""
    shas = {f.change.sha for f in findings if f.change and f.mention.issues}
    if not shas:
        return findings
    subject: dict[str, str] = {}
    for r in roots:
        subject |= repo.subjects(r, shas - set(subject))
    out = []
    for f in findings:
        if f.change and f.mention.issues & mentions_mod.issue_numbers(subject.get(f.change.sha, "")):
            f = replace(f, mention=replace(f.mention, noted=True))
        out.append(f)
    return out


def shadowed(found: list[Mention], tracked: list[str], there: list[str], against: Path) -> list[resolve.Finding]:
    """Cited paths this repository holds that the repository audited against deleted or
    renamed. A path both hold reads as this one's, so the doc may mean the other's, gone:
    a person decides, with the other repository's commit beside the citation."""
    mine, theirs = set(tracked), set(there)
    mine_dirs, their_dirs = resolve.dirs_of(mine), resolve.dirs_of(theirs)
    cands = [m for m in found if m.kind == "path" and resolve.path_live(m, mine, mine_dirs, set())
             and not resolve.path_live(m, theirs, their_dirs, set())]
    if not cands:
        return []
    gone: dict[str, Change] = {}
    for old, c in history_mod.path_changes(against):   # newest first, so the latest change wins
        gone.setdefault(old, replace(c, repo=str(against)))
    out = []
    for m in cands:
        p = resolve.bare_path(m)
        hit = gone.get(p) or next((c for old, c in gone.items() if old.startswith(p + "/")), None)
        if hit is not None:
            out.append(resolve.Finding(m, "shadowed-path", p, hit))
    return out


def nest(outer: AuditResult, inner: AuditResult, prefix: str) -> AuditResult:
    """`outer` with the audit of the nested repository at `prefix` added, every path in
    `inner` made relative to `outer`'s root."""
    def moved(m: Mention) -> Mention:
        return replace(m, doc=prefix + m.doc)

    def held(f: resolve.Finding) -> resolve.Finding:
        """`f` with its doc under `prefix`, and its commit named as the nested repository's."""
        c = f.change
        if c is not None and not (c.repo and Path(c.repo).is_absolute()):
            c = replace(c, repo=prefix + c.repo if c.repo else prefix.rstrip("/"))
        return replace(f, mention=moved(f.mention), change=c)
    return replace(
        outer,
        docs=outer.docs + [prefix + d for d in inner.docs],
        mentions=outer.mentions + [moved(m) for m in inner.mentions],
        findings=outer.findings + [held(f) for f in inner.findings],
        unreadable=outer.unreadable + [prefix + d for d in inner.unreadable],
        skipped=outer.skipped + [prefix + d for d in inner.skipped],
        history_left_out=outer.history_left_out + [prefix + d for d in inner.history_left_out],
        unread_formats=outer.unread_formats + [prefix + d for d in inner.unread_formats],
        against_docs=outer.against_docs | {prefix + d: p for d, p in inner.against_docs.items()},
        against_errors=outer.against_errors + [prefix + e for e in inner.against_errors],
        refused=tuple(sorted(set(outer.refused) | set(inner.refused))),
    )
