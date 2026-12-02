"""The git adapter: the only module that runs git. Everything else takes plain data, so
the engine runs on fixture repositories in tests.

Every call scrubs the caller's GIT_* environment. Inside a git hook, git exports
GIT_INDEX_FILE and GIT_DIR; a child git inheriting them reads or writes the outer
repository's index whatever `-C` says, which corrupts a commit in progress."""
from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Generator, Iterable

from pathlib import Path

from .model import Change


class RepoError(RuntimeError):
    """Git refused or is missing; the message is fit to print."""


def clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"
    return env


def _cmd(root: Path | None, args: tuple[str, ...]) -> list[str]:
    return ["git", "-c", "core.quotePath=false", *(["-C", str(root)] if root else []), *args]


def _git(root: Path | None, *args: str, ok: tuple[int, ...] = (0,), stdin: str | None = None) -> bytes:
    try:
        run = subprocess.run(_cmd(root, args), capture_output=True, env=clean_env(),
                             input=stdin.encode("utf-8") if stdin is not None else None)
    except FileNotFoundError as e:
        raise RepoError("git is not installed or not on PATH") from e
    if run.returncode not in ok:
        raise RepoError(run.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return run.stdout


def _stream(root: Path, *args: str) -> Generator[str, None, None]:
    """Lines of a long git output, read as they come instead of buffered whole."""
    try:
        proc = subprocess.Popen(_cmd(root, args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=clean_env())
    except FileNotFoundError as e:
        raise RepoError("git is not installed or not on PATH") from e
    assert proc.stdout is not None
    try:
        for raw in proc.stdout:
            yield raw.decode("utf-8", "replace").rstrip("\n")
    finally:
        proc.stdout.close()
        err = ""
        if proc.stderr:
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            proc.stderr.close()
        if proc.wait() not in (0, -13) and err:  # -13: we stopped reading early (SIGPIPE)
            raise RepoError(err)


def find_root(start: Path) -> Path:
    """The repository root above `start`, as `git rev-parse` finds it."""
    try:
        out = _git(start, "rev-parse", "--show-toplevel")
    except RepoError as e:
        raise RepoError(f"{start} is not inside a git repository") from e
    return Path(out.decode().strip())


# Where a read looks. WORKTREE: files on disk; INDEX: what is staged; anything else: a
# commit or tree, as git names it. `audit` reads the worktree; `check` reads the two ends
# of a change.
WORKTREE: str | None = None
INDEX = ":"


def _at(rev: str | None) -> list[str]:
    """The `git grep` arguments that point a search at `rev`."""
    if rev is None:
        return []
    return ["--cached"] if rev == INDEX else [rev]


def tracked(root: Path, rev: str | None = WORKTREE) -> list[str]:
    """Every tracked path at `rev`, repository-relative with forward slashes. Untracked
    and ignored files are not part of the record, so they are never read."""
    if rev is None or rev == INDEX:
        out = _git(root, "ls-files", "-z")
    else:
        out = _git(root, "ls-tree", "-r", "-z", "--name-only", rev)
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def read(root: Path, path: str, rev: str | None = WORKTREE) -> str:
    """A tracked file's text at `rev`."""
    if rev is None:
        return (root / path).read_text(encoding="utf-8-sig")
    spec = f":{path}" if rev == INDEX else f"{rev}:{path}"
    return _git(root, "show", spec).decode("utf-8-sig")


def read_many(root: Path, paths: list[str], rev: str) -> dict[str, str]:
    """Many files' text at `rev` (INDEX or a commit) through one `git cat-file --batch`,
    so a check over thousands of docs starts one process, not thousands. A path the
    revision lacks is left out."""
    if not paths:
        return {}
    specs = [f":{p}" if rev == INDEX else f"{rev}:{p}" for p in paths]
    out = _git(root, "cat-file", "--batch", stdin="\n".join(specs) + "\n")
    texts: dict[str, str] = {}
    pos = 0
    for path in paths:
        nl = out.index(b"\n", pos)
        header = out[pos:nl].decode("utf-8", "replace").split(" ")
        pos = nl + 1
        if len(header) < 3 or header[-1] == "missing" or header[1] != "blob":
            continue
        size = int(header[2])
        texts[path] = out[pos:pos + size].decode("utf-8-sig", "replace")
        pos += size + 1
    return texts


def merge_base(root: Path, a: str, b: str) -> str:
    return _git(root, "merge-base", a, b).decode().strip()


def resolve_rev(root: Path, rev: str) -> str:
    """A commit's full hash, or a RepoError naming what git could not find."""
    return _git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}").decode().strip()


def added_lines(root: Path, base: str, head: str | None, globs: Iterable[str]) -> dict[str, set[int]]:
    """Lines each matching file gains between `base` and `head` (INDEX for what is staged),
    by their numbers at `head`."""
    target = ["--cached", base] if head == INDEX else [base, *([head] if head else [])]
    out = _git(root, "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", *target,
               "--", *[f":(glob){g}" for g in globs])
    lines: dict[str, set[int]] = {}
    current = ""
    for line in out.decode("utf-8", "replace").split("\n"):
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("@@") and current:
            new = line.split(" ")[2]  # +start[,count]
            start, _, count = new[1:].partition(",")
            n = int(count) if count else 1
            lines.setdefault(current, set()).update(range(int(start), int(start) + n))
    return lines


def _history_start(root: Path, rev: str | None) -> list[str] | None:
    """The `git log` start for history up to `rev`, or None when there is no history yet
    (a repository before its first commit), where nothing was ever removed."""
    if rev is not None and rev != INDEX:
        return [rev]
    has_head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD", ok=(0, 1)).strip()
    return ["HEAD"] if has_head else None


def _pathspec(exclude: Iterable[str]) -> list[str]:
    return ["--", "."] + [f":(exclude,glob){g}" for g in exclude]


def present(root: Path, words: Iterable[str], exclude: Iterable[str], whole_word: bool = True,
            rev: str | None = WORKTREE) -> set[str]:
    """Which of `words` occur in any tracked text file outside the `exclude` globs, as
    whole words or as plain text. `git grep -o` reports one match per position, so a
    pattern that only ever occurs inside a longer one is missed on the first pass; each
    later pass searches only what is still missing, until a pass finds nothing new."""
    pending = set(words)
    found: set[str] = set()
    while pending:
        flags = ["-I", "-h", "-o", "-F", "-f", "-"] + (["-w"] if whole_word else [])
        out = _git(root, "grep", *flags, *_at(rev), *_pathspec(exclude), ok=(0, 1),
                   stdin="\n".join(sorted(pending)) + "\n")
        hits = set(out.decode("utf-8", "replace").split("\n")) & pending
        if not hits:
            break
        found |= hits
        pending -= hits
    return found


CHUNK = 150  # words per pickaxe regex; keeps the alternation well inside regex limits
WORD = re.compile(r"[A-Za-z0-9_]+")


def _ere(word: str) -> str:
    """Escape for git's POSIX ERE; Python's re.escape emits escapes ERE leaves undefined."""
    return re.sub(r"([.^$*+?()\[\]{}|\\])", r"\\\1", word)


def removals(root: Path, words: Iterable[str], exclude: Iterable[str], rev: str | None = WORKTREE) -> dict[str, Change]:
    """For each word, the newest commit whose diff removed a line holding it, from code
    outside `exclude`. Called only for words the code no longer has, so that commit is
    when the word left the code. A word absent from the result was never in the code."""
    pending = sorted(set(words))
    found: dict[str, Change] = {}
    start = _history_start(root, rev)
    if start is None:
        return found
    for i in range(0, len(pending), CHUNK):
        chunk = set(pending[i:i + CHUNK])
        alt = "|".join(_ere(w) for w in sorted(chunk))
        sha = date = ""
        in_hunk = False
        lines = _stream(root, "log", *start, "--format=%x00%H %cs", "-p", "-U0", "--no-color", "--no-textconv",
                        "--no-ext-diff", "--no-show-signature", "-G", f"({alt})", *_pathspec(exclude))
        for line in lines:
            if line.startswith("\0"):
                sha, date = line[1:].split(" ", 1)
                in_hunk = False
            elif line.startswith("diff --git"):
                in_hunk = False
            elif line.startswith("@@"):
                in_hunk = True
            elif in_hunk and line.startswith("-"):
                for w in set(WORD.findall(line)) & chunk:
                    found[w] = Change(sha, date)
                    chunk.discard(w)
                if not chunk:
                    break
        lines.close()  # stops git now when the chunk resolved early, not at garbage collection
    return found


def path_changes(root: Path, rev: str | None = WORKTREE) -> list[tuple[str, Change]]:
    """Every deleted or renamed path in history, newest first: (old path, change).
    Read with -z, so a path holding a space, quote or non-ASCII letter arrives verbatim."""
    start = _history_start(root, rev)
    if start is None:
        return []
    out = _git(root, "log", *start, "--format=%x01%H %cs", "--diff-filter=DR", "--name-status", "-M", "-z")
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
