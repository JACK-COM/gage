"""What every `gage` command shares: the usage error, reading paths against the root, and
asking a person at the terminal."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import repo, scope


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
        raise UsageError(
            f"{p} is outside the repository at {root}; run Gage from inside the repository "
            "that holds it, or pass --root with that repository"
        )
    return full.relative_to(root).as_posix()


def unread_notes(paths: tuple[str, ...], tracked: list[str], root: Path) -> list[str]:
    """A note for each named path no tracked file is or lies under: Gage reads only what
    git tracks, so a new doc nobody staged would otherwise read as nothing, silently.
    `paths` are repository-relative, as `repo_paths` gives them."""
    unread = [p for p in paths if p != "." and not any(scope.under(t, (p,)) for t in tracked)]
    ignored = repo.ignored(root, unread) if unread else set()
    notes = []
    for p in unread:
        full = root / p
        if not full.exists():
            notes.append(f"gage: {p} does not exist")
        elif p in ignored:
            notes.append(f"gage: {p} is ignored by git, so it was not read")
        elif full.is_dir():
            notes.append(f"gage: {p} holds no tracked files, so nothing under it was read")
        else:
            notes.append(f"gage: {p} is not tracked by git, so it was not read; `git add` it to audit it")
    return notes


def confirm(prompt: str) -> bool:
    """Ask on stderr, so a --json run piped to a file keeps clean output; no answer is no."""
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return sys.stdin.readline().strip().lower() in ("y", "yes")
    except OSError:                     # readline returns "" at end of input; a dead fd 0 raises
        return False
