"""The removal walk: which commit took each name out of the code, and which deleted or
renamed each path. Git runs through `repo`'s runner, which scrubs the inherited
environment; `repo._stream` is called through the module so the walk-equivalence
mutants (tests/backtest/mutants.py) can rebind it."""
from __future__ import annotations

import os
import sqlite3
import sys
import threading
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from collections.abc import Generator, Iterable, Iterator
from contextlib import closing
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from . import removalcache, repo
from .model import Change


# The removal walk reads history in chunks of CHUNK commits, newest first, with this many
# git processes at most taking the next chunk as each finishes: a name removed recently
# costs a chunk or two, and one never held costs the whole history over MAX_WALKERS.
MAX_WALKERS = 8
CHUNK = 2000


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
    words = set(words)
    _WHOLE.discard(root.resolve())
    start = repo._history_start(root, rev)
    if start is None or not words:
        return {}
    spec = _walk_spec(exclude)
    # Listed bare: a pathspec makes `rev-list` diff every commit's tree, which the walk does
    # again (46 seconds of 81 for Zulip's full walk). A commit outside the code shows no diff.
    if (where := removalcache.directory()) is not None:
        # A cache answers from all of history at a lookup's cost, so it takes no `limit`;
        # one that fails falls back to the walk below, window and all.
        try:
            dated = _cached(root, where, start, spec, repo._git(root, "rev-list", *start).decode().split(), words)
            _WHOLE.add(root.resolve())
            return _mark_vendored(root, dated)
        except (sqlite3.Error, OSError) as e:
            print(f"gage: the removal cache in {where} could not be used ({e}); walking history instead",
                  file=sys.stderr)
    cap = [] if limit is None else ["-n", str(limit)]
    commits = repo._git(root, "rev-list", *cap, *start).decode().split()
    claimed: dict[str, tuple[int, Change]] = {}
    _walk_chunks(root, spec, commits, set(words), claimed)
    return _mark_vendored(root, {w: change for w, (_, change) in claimed.items()})


def _cache_file(root: Path, where: Path, start: list[str]) -> Path:
    """The one cache file every walk of this repository shares, named for its root commit."""
    return where / f"{repo.root_commit(root, start)}.sqlite"


def prune(root: Path, where: Path, since: float) -> int:
    """Drop every walk of this repository's cache unused since `since`. `since` must precede
    a `fill` in this process, whose walks it then keeps; any later `since` drops them too."""
    start = repo._history_start(root, repo.WORKTREE)
    if start is None:
        return 0
    return removalcache.prune(_cache_file(root, where, start), since)


def fill(root: Path, where: Path, exclude: Iterable[str], rev: str | None = repo.WORKTREE) -> int:
    """Read every commit up to `rev` the removal cache in `where` lacks, for the walks
    `removals` and `path_changes` use, and return how many commits the cache holds for it. A cache
    that cannot be used raises: filling it is the whole point of the call."""
    start = repo._history_start(root, rev)
    if start is None:
        return 0
    commits = repo._git(root, "rev-list", *start).decode().split()
    _cached(root, where, start, _walk_spec(exclude), commits, set())
    _cached_paths(root, where, repo.resolve_rev(root, start[0]))
    return len(set(commits) - repo.shallow_boundary(root))


def _walk_spec(exclude: Iterable[str]) -> list[str]:
    """The removal walk's pathspec, part of its cache key: `removals` and `fill` read
    through this one, or `fill` warms a walk no run uses."""
    return repo._pathspec(exclude, own=True)


# The roots whose removals the cache answered in this process, from all of history: a
# caller's window did not apply to them.
_WHOLE: set[Path] = set()


def read_whole(root: Path) -> bool:
    """Whether the cache answered `root`'s removals in this run, from all of history."""
    return root.resolve() in _WHOLE


def _cached(root: Path, where: Path, start: list[str], spec: list[str], commits: list[str],
            words: set[str]) -> dict[str, Change]:
    """`removals` answered from the cache, which first reads the commits it lacks. A shallow
    clone's boundary commits are read but never stored, since their diffs read as all added."""
    walk = removalcache.key("\0".join(spec), "\0".join(_LOG), repo.walk_fingerprint(root),
                            "\0".join(repo.DATA_FILES), "\0".join(repo.CODE_DATA_NAMES), repo.COMMENT_LINE.pattern,
                            repo.WORD.pattern)
    store = removalcache.open_store(_cache_file(root, where, start), walk)
    try:
        boundary = repo.shallow_boundary(root)
        todo = [c for c in store.missing(commits) if c not in boundary]
        if len(todo) > CHUNK:
            print(f"gage: reading {len(todo):,} commits into the removal cache in {where}; "
                  "later runs read only new commits", file=sys.stderr)
        chunks = [todo[i:i + CHUNK] for i in range(0, len(todo), CHUNK)]
        workers = max(1, min(os.cpu_count() or 1, MAX_WALKERS))
        with ThreadPoolExecutor(workers) as pool:
            # at most two chunks a walker in flight, so a slow write never piles reads up in memory
            running: deque[tuple[list[str], Future[list[tuple[str, str, set[str]]]]]] = deque()
            for chunk in chunks:
                running.append((chunk, pool.submit(lambda c: list(record(root, spec, c)), chunk)))
                if len(running) >= 2 * workers:
                    done, read = running.popleft()
                    store.add(done, read.result())
            while running:
                done, read = running.popleft()
                store.add(done, read.result())
        return store.removals(words, [c for c in commits if c not in boundary])
    finally:
        store.close()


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


def _walk_chunks(root: Path, spec: list[str], commits: list[str], words: set[str],
                 claimed: dict[str, tuple[int, Change]]) -> None:
    """Walk `commits` in chunks of git's own order, newest first, each worker taking the next
    chunk as it finishes. A word's answer is the newest chunk that removed it, so the result
    is the serial walk's; a chunk older than every word's claim is never started. One
    chunk's failure, or an interrupt, stops the rest."""
    chunks = [commits[i:i + CHUNK] for i in range(0, len(commits), CHUNK)]
    lock, stop = threading.Lock(), threading.Event()
    taken = iter(range(len(chunks)))
    errors: list[BaseException] = []

    def run() -> None:
        try:
            while not stop.is_set():
                with lock:
                    k = next(taken, None)
                    # claims only move newer, so a chunk with nothing left has no successor with any
                    todo = set() if k is None else {w for w in words if claimed.get(w, (k + 1,))[0] > k}
                if not todo or k is None:
                    return
                _walk(root, ["--no-walk=unsorted", "--stdin"], spec, "\n".join(chunks[k]) + "\n",
                      todo, k, claimed, lock, stop)
        except BaseException as e:  # noqa: BLE001  re-raised below, on the caller's thread
            errors.append(e)
            stop.set()

    threads = [threading.Thread(target=run, daemon=True)
               for _ in range(max(1, min(os.cpu_count() or 1, MAX_WALKERS, len(chunks))))]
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
    """One chunk's walk, numbered `k` (lower is newer): each of `words` dated to the newest
    commit here whose diff removed a line holding it, recorded in `claimed` unless a newer
    chunk holds it. Stops when every word is dated here or newer, or at `stop`. Returns
    the number of commits read."""
    pending = set(words)
    seen = 0
    # closing() stops git as soon as every word resolves, or the loop raises
    with closing(_log(root, revs, spec, stdin)) as lines:
        for sha, date, removed in by_commit(lines):
            if stop.is_set():
                break
            seen += 1
            if seen % 256 == 0:
                with lock:
                    pending = {w for w in pending if claimed.get(w, (k + 1,))[0] > k}
                if not pending:
                    break
            if hits := removed & pending:
                with lock:
                    for w in hits:
                        if claimed.get(w, (k + 1,))[0] > k:
                            claimed[w] = (k, Change(sha, date))
                pending -= hits
                if not pending:
                    break
    return seen


# -M stays: without it a data file renamed and edited in one commit reads as deleted whole,
# and a key its edit dropped would never date. Measured cost: about 1% of the walk on Tempo,
# 15% at the head of CPython's history. The cache's key holds these, so a change here
# starts a new walk there.
_LOG = ("--format=%x00%H %cs", "-p", "-M", "-U0", "--no-color", "--no-textconv", "--no-ext-diff",
        "--no-show-signature")


def _log(root: Path, revs: list[str], spec: list[str], stdin: str | None = None) -> Generator[str, None, None]:
    return repo._stream(root, "log", *revs, *_LOG, *spec, stdin=stdin)


def by_commit(lines: Iterable[str]) -> Iterator[tuple[str, str, set[str]]]:
    """(sha, date, every word its removed lines hold) for each commit `_log` prints: the walk's
    one reading of a diff, which the cold walk and the cache's record both take. A comment
    line removes no name, and nor does a data file deleted whole (repo.DATA_FILES)."""
    sha: str | None = None
    date = ""
    words: set[str] = set()
    in_hunk = skip = False
    diff_line = ""
    for line in lines:
        if line.startswith("\0"):
            if sha is not None:
                yield sha, date, words
            sha, date = line[1:].split(" ", 1)
            words = set()
            in_hunk = False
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
            words.update(repo.WORD.findall(line))
    if sha is not None:
        yield sha, date, words


def record(root: Path, spec: list[str], commits: list[str]) -> Iterator[tuple[str, str, set[str]]]:
    """`by_commit` over `commits` in full, for the cache: a commit whose diff leaves the
    code untouched is not printed."""
    with closing(_log(root, ["--no-walk=unsorted", "--stdin"], spec, "\n".join(commits) + "\n")) as lines:
        yield from by_commit(lines)


def path_changes(root: Path, rev: str | None = repo.WORKTREE) -> list[tuple[str, Change]]:
    """Every deleted or renamed path in history, newest first: (old path, change). A
    vendored file was still a file of this repository, so every path counts. Read with
    -z, so a path holding a space, quote or non-ASCII letter arrives verbatim."""
    start = repo._history_start(root, rev)
    if start is None:
        return []
    head = repo.resolve_rev(root, start[0])
    if (where := removalcache.directory()) is not None:
        try:
            return _cached_paths(root, where, head)
        except (sqlite3.Error, OSError) as e:
            print(f"gage: the removal cache in {where} could not be used ({e}); walking history instead",
                  file=sys.stderr)
    return list(_path_changes(root, head))


@lru_cache(maxsize=8)
def _path_changes(root: Path, head: str) -> tuple[tuple[str, Change], ...]:
    """`path_changes` up to the commit `head`, cached: the audit's path drift and the label
    walk's catalog paths both read it, and a commit's history never changes."""
    return tuple(_parse_paths(repo._git(root, "log", head, *_PATH_LOG)))


# What one commit's path changes are read with, in the cold walk and the cache alike.
_PATH_LOG = ("--format=%x01%H %cs", "--diff-filter=DR", "--name-status", "-M", "-z")


def _parse_paths(out: bytes) -> list[tuple[str, Change]]:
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
    return rows


def _cached_paths(root: Path, where: Path, head: str) -> list[tuple[str, Change]]:
    """`path_changes` from the cache, which first reads the commits it lacks, in chunks. A
    shallow clone's boundary commits are read but never stored, as in `_cached`."""
    store = removalcache.open_store(_cache_file(root, where, [head]),
                                    removalcache.key("paths", "\0".join(_PATH_LOG), repo.walk_fingerprint(root)))
    try:
        boundary = repo.shallow_boundary(root)
        commits = [c for c in repo._git(root, "rev-list", head).decode().split() if c not in boundary]
        todo = store.missing(commits)
        for i in range(0, len(todo), CHUNK):
            chunk = todo[i:i + CHUNK]
            rows = _parse_paths(repo._git(root, "log", "--no-walk=unsorted", "--stdin", *_PATH_LOG,
                                          stdin="\n".join(chunk) + "\n"))
            store.add_paths(chunk, [(c.sha, c.date, old, c.renamed_to) for old, c in rows])
        return [(old, Change(sha, date, renamed_to=new)) for sha, date, old, new in store.paths(commits)]
    finally:
        store.close()
