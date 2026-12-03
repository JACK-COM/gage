"""What the commands that take `--where` share: reading the flags, and refusing a selection
that holds nothing with its cause."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import audit, repo, scope, where
from .cliutil import UsageError


def where_terms(a: argparse.Namespace) -> where.Terms:
    """The `--where` flags, refusing a malformed one and `--allow-empty` without them."""
    if getattr(a, "allow_empty", False) and not getattr(a, "where", []):
        raise UsageError("--allow-empty goes with --where")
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
    why = where.why_empty(chosen, audit.left_out_matches(root, tracked, sel, read, rev=rev))
    if not allow_empty:
        raise UsageError(f"{why}; --allow-empty passes an empty selection")
    print(f"gage: nothing selected, and --allow-empty passes it: {why}", file=sys.stderr)
