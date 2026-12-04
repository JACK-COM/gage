"""The removal walk: which commit took each name out of the code, and which deleted or
renamed each path. Git runs through `repo`'s runner, which scrubs the inherited
environment; `repo._stream` is called through the module so the walk-equivalence
mutants (tests/backtest/mutants.py) can rebind it."""
from __future__ import annotations

import os
import threading
from collections.abc import Iterable
from contextlib import closing
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from . import repo
from .model import Change


# The removal walk reads the newest SERIAL_FIRST commits alone, then splits what remains
# across this many git processes at most, never into slices under MIN_CHUNK commits,
# where a process's start-up outweighs its share.
MAX_WALKERS = 8
MIN_CHUNK = 2000
SERIAL_FIRST = 1000


def removals(root: Path, words: Iterable[str], exclude: Iterable[str], rev: str | None = repo.WORKTREE,
             limit: int | None = None) -> dict[str, Change]:
    """For each word, the newest commit whose diff removed a line holding it, from code
    outside `exclude` and the files .gitattributes marks vendored or generated. Called
    only for words the code no longer has, so that commit is
    when the word left the code. A word absent from the result was never in the code.

    One unfiltered pass over history, matched here. `git log -G` builds every diff anyway
    and then runs its POSIX regex on each: one 200-word alternation took six minutes over
    a history that streams whole in four seconds. Words are name segments, so a removed
    line's identifier tokens are compared against them directly.

    A data file deleted whole (repo.DATA_FILES) removes no name: docs often define vocabulary
    that only working files used, and deleting those files leaves the vocabulary standing.

    With `limit`, only the newest `limit` commits are read: a word never in the code would
    otherwise walk the whole history, which on a tree of hundreds of thousands of commits takes minutes."""
    start = repo._history_start(root, rev)
    if start is None or not words:
        return {}
    spec = repo._pathspec(exclude, own=True)
    claimed: dict[str, tuple[int, Change]] = {}
    lock, stop = threading.Lock(), threading.Event()
    # Most names left the code recently, so the newest SERIAL_FIRST commits are walked
    # alone first; listing the whole history to slice it costs CPython 96 seconds.
    first = SERIAL_FIRST if limit is None else min(SERIAL_FIRST, limit)
    seen = _walk(root, [*start, "-n", str(first)], spec, None, set(words), 0, claimed, lock, stop)
    pending = set(words) - set(claimed)
    if pending and seen >= first and (limit is None or limit > first):
        cap = [] if limit is None else ["-n", str(limit)]
        commits = repo._git(root, "rev-list", *cap, *start, *spec).decode().split()[first:]
        if commits:  # `git log --no-walk --stdin` given nothing walks HEAD instead
            _walk_slices(root, spec, commits, pending, claimed, lock, stop)
    return _mark_vendored(root, {w: change for w, (_, change) in claimed.items()})


def longer_than(root: Path, n: int, rev: str | None = repo.WORKTREE) -> bool:
    """Whether the history up to `rev` holds more than `n` commits."""
    start = repo._history_start(root, rev)
    if start is None:
        return False
    return len(repo._git(root, "rev-list", "-n", str(n + 1), *start).split()) > n


def _mark_vendored(root: Path, dated: dict[str, Change]) -> dict[str, Change]:
    """`dated`, each change marked vendored where its commit also added the word in a file
    .gitattributes marks vendored or generated: the name moved into bundled code there,
    which the walk cannot see, since it reads only the repository's own files."""
    by_sha: dict[str, set[str]] = {}
    for w, c in dated.items():
        by_sha.setdefault(c.sha, set()).add(w)
    out = dict(dated)
    for sha, words in by_sha.items():
        raw = repo._git(root, "show", "--format=", "-U0", "--no-color", "--no-ext-diff", "--no-textconv", sha,
                   "--", *(f":(attr:{a})" for a in repo._NOT_OWN_ATTRS), ok=(0, 1))
        added = {w for line in repo.lines(raw)
                 if line.startswith("+") and not line.startswith("+++") for w in repo.WORD.findall(line)}
        for w in words & added:
            out[w] = replace(out[w], vendored=True)
    return out


def _walk_slices(root: Path, spec: list[str], commits: list[str], words: set[str],
                 claimed: dict[str, tuple[int, Change]], lock: threading.Lock, stop: threading.Event) -> None:
    """Walk `commits` in contiguous slices of git's own order, one git process each: a
    word's answer is the newest slice that removed it, so the result is the serial walk's.
    One slice's failure, or an interrupt, stops the rest."""
    chunks = max(1, min(os.cpu_count() or 1, MAX_WALKERS, len(commits) // MIN_CHUNK))
    size = -(-len(commits) // chunks)
    errors: list[BaseException] = []

    def run(k: int) -> None:
        try:
            _walk(root, ["--no-walk=unsorted", "--stdin"], spec, "\n".join(commits[k * size:(k + 1) * size]) + "\n",
                  words, k + 1, claimed, lock, stop)
        except BaseException as e:  # re-raised below, on the caller's thread
            errors.append(e)
            stop.set()

    threads = [threading.Thread(target=run, args=(k,), daemon=True) for k in range(chunks)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        stop.set()  # an interrupt during join leaves no walk running
    if errors:
        raise errors[0]


def _walk(root: Path, revs: list[str], spec: list[str], stdin: str | None, words: set[str], k: int,
          claimed: dict[str, tuple[int, Change]], lock: threading.Lock, stop: threading.Event) -> int:
    """One slice's walk, numbered `k` (lower is newer): each of `words` dated to the newest
    commit here whose diff removed a line holding it, recorded in `claimed` unless a newer
    slice holds it. Stops when every word is dated here or newer, or at `stop`. Returns
    the number of commits read."""
    pending = set(words)
    sha = date = ""
    in_hunk = skip = False
    diff_line = ""
    seen = 0
    # -M stays: without it a data file renamed and edited in one commit reads as deleted
    # whole, and a key its edit dropped would never date. Measured cost: about 1% of the walk
    # on Tempo, 15% at the head of CPython's history.
    # closing() stops git as soon as every word resolves, or the loop raises
    with closing(repo._stream(root, "log", *revs, "--format=%x00%H %cs", "-p", "-M", "-U0", "--no-color", "--no-textconv",
                         "--no-ext-diff", "--no-show-signature", *spec, stdin=stdin)) as lines:
        for line in lines:
            if line.startswith("\0"):
                if stop.is_set():
                    break
                sha, date = line[1:].split(" ", 1)
                in_hunk = False
                seen += 1
                if seen % 256 == 0:
                    with lock:
                        pending = {w for w in pending if claimed.get(w, (k + 1,))[0] > k}
                    if not pending:
                        break
            elif line.startswith("diff --git"):
                in_hunk = skip = False
                diff_line = line
            elif not in_hunk and line.startswith("deleted file mode"):
                # the b/ path ends the header line; a deleted file's a/ and b/ are the same
                path = diff_line.removesuffix('"').lower()
                skip = path.endswith(repo.DATA_FILES) and not path.endswith(repo.CODE_DATA_NAMES)
            elif line.startswith("@@"):
                in_hunk = True
            elif in_hunk and not skip and line.startswith("-") and not repo.COMMENT_LINE.match(line, 1):
                hits = set(repo.WORD.findall(line)) & pending
                if hits:
                    with lock:
                        for w in hits:
                            if claimed.get(w, (k + 1,))[0] > k:
                                claimed[w] = (k, Change(sha, date))
                    pending -= hits
                    if not pending:
                        break
    return seen


def path_changes(root: Path, rev: str | None = repo.WORKTREE) -> list[tuple[str, Change]]:
    """Every deleted or renamed path in history, newest first: (old path, change). A
    vendored file was still a file of this repository, so every path counts. Read with
    -z, so a path holding a space, quote or non-ASCII letter arrives verbatim."""
    start = repo._history_start(root, rev)
    if start is None:
        return []
    return list(_path_changes(root, repo.resolve_rev(root, start[0])))


@lru_cache(maxsize=8)
def _path_changes(root: Path, head: str) -> tuple[tuple[str, Change], ...]:
    """`path_changes` up to the commit `head`, cached: the audit's path drift and the label
    walk's catalog paths both read it, and a commit's history never changes."""
    out = repo._git(root, "log", head, "--format=%x01%H %cs", "--diff-filter=DR", "--name-status", "-M", "-z")
    rows: list[tuple[str, Change]] = []
    sha = date = ""
    tokens = out.decode("utf-8", "replace").split("\0")
    i = 0
    while i < len(tokens):
        tok = tokens[i].lstrip("\n")
        if tok.startswith("\x01"):
            sha, date = tok[1:].split(" ", 1)
            i += 1
        elif tok.startswith("D") and i + 1 < len(tokens):
            rows.append((tokens[i + 1], Change(sha, date)))
            i += 2
        elif tok.startswith("R") and i + 2 < len(tokens):
            rows.append((tokens[i + 1], Change(sha, date, renamed_to=tokens[i + 2])))
            i += 3
        else:
            i += 1
    return tuple(rows)
