"""The opt-in removal cache (`GAGE_CACHE`): what each commit's diff removed, kept per
repository in one SQLite file, so a walk reads only the commits it has not read before.

It stores facts about commits, never answers: a word's date is still the first commit in
the run's own walk order whose diff removed it, so a cached run and a cold walk agree by
construction, on a side branch or after a rebase as much as anywhere. A commit's removals
never change, so nothing here goes stale; a rewritten history only adds commits to read.
Runs no git: `history` reads the diffs and hands them in."""
from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import time
from array import array
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .model import Change

ENV = "GAGE_CACHE"
# What a stored row means. Bump it whenever `history.by_commit` reads a diff differently in
# a way its key's parts do not show (a rule in code rather than in a pattern, list or flag).
VERSION = "2"
# A walk no run has used for this long is deleted when the file is opened: an edit to an
# attribute the walk reads starts a new walk, and the old one would otherwise stay forever.
STALE_SECONDS = 30 * 86_400
_IN = 500  # parameters per IN (...) list, under SQLite's oldest limit of 999


def directory() -> Path | None:
    """Where caches live, or None when `GAGE_CACHE` is unset, empty or 0. `1` names the
    default, `${XDG_CACHE_HOME:-~/.cache}/gage`; anything else is the directory itself."""
    value = os.environ.get(ENV, "").strip()
    if value in ("", "0"):
        return None
    if value == "1":
        return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "gage"
    return Path(value).expanduser()


def key(*parts: str) -> str:
    """One walk's identity: the store's version and whatever decides what a diff yields."""
    return hashlib.sha256("\0".join((VERSION, sys.byteorder, str(array("I").itemsize), *parts)).encode()).hexdigest()


def open_store(path: Path, walk: str) -> Store:
    """The store at `path`, started again when the file is not a database Gage can read: it
    holds only what a walk can read again."""
    try:
        return Store(path, walk)
    except sqlite3.DatabaseError as e:
        print(f"gage: the removal cache {path} was unreadable ({e}); starting it again", file=sys.stderr)
        for p in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
            p.unlink(missing_ok=True)
        return Store(path, walk)


def _drop(db: sqlite3.Connection, before: float) -> int:
    """Delete every walk last used before `before`, and the commits only those walks read;
    return how many walks went."""
    old = [i for (i,) in db.execute("SELECT id FROM walks WHERE used < ?", (before,))]
    for i in old:
        for table in ("walked", "removed", "paths"):
            db.execute(f"DELETE FROM {table} WHERE walk = ?", (i,))
        db.execute("DELETE FROM walks WHERE id = ?", (i,))
    if old:
        db.execute("DELETE FROM commits WHERE id NOT IN (SELECT commit_id FROM walked)")
    db.commit()
    return len(old)


def _compact(db: sqlite3.Connection, path: Path) -> None:
    """Give deleted rows' space back: they only free pages inside the file, and a CI cache
    step moves the whole file. Best effort: it needs free disk about the file's size, and
    the rows it compacts are already gone."""
    try:
        db.execute("VACUUM")
    except sqlite3.Error as e:
        print(f"gage: the removal cache {path} could not be compacted ({e})", file=sys.stderr)


def prune(path: Path, since: float) -> int:
    """`_drop` at `since` on the file at `path`, then compact it: a walk an older scope,
    `.gitattributes` setting or Gage version left waits out STALE_SECONDS otherwise."""
    if not path.exists():
        return 0
    db = sqlite3.connect(path, timeout=120)
    try:
        dropped = _drop(db, since)
        if dropped:
            _compact(db, path)
        return dropped
    finally:
        db.close()


class Store:
    """One repository's cache file, for one walk `key`."""

    def __init__(self, path: Path, walk: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=120)
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS walks (id INTEGER PRIMARY KEY, key TEXT UNIQUE, used REAL);
                CREATE TABLE IF NOT EXISTS commits (id INTEGER PRIMARY KEY, sha TEXT UNIQUE, date TEXT);
                CREATE TABLE IF NOT EXISTS walked (walk INTEGER, commit_id INTEGER, PRIMARY KEY (walk, commit_id))
                    WITHOUT ROWID;
                -- one row per word per chunk read: appended, never rewritten
                CREATE TABLE IF NOT EXISTS removed (walk INTEGER, word TEXT, ids BLOB);
                CREATE INDEX IF NOT EXISTS removed_word ON removed (walk, word);
                CREATE TABLE IF NOT EXISTS paths (walk INTEGER, commit_id INTEGER, seq INTEGER, old TEXT, new TEXT,
                    PRIMARY KEY (walk, commit_id, seq)) WITHOUT ROWID;
            """)
            now = time.time()
            self.db.execute("INSERT INTO walks (key, used) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET used = ?",
                            (walk, now, now))
            self.key = walk
            self.walk = int(self.db.execute("SELECT id FROM walks WHERE key = ?", (walk,)).fetchone()[0])
            stale = _drop(self.db, now - STALE_SECONDS)
        except sqlite3.Error:
            self.db.close()
            raise
        if stale:
            _compact(self.db, path)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def _live(self, write: bool) -> Iterator[None]:
        """One transaction in which this walk still exists. `gage cache --prune` in another
        process may delete it, and rows written under its freed id, or a read finding none,
        would date words wrongly; so this raises, and the run walks history instead. The key is
        checked with the id because SQLite reuses a freed id for the next walk added."""
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            if self.db.execute("SELECT 1 FROM walks WHERE id = ? AND key = ?", (self.walk, self.key)).fetchone() is None:
                raise sqlite3.OperationalError("another run pruned this walk from the cache")
            yield
        except BaseException:
            self.db.rollback()
            raise
        self.db.commit()

    def missing(self, commits: list[str]) -> list[str]:
        """Of `commits`, those this walk has not read, in their order."""
        done = {sha for (sha,) in self.db.execute(
            "SELECT c.sha FROM walked w JOIN commits c ON c.id = w.commit_id WHERE w.walk = ?", (self.walk,))}
        return [c for c in commits if c not in done]

    def _ids(self, dated: dict[str, str]) -> dict[str, int]:
        """Each sha's commit id, adding the commits not yet held; a date fills a held blank."""
        self.db.executemany("INSERT INTO commits (sha, date) VALUES (?, ?) ON CONFLICT (sha) DO UPDATE SET "
                            "date = excluded.date WHERE excluded.date != ''", dated.items())
        shas = list(dated)
        out: dict[str, int] = {}
        for i in range(0, len(shas), _IN):
            part = shas[i:i + _IN]
            out.update(self.db.execute(f"SELECT sha, id FROM commits WHERE sha IN ({','.join('?' * len(part))})",
                                       part).fetchall())
        return out

    def _read(self, read: list[str], dated: dict[str, str]) -> dict[str, int]:
        ids = self._ids({**{sha: "" for sha in read}, **dated})
        self.db.executemany("INSERT INTO walked (walk, commit_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                            ((self.walk, ids[sha]) for sha in read))
        return ids

    def add(self, read: list[str], removed: Iterable[tuple[str, str, set[str]]]) -> None:
        """Record one chunk: every commit of `read` as read, and what `removed` says each one's
        diff removed (a commit absent from it removed nothing). One transaction, so an
        interrupted build keeps every chunk it finished and redoes only the one it was in."""
        rows = list(removed)
        with self._live(write=True):
            ids = self._read(read, {sha: date for sha, date, _ in rows})
            by_word: dict[str, array[int]] = {}
            for sha, _, words in rows:
                for w in words:
                    by_word.setdefault(w, array("I")).append(ids[sha])
            self.db.executemany("INSERT INTO removed (walk, word, ids) VALUES (?, ?, ?)",
                                ((self.walk, w, a.tobytes()) for w, a in by_word.items()))

    def add_paths(self, read: list[str], rows: list[tuple[str, str, str, str | None]]) -> None:
        """Record one chunk: every commit of `read` as read, and its deleted or renamed paths,
        (sha, date, old path, new path or None), in the order git printed them."""
        with self._live(write=True):
            ids = self._read(read, {sha: date for sha, date, _, _ in rows})
            seq: dict[int, int] = {}
            out = []
            for sha, _, old, new in rows:
                cid = ids[sha]
                seq[cid] = seq.get(cid, -1) + 1
                out.append((self.walk, cid, seq[cid], old, new))
            self.db.executemany("INSERT OR REPLACE INTO paths VALUES (?, ?, ?, ?, ?)", out)

    def removals(self, words: Iterable[str], commits: list[str]) -> dict[str, Change]:
        """For each of `words`, the first of `commits` (the run's walk order) whose diff
        removed it; a word no commit removed is absent. Every commit must be read already."""
        order = {sha: i for i, sha in enumerate(commits)}
        listed = sorted(set(words))
        out: dict[str, Change] = {}
        with self._live(write=False):
            self._dates(listed, order, out)
        return out

    def _dates(self, listed: list[str], order: dict[str, int], out: dict[str, Change]) -> None:
        for i in range(0, len(listed), _IN):
            part = listed[i:i + _IN]
            ids: dict[str, set[int]] = {}
            for w, blob in self.db.execute(f"SELECT word, ids FROM removed WHERE walk = ? AND word IN "
                                           f"({','.join('?' * len(part))})", (self.walk, *part)):
                ids.setdefault(w, set()).update(array("I", blob))
            shas = dict(self._shas({c for held in ids.values() for c in held}))
            for w, held in ids.items():
                hits = [shas[c] for c in held if c in shas and shas[c][0] in order]
                if hits:
                    sha, date = min(hits, key=lambda h: order[h[0]])
                    out[w] = Change(sha, date)

    def paths(self, commits: list[str]) -> list[tuple[str, str, str, str | None]]:
        """(sha, date, old path, new path or None) of every path change `commits` made, in
        their order. Every commit must be read already."""
        held: dict[str, list[tuple[str, str, str | None]]] = {}
        with self._live(write=False):
            for sha, date, old, new in self.db.execute(
                    "SELECT c.sha, c.date, p.old, p.new FROM paths p JOIN commits c ON c.id = p.commit_id "
                    "WHERE p.walk = ? ORDER BY p.commit_id, p.seq", (self.walk,)):
                held.setdefault(sha, []).append((date, old, new))
        return [(sha, date, old, new) for sha in commits for date, old, new in held.get(sha, ())]

    def _shas(self, ids: set[int]) -> Iterator[tuple[int, tuple[str, str]]]:
        listed = sorted(ids)
        for i in range(0, len(listed), _IN):
            part = listed[i:i + _IN]
            for cid, sha, date in self.db.execute(f"SELECT id, sha, date FROM commits WHERE id IN "
                                                  f"({','.join('?' * len(part))})", part):
                yield cid, (sha, date)
