"""The git adapter: the only module that runs git. Everything else takes plain data, so
the engine runs on fixture repositories in tests. Gage only reads; nothing here writes.

Every call scrubs the caller's GIT_* environment, because inside a git hook git exports
GIT_DIR and GIT_INDEX_FILE, and a child git inheriting them reads another repository's
state whatever `-C` says. One variable is passed back: a GIT_INDEX_FILE inside the very
repository being read. `git commit -a` runs its hooks against a temporary index there,
and a pre-commit `gage check --staged` must read that index, not the stale real one."""
from __future__ import annotations

import os
import posixpath
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Generator, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from .model import Change


class RepoError(RuntimeError):
    """Git refused or is missing; the message is fit to print."""


def scrubbed() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"
    return env


@lru_cache(maxsize=16)
def _git_dir(root: Path) -> Path | None:
    run = subprocess.run(["git", "-C", str(root), "rev-parse", "--absolute-git-dir"],
                         capture_output=True, env=scrubbed())
    return Path(run.stdout.decode().strip()).resolve() if run.returncode == 0 else None


def clean_env(root: Path | None = None) -> dict[str, str]:
    """The environment for a git call reading `root`."""
    env = scrubbed()
    index = os.environ.get("GIT_INDEX_FILE")
    if index and root is not None:
        path = Path(index) if os.path.isabs(index) else Path.cwd() / index
        git_dir = _git_dir(root)
        if git_dir and path.resolve().is_relative_to(git_dir):
            env["GIT_INDEX_FILE"] = str(path.resolve())
    return env


# Plain directories the docs are resolved against: code with no repository, such as an
# installed package. git searches them with `grep --no-index`; they have no history, so
# nothing in them is ever dated.
_PLAIN: set[Path] = set()


def plain_directory(path: Path) -> Path:
    """Register `path`, a directory outside any repository, so searches run on its files."""
    path = path.resolve()
    _PLAIN.add(path)
    return path


def forget_plain(path: Path) -> None:
    """Read `path` as a repository again: it was registered plain and is audited, or
    resolved against, as one."""
    _PLAIN.discard(path.resolve())


def is_plain(root: Path) -> bool:
    return root.resolve() in _PLAIN


def _cmd(root: Path | None, args: tuple[str, ...]) -> list[str]:
    if root is not None and args[:1] == ("grep",) and root.resolve() in _PLAIN:
        args = ("grep", "--no-index", *args[1:])
    return ["git", "-c", "core.quotePath=false", *(["-C", str(root)] if root else []), *args]


def _git(root: Path | None, *args: str, ok: tuple[int, ...] = (0,), stdin: str | None = None) -> bytes:
    try:
        run = subprocess.run(_cmd(root, args), capture_output=True, env=clean_env(root),
                             input=stdin.encode("utf-8") if stdin is not None else None)
    except FileNotFoundError as e:
        raise RepoError("git is not installed or not on PATH") from e
    if run.returncode not in ok:
        raise RepoError(run.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
    return run.stdout


def _stream(root: Path, *args: str, stdin: str | None = None) -> Generator[str, None, None]:
    """Lines of a long git output, read as they come instead of buffered whole. `stdin` is
    written whole first, which suits a command that reads all of it before writing
    (`git log --stdin`)."""
    try:
        proc = subprocess.Popen(_cmd(root, args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                env=clean_env(root))
    except FileNotFoundError as e:
        raise RepoError("git is not installed or not on PATH") from e
    assert proc.stdout is not None
    try:
        if stdin is not None:
            assert proc.stdin is not None
            try:
                proc.stdin.write(stdin.encode())
                proc.stdin.close()
            except BrokenPipeError:
                pass  # git exited early; its stderr, read below, says why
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


def _globs(globs: Iterable[str], magic: str = "") -> list[str]:
    """Pathspecs for doc globs, case-insensitive like the doc selector (`NOTES.MD`)."""
    return [f":({magic}icase,glob){g}" for g in globs]


# Files .gitattributes marks as not the repository's own, in both spellings GitHub reads.
# git reads attributes from the work tree, never from the commit searched: they cover
# older commits only while the work tree's .gitattributes still marks those paths.
_NOT_OWN_ATTRS = ("linguist-vendored", "linguist-vendored=true", "linguist-generated", "linguist-generated=true")
_NOT_OWN = tuple(f":(exclude,attr:{a})" for a in _NOT_OWN_ATTRS)


def _pathspec(exclude: Iterable[str], *, own: bool = False) -> list[str]:
    """The code a search reads: everything but the `exclude` globs and, with `own`, the
    files .gitattributes marks vendored or generated."""
    return ["--", ".", *_globs(exclude, "exclude,"), *(_NOT_OWN if own else ())]


def own_files(root: Path, exclude: Iterable[str], rev: str | None = WORKTREE) -> list[str]:
    """The files of the repository's own code at `rev` (the work tree, INDEX or a commit):
    tracked, outside the `exclude` globs, and not marked vendored or generated. A commit's
    files come from a diff against the empty tree, the one listing that takes the
    attribute pathspec, so a file the index has since lost is still listed."""
    spec = _pathspec(exclude, own=True)
    if rev is None:
        raw = _git(root, "ls-files", "-z", *spec)
    else:
        empty = _git(root, "hash-object", "-t", "tree", "--stdin", stdin="").decode().strip()
        target = ["--cached", empty] if rev == INDEX else [empty, rev]
        raw = _git(root, "diff", "--name-only", "-z", "--no-renames", *target, *spec)
    return [p for p in raw.decode("utf-8", "replace").split("\0") if p]


def blame(root: Path, path: str, ranges: Iterable[tuple[int, int]]) -> dict[int, tuple[str, int]]:
    """For each work-tree line of `path` in `ranges` (1-based, inclusive), the commit that
    last changed it and its committer time, read past whitespace and the commits
    .git-blame-ignore-revs names. A line no commit holds yet is left out."""
    args = ["blame", "--porcelain", "-w"]
    if (root / ".git-blame-ignore-revs").is_file():
        args += ["--ignore-revs-file", ".git-blame-ignore-revs"]
    for a, b in sorted(set(ranges)):
        args += ["-L", f"{a},{b}"]
    raw = _git(root, *args, "--", path).decode("utf-8", "replace")
    times: dict[str, int] = {}
    out: dict[int, tuple[str, int]] = {}
    sha, line = "", 0
    for row in raw.split("\n"):
        head = row.split(" ")
        if len(head) >= 3 and len(head[0]) in (40, 64) and all(c in "0123456789abcdef" for c in head[0]):
            sha, line = head[0], int(head[2])  # SHA-1 or SHA-256
        elif row.startswith("committer-time "):
            times[sha] = int(row.split(" ", 1)[1])
        elif row.startswith("\t") and sha.strip("0"):
            out[line] = (sha, times[sha])
    return out


def links(root: Path, rev: str) -> set[str]:
    """Every tracked symlink at `rev` (INDEX or a commit): `cat-file` reads one as its target's
    name, so a reader that must never follow a link asks here first."""
    if rev == INDEX:
        out = _git(root, "ls-files", "-s", "-z")
    else:
        out = _git(root, "ls-tree", "-r", "-z", rev)
    return {entry.split("\t", 1)[1] for entry in out.decode("utf-8", "replace").split("\0")
            if entry.startswith("120000 ")}


def tracked(root: Path, rev: str | None = WORKTREE) -> list[str]:
    """Every tracked path at `rev`, repository-relative with forward slashes. Untracked
    and ignored files are not part of the record, so they are never read. A plain directory
    lists every file under it, as `git grep --no-index` searches them."""
    if root.resolve() in _PLAIN:
        top = root.resolve()
        return sorted(p.relative_to(top).as_posix() for p in top.rglob("*") if p.is_file())
    if rev is None or rev == INDEX:
        out = _git(root, "ls-files", "-z")
    else:
        out = _git(root, "ls-tree", "-r", "-z", "--name-only", rev)
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def read_many(root: Path, paths: list[str], rev: str) -> dict[str, str]:
    """Many files' text at `rev` (INDEX or a commit) through one `git cat-file --batch`,
    so a check over thousands of docs starts one process, not thousands. A path the
    revision lacks is left out, and so is one holding a newline, which the batch protocol
    cannot carry."""
    paths = [p for p in paths if "\n" not in p]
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


def attributes(root: Path, paths: Iterable[str], names: tuple[str, ...],
               rev: str | None = WORKTREE) -> dict[str, dict[str, str]]:
    """Each path's state for each attribute in `names`: "set", "unset" (`-attr`),
    "unspecified", or a value (`gage-history=no`), which Gage reads as unspecified. The
    paths need not exist, so a directory is asked about through a file name inside it.
    Attributes come from `rev`'s own .gitattributes, the repository's info/attributes and
    the user's core.attributesFile. A git older than 2.40 has no `--source`, so a commit's
    attributes come from the work tree instead, with a warning: a range check across a
    change to .gitattributes may then judge a doc by the wrong rules."""
    paths = [p for p in dict.fromkeys(paths) if p and "\0" not in p]
    if not paths:
        return {}
    where = [] if rev is None else ["--cached"] if rev == INDEX else [f"--source={rev}"]
    stdin = "\0".join(paths) + "\0"
    try:
        out = _git(root, "check-attr", "-z", "--stdin", *where, *names, stdin=stdin)
    except RepoError as e:
        if rev in (None, INDEX) or "source" not in str(e):
            raise
        print("gage: this git has no `check-attr --source` (git 2.40 or later); reading attributes "
              "from the work tree instead", file=sys.stderr)
        out = _git(root, "check-attr", "-z", "--stdin", *names, stdin=stdin)
    fields = out.decode("utf-8", "replace").split("\0")
    states: dict[str, dict[str, str]] = {}
    for i in range(0, len(fields) - 2, 3):
        states.setdefault(fields[i], {})[fields[i + 1]] = fields[i + 2]
    return states


def ignored_repositories(root: Path) -> list[str]:
    """Directories .gitignore excludes that are git repositories of their own (a workspace
    holding its projects): their code is invisible here, so names only they hold read as
    never seen or as drift."""
    out = _git(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
    found: list[str] = []
    for d in (d for d in out.decode("utf-8", "replace").split("\0") if d.endswith("/")):
        found += _repositories_in(root / d, d, depth=2)
    return found


# Ignored trees that hold dependencies or build output, never a project of the workspace.
_NOT_PROJECTS = frozenset({"node_modules", ".venv", "venv", "__pycache__", "build", "dist", "target", ".cache"})


def _repositories_in(path: Path, rel: str, depth: int) -> list[str]:
    """`rel` if it is a git repository, else those below it within `depth` directories."""
    # A `.git` file is a linked worktree or a submodule's checkout of a repository found elsewhere.
    if (path / ".git").is_dir():
        return [rel]
    if (path / ".git").exists():
        return []
    if depth == 0 or path.name in _NOT_PROJECTS:
        return []
    try:
        subs = sorted(e.name for e in os.scandir(path) if e.is_dir(follow_symlinks=False))
    except OSError:
        return []
    return [r for s in subs for r in _repositories_in(path / s, f"{rel}{s}/", depth - 1)]


def _climbs(path: str) -> bool:
    """Whether `path` leaves the repository (`../x`, `a/../../x`); `..data/x` does not."""
    n = posixpath.normpath(path)
    return n == ".." or n.startswith("../")


def ignored(root: Path, paths: Iterable[str]) -> set[str]:
    """Which of `paths` the work tree's .gitignore files exclude: data a repository keeps
    out of git on purpose, so a doc naming it is not a broken link."""
    # git refuses the whole call over one path outside the repository (`../x`, `/etc/x`).
    paths = [p for p in dict.fromkeys(paths) if p and "\0" not in p and "\n" not in p
             and not p.startswith("/") and not _climbs(p)]
    if not paths:
        return set()
    out = _git(root, "check-ignore", "-z", "--stdin", ok=(0, 1), stdin="\0".join(paths) + "\0")
    return {p for p in out.decode("utf-8", "replace").split("\0") if p}


def user_attributes_file(root: Path) -> Path:
    """The attributes file git reads for every repository of this user: core.attributesFile
    when set, else $XDG_CONFIG_HOME/git/attributes, else ~/.config/git/attributes."""
    out = _git(root, "config", "--path", "--get", "core.attributesFile", ok=(0, 1)).decode().strip()
    if out:
        return Path(out).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "git" / "attributes"


def resolve_rev(root: Path, rev: str) -> str:
    """A commit's full hash."""
    try:
        return _git(root, "rev-parse", "--verify", "--quiet", "--end-of-options",
                    f"{rev}^{{commit}}").decode().strip()
    except RepoError as e:
        raise RepoError(f"no commit named {rev!r} in this repository") from e


def history_reach(root: Path, rev: str | None = WORKTREE) -> int | None:
    """How many commits of a shallow clone, up to `rev`, show what they removed, or None when
    history is whole. A boundary commit's parent is missing, so its diff reads as all added
    and dates nothing: a name that left there or earlier reads as never seen."""
    if _git(root, "rev-parse", "--is-shallow-repository").strip() != b"true":
        return None
    start = _history_start(root, rev)
    if not start:
        return 0
    shallow = Path(_git(root, "rev-parse", "--git-path", "shallow").decode().strip())
    path = shallow if shallow.is_absolute() else root / shallow
    boundary = set(path.read_text().split()) if path.exists() else set()
    held = _git(root, "rev-list", *start).decode().split()
    return sum(1 for c in held if c not in boundary)


def merge_base(root: Path, a: str, b: str) -> str:
    try:
        return _git(root, "merge-base", a, b).decode().strip()
    except RepoError as e:
        raise RepoError(f"{a[:9]} and {b[:9]} share no history here; a shallow CI clone needs "
                        "its full history fetched (fetch-depth: 0)") from e


def empty_tree(root: Path) -> str:
    """The empty tree's id in this repository's hash format, the base before a first commit."""
    return _git(root, "hash-object", "-t", "tree", "--stdin", stdin="").decode().strip()


def subjects(root: Path, shas: set[str]) -> dict[str, str]:
    """Each commit's subject line, for those of `shas` this repository holds."""
    if not shas:
        return {}
    out = _git(root, "log", "--no-walk", "--ignore-missing", "--stdin", "--format=%H%x00%s",
               stdin="\n".join(sorted(shas)) + "\n")
    rows = (line.split("\0", 1) for line in out.decode("utf-8", "replace").splitlines() if "\0" in line)
    return {sha: subject for sha, subject in rows}


def renamed(root: Path, base: str, head: str) -> dict[str, str]:
    """Each path `base` holds that `head` (INDEX for what is staged) holds under another
    name, by git's rename detection: what lets a check follow a doc that moved."""
    target = ["--cached", base] if head == INDEX else [base, head]
    # -l0 lifts diff.renameLimit, past which git silently stops pairing renames.
    out = _git(root, "diff", "--name-status", "-M", "-l0", "-z", "--diff-filter=R", "--no-color", *target)
    tokens = out.decode("utf-8", "replace").split("\0")
    return {tokens[i + 1]: tokens[i + 2] for i in range(0, len(tokens) - 2, 3) if tokens[i].startswith("R")}


def changed(root: Path, base: str, head: str) -> list[tuple[str, str]]:
    """(status letter, path at `head`) for each file the change from `base` to `head`
    (INDEX for what is staged) touches, renames paired."""
    target = ["--cached", base] if head == INDEX else [base, head]
    out = _git(root, "diff", "--name-status", "-M", "-l0", "-z", "--no-color", *target)
    tokens = out.decode("utf-8", "replace").split("\0")
    got: list[tuple[str, str]] = []
    i = 0
    while i < len(tokens) and tokens[i]:
        status = tokens[i][:1]
        width = 3 if status in ("R", "C") else 2
        got.append((status, tokens[i + width - 1]))
        i += width
    return got


def added_lines(root: Path, base: str, head: str | None, globs: Iterable[str]) -> dict[str, set[int]]:
    """Lines each matching file gains between `base` and `head` (INDEX for what is staged),
    by their numbers at `head`. File names come from `--name-only -z`, matched to patches by
    order, so no patch header is parsed: a path with a space or quote, or a user's diff
    prefix settings, cannot hide a file. Renames are followed, so a moved doc gains only the
    lines its move changed."""
    target = ["--cached", base] if head == INDEX else [base, *([head] if head else [])]
    common = ["-M", "--no-color", "--no-ext-diff", "--no-textconv", *target, "--", *_globs(globs)]
    names = [n for n in _git(root, "diff", "--name-only", "-z", *common).decode("utf-8", "replace").split("\0") if n]
    patch = _git(root, "diff", "-U0", "--src-prefix=a/", "--dst-prefix=b/", *common)
    lines: dict[str, set[int]] = {}
    index = -1
    for line in patch.decode("utf-8", "replace").split("\n"):
        if line.startswith("diff --git "):
            index += 1
        elif line.startswith("@@ ") and 0 <= index < len(names):
            new = line.split(" ")[2]  # +start[,count]
            start, _, count = new[1:].partition(",")
            n = int(count) if count else 1
            lines.setdefault(names[index], set()).update(range(int(start), int(start) + n))
    return lines


def _history_start(root: Path, rev: str | None) -> list[str] | None:
    """The `git log` start for history up to `rev`, or None when there is no history yet
    (a repository before its first commit, or a plain directory), where nothing was ever removed."""
    if root.resolve() in _PLAIN:
        return None
    if rev is not None and rev != INDEX:
        return [rev]
    has_head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD", ok=(0, 1)).strip()
    return ["HEAD"] if has_head else None


def present(root: Path, words: Iterable[str], exclude: Iterable[str], whole_word: bool = True,
            rev: str | None = WORKTREE, *, own: bool = False) -> set[str]:
    """Which of `words` occur in any tracked text file outside the `exclude` globs, as
    whole words or as plain text. `git grep -o` reports one match per position, so a
    pattern that only ever occurs inside a longer one is missed on the first pass; each
    later pass searches only what is still missing, until a pass finds nothing new."""
    pending = set(words)
    found: set[str] = set()
    while pending:
        hits: set[str] = set()
        for batch in _batches(sorted(pending)):
            hits |= _grep_any(root, batch, whole_word, rev, exclude, own) & pending
        if not hits:
            break
        found |= hits
        pending -= hits
    return found


PRESENT_BATCH_BYTES = 16_000
"""Pattern text per `git grep` call. PCRE2 refuses a large compiled pattern: git 2.56
took 31 KB of names and failed at 41 KB. Bounding by bytes also keeps the pattern, an
argv element, inside Windows' 32,767-character command line."""


# `git grep -o` tries every pattern of a batch at each match, so a common word in a large
# batch costs matches times patterns: one `"success"` among 968 literals took Tempo's grep
# from 7 to 36 seconds, and batches of 64 bring it to 6.
ONLY_MATCHING_BATCH = 64
GREP_WORKERS = 8


def _batches(words: list[str], limit: int = PRESENT_BATCH_BYTES,
             most: int | None = None) -> Generator[list[str], None, None]:
    batch: list[str] = []
    size = 0
    for w in words:
        if batch and (size + len(w) + 1 > limit or len(batch) == most):
            yield batch
            batch, size = [], 0
        batch.append(w)
        size += len(w) + 1
    if batch:
        yield batch


@lru_cache(maxsize=8)
def _has_pcre(root: Path) -> bool:
    """Whether this git was built with PCRE. git compiles the pattern before it looks for
    files, so a pathspec matching nothing still fails on a build without it. Probe inside
    `root`: a path outside the work tree, /dev/null included, fails 128 on every build.
    Only git's own no-PCRE refusal means no; any other failure (a bare repository, an
    unsafe directory) is left for the real search to report."""
    try:
        run = subprocess.run(_cmd(root, ("grep", "-q", "-P", "x", "--", ":(literal)gage-pcre-probe")),
                             capture_output=True, env=clean_env(root))
    except FileNotFoundError as e:
        raise RepoError("git is not installed or not on PATH") from e
    return b"Perl-compatible" not in run.stderr


def _grep_any(root: Path, words: list[str], whole_word: bool, rev: str | None,
              exclude: Iterable[str], own: bool) -> set[str]:
    """Which of `words` `git grep -o` reports. git tries every `-F` pattern on every line
    in turn, so a thousand names over a large repository ran for most of an hour; one
    PCRE alternation runs in seconds. The lookarounds are `-w`'s own rule, and unlike
    `-w` they let a failed alternative backtrack into a longer one at the same place."""
    if _has_pcre(root):
        body = "|".join(re.escape(w) for w in words)
        pattern = f"(?<![A-Za-z0-9_])(?:{body})(?![A-Za-z0-9_])" if whole_word else f"(?:{body})"
        args, stdin = ["-I", "-h", "-o", "-P", "-e", pattern], None
    else:
        args, stdin = ["-I", "-h", "-o", "-F", "-f", "-"] + (["-w"] if whole_word else []), "\n".join(words) + "\n"
    out = _git(root, "grep", *args, *_at(rev), *_pathspec(exclude, own=own), ok=(0, 1), stdin=stdin)
    return set(out.decode("utf-8", "replace").split("\n"))


WORD = re.compile(r"[A-Za-z0-9_]+")
# A removed line that reads as a comment: `//`, `/*`, a block comment's `*` line, or `#` that
# is not a preprocessor directive, a Rust attribute or a shebang. Removing a comment takes no
# name out of the code, so a name only ever mentioned in comments never dates: it reads as
# never in the code, not as drift. SQL's `--` stays code: it is also a decrement and a flag.
COMMENT_LINE = re.compile(r"\s*(?://|/\*|\*(?:\s|/|$)|#(?![\[!]|\s*(?:include|if|ifdef|ifndef|else|elif|endif|define"
                          r"|undef|pragma|import|error|warning|line|region|endregion)\b))")


def matches(root: Path, prefixes: Iterable[str], rev: str | None, exclude: Iterable[str]) -> list[str]:
    """Every text in tracked files outside `exclude` that builds a name from one of
    `prefixes` (see `resolve.template_pattern`). Without PCRE, a prefix straight before
    `{`, `%` or `$`, or a whole quoted prefix (`"tool_"`, joined with `+` or not), counts as
    an open template: looser, never silent."""
    from . import resolve  # resolve owns the template grammar; it imports nothing from here
    words = sorted(prefixes)
    out: list[str] = []
    if _has_pcre(root):
        for batch in _batches(words, PRESENT_BATCH_BYTES // 2):  # the pattern holds each prefix twice
            raw = _git(root, "grep", "-I", "-h", "-o", "-P", "-e", resolve.template_pattern(batch),
                       *_at(rev), *_pathspec(exclude), ok=(0, 1))
            out += raw.decode("utf-8", "replace").splitlines()
        return out
    forms = {**{f"{p}{c}": p for p in words for c in "{%$"}, **{f"{q}{p}{q}": p for p in words for q in "\"'"}}
    return [f"{forms[f]}{{}}" for f in present(root, forms, exclude, whole_word=False, rev=rev)]


def word_files(root: Path, words: Iterable[str], rev: str | None, exclude: Iterable[str],
               whole_word: bool = True, *, own: bool = False) -> dict[str, set[str]]:
    """For each of `words`, the tracked text files outside `exclude` holding it, as a whole
    word or as plain text. Like `present`, one match per position within a batch: a word
    found only inside a longer one of the same batch at the same place is left out, so a
    caller reads a missing word as unknown. Words in different batches each match."""
    pcre = _has_pcre(root)  # probed once here: the pool's workers would each probe a cold cache

    def query(batch: list[str]) -> tuple[list[str], str | None]:
        if pcre:
            body = "|".join(re.escape(w) for w in batch)
            pattern = f"(?<![A-Za-z0-9_])(?:{body})(?![A-Za-z0-9_])" if whole_word else f"(?:{body})"
            return ["-P", "-e", pattern], None
        args, stdin = _fixed(batch)
        return args + (["-w"] if whole_word else []), stdin
    return _only_matching(root, words, query, rev, _pathspec(exclude, own=own))


def literal_files(root: Path, literals: Iterable[str], rev: str | None, exclude: Iterable[str]) -> dict[str, set[str]]:
    """For each of `literals` (plain text), the tracked files outside `exclude` holding it."""
    return _only_matching(root, literals, _fixed, rev, _pathspec(exclude))


def _fixed(batch: list[str]) -> tuple[list[str], str]:
    """A batch as fixed strings on stdin."""
    return ["-F", "-f", "-"], "\n".join(batch) + "\n"


def _only_matching(root: Path, words: Iterable[str],
                   query: Callable[[list[str]], tuple[list[str], str | None]],
                   rev: str | None, spec: list[str]) -> dict[str, set[str]]:
    """Each matched text to the files holding it, from `git grep -o` over `words` in batches
    of ONLY_MATCHING_BATCH run side by side; `query` gives a batch's pattern arguments and stdin."""
    def run(batch: list[str]) -> bytes:
        args, stdin = query(batch)
        return _git(root, "grep", "-I", "-o", "--null", *args, *_at(rev), *spec, ok=(0, 1), stdin=stdin)
    out: dict[str, set[str]] = {}
    with ThreadPoolExecutor(GREP_WORKERS) as pool:
        try:
            for raw in pool.map(run, _batches(sorted(set(words)), most=ONLY_MATCHING_BATCH)):
                for line in raw.decode("utf-8", "replace").splitlines():
                    path, _, hit = line.partition("\0")
                    if rev not in (None, INDEX):
                        path = path.split(":", 1)[1] if ":" in path else path
                    out.setdefault(hit, set()).add(path)
        except BaseException:
            # A failed batch or an interrupt: drop the batches still queued, rather than wait
            # on each grep before the error reaches the caller.
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return out


@lru_cache(maxsize=4096)
def _holders(root: Path, word: str, rev: str, exclude: tuple[str, ...]) -> tuple[str, ...]:
    out = _git(root, "grep", "-I", "-l", "-w", "-F", "-e", word, rev, *_pathspec(exclude), ok=(0, 1))
    return tuple(line.split(":", 1)[1] for line in out.decode("utf-8", "replace").splitlines() if ":" in line)


def holders(root: Path, word: str, rev: str, exclude: Iterable[str]) -> list[str]:
    """The files outside `exclude` holding `word` as a whole word at `rev`; cached, since
    every mention citing one removed name asks the same question."""
    return list(_holders(root, word, rev, tuple(exclude)))


@lru_cache(maxsize=1024)
def imports(root: Path, module: str, rev: str, exclude: tuple[str, ...]) -> bool:
    """Whether the code at `rev` imports `module` by that name (`import httplib`, `from
    urllib import x`, `... as httplib`, `require('fs')`, `from 'fs'`): the evidence that a
    qualifier names another project's module rather than a variable or a config section.
    Without PCRE the answer is False, so the rule falls back to blocking."""
    if not _has_pcre(root):
        return False
    q = re.escape(module)
    # The module itself, at a line's start: `from django.conf import settings` imports an
    # object named settings from the repository's own package, never a module by that name.
    pattern = (rf"^\s*(?:import|from)\s+{q}(?![\w.])|\bimport\s+[\w.]+\s+as\s+{q}(?![\w])"
               rf"|require\(\s*['\"]{q}['\"]|from\s+['\"]{q}['\"]")
    out = _git(root, "grep", "-I", "-l", "-P", "-e", pattern, rev, *_pathspec(exclude), ok=(0, 1))
    return bool(out.strip())


# Files whose deletion takes no name out of the code: a working file or a fixture of data
# deleted whole. A name edited out of one that stays (a config key dropped) still counts.
# A data file renamed and edited (git's rename detection) still counts, since it may be a
# key dropped; git cannot tell that from a deletion beside a lookalike new file.
DATA_FILES = (".json", ".jsonl", ".ndjson", ".yaml", ".yml", ".toml", ".csv", ".tsv", ".txt")
CODE_DATA_NAMES = ("/cmakelists.txt",)  # data by extension, code by name


# The removal walk reads the newest SERIAL_FIRST commits alone, then splits what remains
# across this many git processes at most, never into slices under MIN_CHUNK commits,
# where a process's start-up outweighs its share.
MAX_WALKERS = 8
MIN_CHUNK = 2000
SERIAL_FIRST = 1000


def removals(root: Path, words: Iterable[str], exclude: Iterable[str], rev: str | None = WORKTREE,
             limit: int | None = None) -> dict[str, Change]:
    """For each word, the newest commit whose diff removed a line holding it, from code
    outside `exclude` and the files .gitattributes marks vendored or generated. Called
    only for words the code no longer has, so that commit is
    when the word left the code. A word absent from the result was never in the code.

    One unfiltered pass over history, matched here. `git log -G` builds every diff anyway
    and then runs its POSIX regex on each: one 200-word alternation took six minutes over
    a history that streams whole in four seconds. Words are name segments, so a removed
    line's identifier tokens are compared against them directly.

    A data file deleted whole (DATA_FILES) removes no name: docs often define vocabulary
    that only working files used, and deleting those files leaves the vocabulary standing.

    With `limit`, only the newest `limit` commits are read: a word never in the code would
    otherwise walk the whole history, which on a tree of hundreds of thousands of commits takes minutes."""
    start = _history_start(root, rev)
    if start is None or not words:
        return {}
    spec = _pathspec(exclude, own=True)
    claimed: dict[str, tuple[int, Change]] = {}
    lock, stop = threading.Lock(), threading.Event()
    # Most names left the code recently, so the newest SERIAL_FIRST commits are walked
    # alone first; listing the whole history to slice it costs CPython 96 seconds.
    first = SERIAL_FIRST if limit is None else min(SERIAL_FIRST, limit)
    seen = _walk(root, [*start, "-n", str(first)], spec, None, set(words), 0, claimed, lock, stop)
    pending = set(words) - set(claimed)
    if pending and seen >= first and (limit is None or limit > first):
        cap = [] if limit is None else ["-n", str(limit)]
        commits = _git(root, "rev-list", *cap, *start, *spec).decode().split()[first:]
        if commits:  # `git log --no-walk --stdin` given nothing walks HEAD instead
            _walk_slices(root, spec, commits, pending, claimed, lock, stop)
    return _mark_vendored(root, {w: change for w, (_, change) in claimed.items()})


def longer_than(root: Path, n: int, rev: str | None = WORKTREE) -> bool:
    """Whether the history up to `rev` holds more than `n` commits."""
    start = _history_start(root, rev)
    if start is None:
        return False
    return len(_git(root, "rev-list", "-n", str(n + 1), *start).split()) > n


def _mark_vendored(root: Path, dated: dict[str, Change]) -> dict[str, Change]:
    """`dated`, each change marked vendored where its commit also added the word in a file
    .gitattributes marks vendored or generated: the name moved into bundled code there,
    which the walk cannot see, since it reads only the repository's own files."""
    by_sha: dict[str, set[str]] = {}
    for w, c in dated.items():
        by_sha.setdefault(c.sha, set()).add(w)
    out = dict(dated)
    for sha, words in by_sha.items():
        raw = _git(root, "show", "--format=", "-U0", "--no-color", "--no-ext-diff", "--no-textconv", sha,
                   "--", *(f":(attr:{a})" for a in _NOT_OWN_ATTRS), ok=(0, 1))
        added = {w for line in raw.decode("utf-8", "replace").splitlines()
                 if line.startswith("+") and not line.startswith("+++") for w in WORD.findall(line)}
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
    with closing(_stream(root, "log", *revs, "--format=%x00%H %cs", "-p", "-M", "-U0", "--no-color", "--no-textconv",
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
                skip = path.endswith(DATA_FILES) and not path.endswith(CODE_DATA_NAMES)
            elif line.startswith("@@"):
                in_hunk = True
            elif in_hunk and not skip and line.startswith("-") and not COMMENT_LINE.match(line, 1):
                hits = set(WORD.findall(line)) & pending
                if hits:
                    with lock:
                        for w in hits:
                            if claimed.get(w, (k + 1,))[0] > k:
                                claimed[w] = (k, Change(sha, date))
                    pending -= hits
                    if not pending:
                        break
    return seen


def path_changes(root: Path, rev: str | None = WORKTREE) -> list[tuple[str, Change]]:
    """Every deleted or renamed path in history, newest first: (old path, change). A
    vendored file was still a file of this repository, so every path counts. Read with
    -z, so a path holding a space, quote or non-ASCII letter arrives verbatim."""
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
