"""The git adapter: the only module that runs git. Everything else takes plain data, so
the engine runs on fixture repositories in tests."""
from __future__ import annotations

import re
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path


class RepoError(RuntimeError):
    """Git refused or is missing; the message is fit to print."""


def _git(root: Path | None, *args: str, ok: tuple[int, ...] = (0,)) -> bytes:
    cmd = ["git", *(["-C", str(root)] if root else []), *args]
    try:
        run = subprocess.run(cmd, capture_output=True)
    except FileNotFoundError as e:
        raise RepoError("git is not installed or not on PATH") from e
    if run.returncode not in ok:
        raise RepoError(run.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return run.stdout


def find_root(start: Path) -> Path:
    """The repository root above `start`, as `git rev-parse` finds it."""
    try:
        out = _git(start, "rev-parse", "--show-toplevel")
    except RepoError as e:
        raise RepoError(f"{start} is not inside a git repository") from e
    return Path(out.decode().strip())


def tracked(root: Path) -> list[str]:
    """Every tracked path, repository-relative with forward slashes. Untracked and
    ignored files are not part of the record, so they are never read."""
    out = _git(root, "ls-files", "-z")
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def present(root: Path, words: Iterable[str], exclude: Iterable[str], whole_word: bool = True) -> set[str]:
    """Which of `words` occur in any tracked text file outside the `exclude` globs, as
    whole words or (for paths) as plain text. One `git grep` pass whatever the number of
    words, so cost follows the size of the code, not the number of mentions."""
    words = sorted(set(words))
    if not words:
        return set()
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("\n".join(words) + "\n")
        patterns = f.name
    try:
        flags = ["-I", "-h", "-o", "-F", "-f", patterns] + (["-w"] if whole_word else [])
        out = _git(root, "grep", *flags, *_pathspec(exclude), ok=(0, 1))
    finally:
        Path(patterns).unlink(missing_ok=True)
    found = set(out.decode("utf-8", "replace").splitlines())
    return found & set(words)


def _pathspec(exclude: Iterable[str]) -> list[str]:
    return ["--", "."] + [f":(exclude,glob){g}" for g in exclude]


@dataclass(frozen=True)
class Change:
    sha: str
    date: str
    renamed_to: str | None = None


CHUNK = 150  # words per pickaxe regex; keeps the alternation well inside regex limits


def removals(root: Path, words: Iterable[str], exclude: Iterable[str]) -> dict[str, Change]:
    """For each word, the newest commit whose diff removed a line holding it, from code
    outside `exclude`. Called only for words the code no longer has, so that commit is
    when the word left the code. A word absent from the result was never in the code."""
    pending = sorted(set(words))
    found: dict[str, Change] = {}
    for i in range(0, len(pending), CHUNK):
        chunk = pending[i:i + CHUNK]
        alt = "|".join(re.escape(w) for w in chunk)
        out = _git(root, "log", "--format=%x00%H %cs", "-p", "--no-color", "-G", f"({alt})",
                   *_pathspec(exclude))
        rx = {w: re.compile(rf"(?<![A-Za-z0-9_]){re.escape(w)}(?![A-Za-z0-9_])") for w in chunk}
        sha = date = ""
        for line in out.decode("utf-8", "replace").splitlines():
            if line.startswith("\0"):
                sha, date = line[1:].split(" ", 1)
            elif line.startswith("-") and not line.startswith("---"):
                for w, r in rx.items():
                    if w not in found and r.search(line):
                        found[w] = Change(sha, date)
    return found


def path_changes(root: Path) -> list[tuple[str, Change]]:
    """Every deleted or renamed path in history, newest first: (old path, change)."""
    out = _git(root, "log", "--format=%x00%H %cs", "--diff-filter=DR", "--name-status", "-M")
    rows: list[tuple[str, Change]] = []
    sha = date = ""
    for line in out.decode("utf-8", "replace").splitlines():
        if line.startswith("\0"):
            sha, date = line[1:].split(" ", 1)
        elif line.startswith("D\t"):
            rows.append((line[2:], Change(sha, date)))
        elif line.startswith("R"):
            _, old, new = line.split("\t")
            rows.append((old, Change(sha, date, renamed_to=new)))
    return rows
