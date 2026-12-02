"""What every `gage` command shares: the usage error, reading paths against the root, and
asking a person at the terminal."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


class UsageError(RuntimeError):
    """A command line Gage cannot act on; the message is fit to print."""


def _repo_paths(a: argparse.Namespace, root: Path) -> list[str]:
    """The given paths, repository-relative. A relative path is read from `--root` when one
    is given, as `git -C` reads it, and from the current directory otherwise."""
    start = Path(a.root).resolve() if a.root else Path.cwd()
    return [_repo_path(p, start, root) for p in a.paths]


def _repo_path(p: str, start: Path, root: Path) -> str:
    full = (start / p).resolve()
    if not full.is_relative_to(root):
        raise UsageError(f"{p} is outside the repository at {root}")
    return full.relative_to(root).as_posix()


def _repo_glob(raw: str, start: Path, root: Path) -> str:
    """A glob as typed, made repository-relative by the directory it was typed from. It is
    never resolved, which would drop a trailing slash and fold `..`."""
    if raw.startswith("/") or ".." in raw.split("/"):
        raise UsageError(f"{raw}: write a glob relative to the repository, without `..` or a leading /")
    here = start.resolve().relative_to(root).as_posix() if start.resolve() != root else ""
    return f"{here}/{raw.removeprefix('./')}" if here else raw.removeprefix("./")


def _confirm(prompt: str) -> bool:
    """Ask on stderr, so a --json run piped to a file keeps clean output; no answer is no."""
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return sys.stdin.readline().strip().lower() in ("y", "yes")
    except (EOFError, OSError):
        return False
