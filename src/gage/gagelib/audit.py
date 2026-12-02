"""`gage audit`: read the docs, gather what the repository says about their mentions,
classify. Each step is its own function so `check` can gather facts for a diff's mentions
and reuse the rest."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import mentions as mentions_mod
from . import repo, resolve, scope
from .model import Facts

# A name is live wherever the repository ships it, bundled libraries included, but only a
# change to its own code makes it drift: a vendor bump that drops a name a doc cites does
# not, in `audit` or in `check`. Paths are another matter: a vendored file was still a file.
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


def select(root: Path, tracked: list[str], sel: scope.Scope,
           rev: str | None = repo.WORKTREE) -> tuple[list[str], list[str]]:
    """(docs in scope, history docs left out), with the attributes in force at `rev`."""
    attrs = repo.attributes(root, scope.attr_paths(tracked, sel), scope.ATTRIBUTES, rev=rev)
    return scope.select(tracked, sel, attrs)


def plan(root: Path, sel: scope.Scope) -> tuple[list[str], list[str], list[str]]:
    """(tracked files, docs in scope, history docs left out): what a run would read,
    before it reads anything."""
    tracked = repo.tracked(root)
    return (tracked, *select(root, tracked, sel))


def read_docs(root: Path, docs: list[str], noisy: bool) -> tuple[list[mentions_mod.Mention], list[str], list[str]]:
    """(mentions, unreadable, skipped). A symlinked doc can point outside the repository,
    so it is skipped and named, never followed."""
    found: list[mentions_mod.Mention] = []
    unreadable, skipped = [], []
    for doc in docs:
        path = root / doc
        if path.is_symlink():
            skipped.append(doc)
            continue
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            unreadable.append(doc)
            continue
        found.extend(mentions_mod.extract(doc, text, noisy=noisy))
    return found, unreadable, skipped


def gather(root: Path, tracked: list[str], found: list[mentions_mod.Mention],
           rev: str | None = repo.WORKTREE, history_for: list[mentions_mod.Mention] | None = None) -> Facts:
    """Everything `resolve` needs about these mentions, from the code at `rev` and its
    history. History is read only for what the code lacks, and only for `history_for`
    when given (a check needs it for added lines alone), so its cost follows the drift."""
    want = resolve.words(found)
    present = repo.present(root, want, exclude=CODE_ONLY, rev=rev)
    in_code = repo.present(root, resolve.path_texts(found), exclude=CODE_ONLY, whole_word=False, rev=rev)
    subject = found if history_for is None else history_for
    removed = repo.removals(root, resolve.words(subject) - present, exclude=OWN_CODE, rev=rev)
    history = repo.path_changes(root, rev) if resolve.dead_paths(subject, tracked, in_code) else []
    # Names the code lacks, removed or never seen, may still be built at runtime from parts.
    never = resolve.words(subject) - present - set(removed)
    parts = [p for name in (*removed, *never) for p in resolve.splits(name)]
    forms = {form: pre for pre, _ in parts for form in resolve.literal_forms(pre)}
    seen = repo.present(root, forms, exclude=CODE_ONLY, whole_word=False, rev=rev)
    suffixes = repo.present(root, {rest for _, rest in parts}, exclude=CODE_ONLY, rev=rev)
    dead = [resolve.bare_path(m) for m in resolve.dead_paths(found, tracked, in_code)]
    return Facts(tracked, present, in_code, removed, history, {forms[f] for f in seen}, suffixes,
                 resolve.packages(tracked), repo.ignored(root, dead))


def run(root: Path, sel: scope.Scope, noisy: bool = False,
        planned: tuple[list[str], list[str], list[str]] | None = None) -> AuditResult:
    tracked, docs, left_out = planned or plan(root, sel)
    found, unreadable, skipped = read_docs(root, docs, noisy)
    findings = resolve.resolve(found, gather(root, tracked, found))
    return AuditResult(root, docs, found, findings, unreadable, skipped, left_out, scope.unread(tracked, sel))
