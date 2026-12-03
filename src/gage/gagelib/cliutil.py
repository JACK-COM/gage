"""What every `gage` command shares: the usage error, reading paths against the root,
reading `--where`, and asking a person at the terminal."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import audit, repo, scope, where


class UsageError(RuntimeError):
    """A command line Gage cannot act on; the message is fit to print."""


def repo_paths(a: argparse.Namespace, root: Path) -> list[str]:
    """The given paths, repository-relative. A relative path is read from `--root` when one
    is given, as `git -C` reads it, and from the current directory otherwise."""
    start = Path(a.root).resolve() if a.root else Path.cwd()
    return [repo_path(p, start, root) for p in a.paths]


def repo_path(p: str, start: Path, root: Path) -> str:
    full = (start / p).resolve()
    if not full.is_relative_to(root):
        raise UsageError(f"{p} is outside the repository at {root}")
    return full.relative_to(root).as_posix()


def confirm(prompt: str) -> bool:
    """Ask on stderr, so a --json run piped to a file keeps clean output; no answer is no."""
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return sys.stdin.readline().strip().lower() in ("y", "yes")
    except (EOFError, OSError):
        return False


def where_terms(a: argparse.Namespace) -> where.Terms:
    try:
        return where.terms(getattr(a, "where", []))
    except where.WhereError as e:
        raise UsageError(str(e)) from e


def judge_selection(root: Path, sel: scope.Scope, tracked: list[str], chosen: where.Selection,
                    allow_empty: bool, rev: str | None = repo.WORKTREE) -> None:
    """Refuse a `--where` that selects nothing and leaves nothing in doubt, saying why;
    `--allow-empty` turns the refusal into a notice. `tracked` and the text read are `rev`'s."""
    if chosen.docs or chosen.doubt:
        return
    texts = None if rev is None else repo.read_many(root, [t for t in tracked if scope.is_doc(t)], rev)

    def read(d: str) -> str | None:
        return audit.work_text(root, d) if texts is None else texts.get(d)
    hits = audit.left_out_matches(root, tracked, sel, chosen.docs + chosen.no_format, read, rev=rev)
    why = where.why_empty(chosen, hits)
    if not allow_empty:
        raise UsageError(f"{why}; --allow-empty passes an empty selection")
    print(f"gage: nothing selected, and --allow-empty passes it: {why}", file=sys.stderr)
