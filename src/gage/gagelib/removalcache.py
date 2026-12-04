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
from array import array
from collections.abc import Iterable, Iterator
from pathlib import Path

from .model import Change

ENV = "GAGE_CACHE"
# What a stored row means. Bump it whenever `history.by_commit` reads a diff differently in
# a way its key's constants do not show (a rule in code rather than in a pattern or list).
VERSION = "1"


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
    return hashlib.sha256("\0".join((VERSION, sys.byteorder, *parts)).encode()).hexdigest()


class Store:
    """One repository's cache file, for one walk `key`."""

    def __init__(self, path: Path, walk: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=120)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS walks (id INTEGER PRIMARY KEY, key TEXT UNIQUE);
            CREATE TABLE IF NOT EXISTS commits (id INTEGER PRIMARY KEY, sha TEXT UNIQUE, date TEXT);
            CREATE TABLE IF NOT EXISTS walked (walk INTEGER, commit_id INTEGER, PRIMARY KEY (walk, commit_id))
                WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS removed (walk INTEGER, word TEXT, ids BLOB, PRIMARY KEY (walk, word))
                WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS paths (walk INTEGER, commit_id INTEGER, seq INTEGER, old TEXT, new TEXT,
                PRIMARY KEY (walk, commit_id, seq)) WITHOUT ROWID;
        """)
        self.db.execute("INSERT OR IGNORE INTO walks (key) VALUES (?)", (walk,))
        self.walk = self.db.execute("SELECT id FROM walks WHERE key = ?", (walk,)).fetchone()[0]
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def missing(self, commits: list[str]) -> list[str]:
        """Of `commits`, those this walk has not read, in their order."""
        done = {sha for (sha,) in self.db.execute(
            "SELECT c.sha FROM walked w JOIN commits c ON c.id = w.commit_id WHERE w.walk = ?", (self.walk,))}
        return [c for c in commits if c not in done]

    def add(self, read: list[str], removed: Iterable[tuple[str, str, set[str]]]) -> None:
        """Record one chunk: every commit of `read` as read, and what `removed` says each one's
        diff removed (a commit absent from it removed nothing). One transaction, so an
        interrupted build keeps every chunk it finished and redoes only the one it was in."""
        pending: dict[str, array[int]] = {}
        for sha, date, words in removed:
            cid = self._commit(sha, date)
            for w in words:
                pending.setdefault(w, array("I")).append(cid)
        for word, ids in pending.items():
            row = self.db.execute("SELECT ids FROM removed WHERE walk = ? AND word = ?", (self.walk, word)).fetchone()
            have = array("I", row[0]) if row else array("I")
            known = set(have)
            have.extend(i for i in ids if i not in known)
            self.db.execute("INSERT OR REPLACE INTO removed (walk, word, ids) VALUES (?, ?, ?)",
                            (self.walk, word, have.tobytes()))
        for sha in read:
            self.db.execute("INSERT INTO walked (walk, commit_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                            (self.walk, self._commit(sha, "")))
        self.db.commit()

    def add_paths(self, read: list[str], rows: list[tuple[str, str, str, str | None]]) -> None:
        """Record one chunk: every commit of `read` as read, and its deleted or renamed paths,
        (sha, date, old path, new path or None), in the order git printed them."""
        seq: dict[int, int] = {}
        for sha, date, old, new in rows:
            cid = self._commit(sha, date)
            seq[cid] = seq.get(cid, -1) + 1
            self.db.execute("INSERT OR REPLACE INTO paths VALUES (?, ?, ?, ?, ?)", (self.walk, cid, seq[cid], old, new))
        for sha in read:
            self.db.execute("INSERT INTO walked (walk, commit_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                            (self.walk, self._commit(sha, "")))
        self.db.commit()

    def paths(self, commits: list[str]) -> list[tuple[str, str, str, str | None]]:
        """(sha, date, old path, new path or None) of every path change `commits` made, in
        their order. Every commit must be read already."""
        held: dict[str, list[tuple[str, str, str | None]]] = {}
        for sha, date, old, new in self.db.execute(
                "SELECT c.sha, c.date, p.old, p.new FROM paths p JOIN commits c ON c.id = p.commit_id "
                "WHERE p.walk = ? ORDER BY p.commit_id, p.seq", (self.walk,)):
            held.setdefault(sha, []).append((date, old, new))
        return [(sha, date, old, new) for sha in commits for date, old, new in held.get(sha, ())]

    def _commit(self, sha: str, date: str) -> int:
        self.db.execute("INSERT INTO commits (sha, date) VALUES (?, ?) ON CONFLICT (sha) DO UPDATE SET "
                        "date = excluded.date WHERE excluded.date != ''", (sha, date))
        return int(self.db.execute("SELECT id FROM commits WHERE sha = ?", (sha,)).fetchone()[0])

    def removals(self, words: Iterable[str], commits: list[str]) -> dict[str, Change]:
        """For each of `words`, the first of `commits` (the run's walk order) whose diff
        removed it; a word no commit removed is absent. Every commit must be read already."""
        order = {sha: i for i, sha in enumerate(commits)}
        words = sorted(set(words))
        out: dict[str, Change] = {}
        for i in range(0, len(words), 500):
            part = words[i:i + 500]
            rows = self.db.execute(f"SELECT word, ids FROM removed WHERE walk = ? AND word IN "
                                   f"({','.join('?' * len(part))})", (self.walk, *part)).fetchall()
            ids = {w: array("I", blob) for w, blob in rows}
            wanted = {i for a in ids.values() for i in a}
            shas = dict(self._shas(wanted))
            for w, a in ids.items():
                hits = [shas[i] for i in a if i in shas and shas[i][0] in order]
                if hits:
                    sha, date = min(hits, key=lambda h: order[h[0]])
                    out[w] = Change(sha, date)
        return out

    def _shas(self, ids: set[int]) -> Iterator[tuple[int, tuple[str, str]]]:
        listed = sorted(ids)
        for i in range(0, len(listed), 500):
            part = listed[i:i + 500]
            for cid, sha, date in self.db.execute(f"SELECT id, sha, date FROM commits WHERE id IN "
                                                  f"({','.join('?' * len(part))})", part):
                yield cid, (sha, date)
