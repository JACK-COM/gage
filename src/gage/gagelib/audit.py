"""`gage audit`: scope, mentions, presence, history, resolve. The composition only; each
step is its own module, and `check` reuses every one of them."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import mentions as mentions_mod
from . import repo, resolve, scope


@dataclass(frozen=True)
class AuditResult:
    root: Path
    docs: list[str]
    mentions: list[mentions_mod.Mention]
    findings: list[resolve.Finding]
    unreadable: list[str]


def plan(root: Path, sel: scope.Scope) -> tuple[list[str], list[str]]:
    """(tracked files, docs in scope): what a run would read, before it reads anything."""
    tracked = repo.tracked(root)
    return tracked, scope.docs(tracked, sel)


def run(root: Path, sel: scope.Scope, noisy: bool = False) -> AuditResult:
    tracked, docs = plan(root, sel)
    found: list[mentions_mod.Mention] = []
    unreadable = []
    for doc in docs:
        try:
            text = (root / doc).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            unreadable.append(doc)
            continue
        found.extend(mentions_mod.extract(doc, text, noisy=noisy))
    code_only = scope.DOC_GLOBS
    want = resolve.words(found)
    present = repo.present(root, want, exclude=code_only)
    in_code = repo.present(root, resolve.path_texts(found), exclude=code_only, whole_word=False)
    # History is read only for what the code lacks today, so its cost follows the drift,
    # not the size of the docs.
    removed = repo.removals(root, want - present, exclude=code_only)
    paths_gone = [m for m in found if m.kind == "path"]
    history = repo.path_changes(root) if paths_gone else []
    parts = [p for name in removed for p in resolve.splits(name)]
    prefixes = repo.present(root, {pre for pre, _ in parts}, exclude=code_only, whole_word=False)
    suffixes = repo.present(root, {rest for _, rest in parts}, exclude=code_only)
    findings = resolve.resolve(found, tracked, present, in_code, removed, history, prefixes, suffixes)
    return AuditResult(root, docs, found, findings, unreadable)
