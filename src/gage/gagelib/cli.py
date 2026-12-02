"""The command line: argument parsing and exit codes only. Each verb hands a Scope to the
engine and a result to the reporter.

Exit codes: 0 ran clean, or found drift without --fail-on-drift; 1 found drift with
--fail-on-drift, a check that blocks, or a failed selftest; 2 a usage or repository error;
3 declined at the confirmation prompt; 130 interrupted."""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from collections.abc import Callable, Iterable
from collections.abc import Set as AbstractSet
from pathlib import Path

from . import (
    __version__,
    attrfile,
    audit,
    check,
    fixture,
    picker,
    repo,
    report,
    resolve,
    scope,
)
from .repo import RepoError, find_root

# A whole-repo audit past this many docs asks first when a person is at the terminal.
CONFIRM_ABOVE = 200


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


def _selector(a: argparse.Namespace, root: Path) -> scope.Scope:
    return scope.Scope(
        tuple(_repo_paths(a, root)), tuple(a.only), tuple(a.exclude), history=a.history
    )


def _confirm(prompt: str) -> bool:
    """Ask on stderr, so a --json run piped to a file keeps clean output; no answer is no."""
    print(prompt, end="", file=sys.stderr, flush=True)
    try:
        return sys.stdin.readline().strip().lower() in ("y", "yes")
    except (EOFError, OSError):
        return False


def cmd_audit(a: argparse.Namespace) -> int:
    root = find_root(Path(a.root or ".").resolve())
    sel = _selector(a, root)
    planned = audit.plan(root, sel)
    _, docs, _ = planned
    if a.plan:
        print(f"gage audit would read {len(docs)} docs under {root}")
        return 0
    if sel.is_whole_repo() and not a.all:
        if not sys.stdin.isatty():
            raise UsageError(
                "a whole-repository audit needs --all when no terminal is attached; "
                "name paths or pass --only to narrow it"
            )
        if len(docs) > CONFIRM_ABOVE and not _confirm(
            f"Audit all {len(docs)} docs under {root}? [y/N] "
        ):
            print("Stopped before reading anything.", file=sys.stderr)
            return 3
    result = audit.run(root, sel, noisy=a.noisy, planned=planned)
    print(report.as_json(result) if a.json else report.text(result))
    drifted = any(f.certain for f in result.findings)
    return 1 if a.fail_on_drift and drifted else 0


def _ends(root: Path, spec: str | None, staged: bool) -> tuple[str, str]:
    """(base, head) for a check: staged work against HEAD by default; `a..b` from a to b;
    `a...b` from their merge base, as a pull request compares; a lone `a` from a to HEAD."""
    if staged or not spec:
        try:
            return repo.resolve_rev(root, "HEAD"), repo.INDEX
        except RepoError:
            return repo.empty_tree(root), repo.INDEX
    if "..." in spec:
        a, b = spec.split("...", 1)
        head = repo.resolve_rev(root, b or "HEAD")
        return repo.merge_base(root, repo.resolve_rev(root, a or "HEAD"), head), head
    if ".." in spec:
        a, b = spec.split("..", 1)
        return repo.resolve_rev(root, a or "HEAD"), repo.resolve_rev(root, b or "HEAD")
    return repo.resolve_rev(root, spec), repo.resolve_rev(root, "HEAD")


def cmd_check(a: argparse.Namespace) -> int:
    root = find_root(Path(a.root or ".").resolve())
    if a.staged and a.range:
        raise UsageError("give --staged or a range, not both")
    try:
        base, head = _ends(root, a.range, a.staged)
    except RepoError as e:
        raise UsageError(f"cannot check {a.range!r}: {e}") from e
    result = check.run(root, base, head, _selector(a, root))
    print(report.check_json(result) if a.json else report.check_text(result))
    return 1 if any(fl.blocking for fl in result.flags) else 0


LABELS = {
    "doc": "read",
    "history": "history",
    "ignored": "ignored",
    "third-party": "third-party",
    "not-doc": "not a doc",
}


def _deciding_dir(doc: str, kind: str) -> str:
    """The topmost directory whose own verdict is `kind`, so a summary groups `blog/2024/`
    and `blog/2025/` under `blog/`; the doc itself when no directory decides."""
    parts = doc.split("/")
    for i in range(1, len(parts)):
        d = "/".join(parts[:i])
        if scope.place(scope.probe(d)).kind == kind:
            return d + "/"
    return doc


EXPECTED_KIND = {"read": "doc", "history": "history", "ignore": "ignored"}


def _read_attrs(target: Path) -> str:
    try:
        return (
            target.read_bytes().decode("utf-8", "surrogateescape")
            if target.exists()
            else ""
        )
    except OSError as e:
        raise UsageError(f"cannot read {target}: {e.strerror}") from e


def _out(text: str) -> None:
    """Print text that may carry bytes from a file in another encoding, whatever the
    terminal's encoding; Python before 3.14 would raise on them."""
    safe = text.encode("utf-8", "backslashreplace")
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:  # a text-only stream, such as a test's
        print(safe.decode("utf-8"), end="")
        return
    sys.stdout.flush()
    buffer.write(safe)
    buffer.flush()


def _save(target: Path, text: str) -> None:
    """Write through a temporary file and a rename, so an interrupted write leaves the old
    file whole; a symlinked file is written where the link points, keeping the link. A new
    file gets the mode the umask gives, as an editor would make it, since a .gitattributes
    is shared."""
    real = target.resolve()
    tmp: str | None = None
    done = False
    try:
        real.parent.mkdir(parents=True, exist_ok=True)
        if real.exists():
            mode = real.stat().st_mode & 0o7777
        else:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        fd, tmp = tempfile.mkstemp(dir=real.parent, prefix=".gage-", suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8", "surrogateescape"))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, real)
        done = True
    except OSError as e:
        raise UsageError(f"cannot write {target}: {e.strerror}") from e
    finally:
        if tmp and not done:
            Path(tmp).unlink(missing_ok=True)


def _write_attrs(
    a: argparse.Namespace,
    root: Path,
    target: Path,
    set_to: dict[str, str],
    drop: set[str],
    ask: bool,
) -> int:
    """Show the change to `target` as a diff, then write it (after a yes, when `ask`).
    Afterwards ask git whether each rule in Gage's block, and each dropped one, now reads
    as chosen, since a deeper .gitattributes, info/attributes or the repository's own file
    (over the user's) can override the file Gage writes."""
    if target == root / ".gitattributes" and target.is_symlink():
        raise UsageError(
            ".gitattributes is a symbolic link, which git ignores; "
            "replace it with a file first"
        )
    old = _read_attrs(target)
    try:
        new = attrfile.edit(old, set_to, drop)
    except attrfile.AttrFileError as e:
        raise UsageError(f"{target}: {e}") from e
    if new == old:
        print("Nothing to change.")
        return 0
    shown = (
        str(target.relative_to(root)) if target.is_relative_to(root) else str(target)
    )
    _out(attrfile.diff(old, new, shown))
    if a.dry_run:
        print("Dry run: nothing written.")
        return 0
    if ask and not _confirm(f"Write {shown}? [y/N] "):
        print("Stopped; nothing written.", file=sys.stderr)
        return 3
    if _read_attrs(target) != old:
        raise UsageError(f"{shown} changed while you chose; nothing written, so run it again")
    _save(target, new)
    print(
        f"Wrote {shown}."
        + (
            " Commit it so every run and teammate gets the same rules."
            if target == root / ".gitattributes"
            else ""
        )
    )
    globs = [pt for pt in set_to if attrfile.sample(pt) is None]
    if globs:
        _out(
            "A glob rule wins over every rule above it in Gage's block; "
            "check what they cover with `gage scope PATH`: " + ", ".join(globs) + "\n"
        )
    expect: dict[str, str] = {}
    for entry in attrfile.entries(new):
        sample = attrfile.sample(entry.pattern)
        if sample:
            expect[sample] = EXPECTED_KIND[entry.choice]
    for pattern in drop:
        sample = attrfile.sample(pattern)
        if sample:
            expect[sample] = scope.place(sample).kind
    got = repo.attributes(root, list(expect), scope.ATTRIBUTES)
    for path, want in expect.items():
        kind = scope.place(path, got.get(path)).kind
        if kind != want and not (want == "ignored" and kind == "third-party"):
            print(
                f"gage: {path} reads as {LABELS[kind]}, not {LABELS[want]}: another attributes file "
                f"overrides this one (`git check-attr -a {path}` shows what applies)",
                file=sys.stderr,
            )
    return 0


def _mark(a: argparse.Namespace, root: Path) -> int:
    """`gage scope PATH... --mark CHOICE`: write one line per path, as asked even when the
    built-in rule already agrees, or drop Gage's line for `default`."""
    if not a.paths:
        raise UsageError("--mark needs at least one path or pattern")
    patterns = []
    try:
        if a.user:
            target = repo.user_attributes_file(root)
            for p in a.paths:
                if (
                    "/" not in p.rstrip("/")
                    and not p.endswith("/")
                    and not attrfile.GLOB.search(p)
                ):
                    raise UsageError(
                        f"with --user, {p!r} names nothing: write `{p}/` for a directory "
                        f"at each repository's root, or `**/{p}/**` for one at any depth"
                    )
                patterns.append(
                    attrfile.pattern_for(
                        p, p.endswith("/"), is_glob=bool(attrfile.GLOB.search(p))
                    )
                )
        else:
            target = root / ".gitattributes"
            start = Path(a.root).resolve() if a.root else Path.cwd()
            for raw in a.paths:
                if attrfile.GLOB.search(raw) and not (start / raw).exists():
                    glob = _repo_glob(raw, start, root)
                    patterns.append(attrfile.pattern_for(glob, False, is_glob=True))
                    continue
                rel = _repo_path(raw, start, root)
                full = root / rel
                if full.exists():
                    patterns.append(attrfile.pattern_for(rel, full.is_dir()))
                else:
                    raise UsageError(
                        f"{raw} does not exist here; give a glob (`docs/*/blog/**`) to write "
                        "a pattern for paths that may appear later"
                    )
    except attrfile.AttrFileError as e:
        raise UsageError(str(e)) from e
    if a.mark == "default":
        return _write_attrs(a, root, target, {}, set(patterns), ask=False)
    return _write_attrs(
        a, root, target, {pt: a.mark for pt in patterns}, set(), ask=False
    )


def _pick(rows: list[picker.Row]) -> bool:
    """The curses list where the terminal can run it, else the numbered prompt."""
    if os.environ.get("TERM", "dumb") == "dumb":
        return picker.pick_prompt(rows)
    try:
        import curses
    except ImportError:  # some Windows Pythons ship without curses
        return picker.pick_prompt(rows)
    os.environ.setdefault("ESCDELAY", "25")  # Esc quits at once, not after a one-second wait
    try:
        return picker.pick_curses(rows)
    except curses.error:  # a terminal curses cannot drive
        return picker.pick_prompt(rows)


def _edit(a: argparse.Namespace, root: Path) -> int:
    """`gage scope --edit`: pick choices in a list, review the diff, then write."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise UsageError(
            "--edit needs a terminal; use `gage scope PATH --mark CHOICE` in scripts"
        )
    target = repo.user_attributes_file(root) if a.user else root / ".gitattributes"
    try:
        existing = attrfile.entries(_read_attrs(target))
    except attrfile.AttrFileError as e:
        raise UsageError(f"{target}: {e}") from e
    docs = [t for t in repo.tracked(root) if t.lower().endswith(scope.DOC_SUFFIXES)]
    found = picker.candidates(docs)
    attrs = repo.attributes(
        root, [scope.probe(c) if d else c for c, d in found], scope.ATTRIBUTES
    )
    skipped: list[str] = []
    rows = picker.build_rows(
        docs,
        lambda probe: scope.place(probe, attrs.get(probe)).kind,
        existing,
        found,
        skipped,
    )
    for reason in skipped:
        print(f"gage: left out of the list: {reason}", file=sys.stderr)
    if not rows:
        print("No docs to choose for.")
        return 0
    go = _pick(rows)
    if not go:
        print("Stopped; nothing written.", file=sys.stderr)
        return 3
    set_to, drop = picker.changes(rows, existing)
    return _write_attrs(a, root, target, set_to, drop, ask=True)


def cmd_scope(a: argparse.Namespace) -> int:
    """With no paths: the built-in rules, and what they and the attributes leave out here.
    With paths: each doc under them, whether `gage audit PATH` reads it, and the rule that
    decided. `--mark` and `--edit` change the rules."""
    root = find_root(Path(a.root or ".").resolve())
    if a.edit and (a.paths or a.mark or a.history):
        raise UsageError(
            "--edit chooses in a list; give it no paths, --mark or --history"
        )
    if a.mark and a.history:
        raise UsageError("--history explains; it does not go with --mark")
    if a.edit:
        return _edit(a, root)
    if a.mark:
        return _mark(a, root)
    if a.user or a.dry_run:
        raise UsageError("--user and --dry-run go with --mark or --edit")
    tracked = repo.tracked(root)
    paths = _repo_paths(a, root)
    if paths:
        sel = scope.Scope(tuple(paths), history=a.history)
        docs = [
            t
            for t in tracked
            if t.lower().endswith(scope.DOC_SUFFIXES)
            and any(
                p == "." or t == p or t.startswith(p.rstrip("/") + "/") for p in paths
            )
        ]
        extra = [p for p in paths if p not in tracked and Path(root, p).is_file()]
        attrs = repo.attributes(
            root, scope.attr_paths(docs, sel) + extra, scope.ATTRIBUTES
        )
        read = set(scope.select(docs, sel, attrs)[0])
        if not docs and not extra:
            print("No docs under " + ", ".join(paths))
        for t in [*docs, *extra]:
            v = scope.place(t, attrs.get(t))
            if t in extra:
                print(
                    f"{LABELS[v.kind]:<12} {t} (untracked; a run reads only tracked files)  {v.rule}"
                )
            elif t in read and v.kind != "doc":
                why = (
                    "--history"
                    if v.kind == "history" and a.history
                    else "named on the command line"
                )
                print(
                    f"{'read':<12} {t}  {why}; a whole-repository run leaves it out: {v.rule}"
                )
            else:
                print(f"{LABELS[v.kind]:<12} {t}  {v.rule}")
        return 0
    docs = [t for t in tracked if t.lower().endswith(scope.DOC_SUFFIXES)]
    attrs = repo.attributes(root, docs, scope.ATTRIBUTES)
    kinds: dict[str, list[str]] = {}
    for d in docs:
        kinds.setdefault(scope.place(d, attrs.get(d)).kind, []).append(d)
    print(
        "# Built-in rules, approximately, in .gitattributes form. Gage matches them ignoring case.\n"
        "# Override one for a repository in .gitattributes, or for every repository in git's\n"
        "# user attributes file (~/.config/git/attributes): `blog/** -gage-history` reads a\n"
        "# blog, `examples/** gage-ignore` leaves a directory out."
    )
    print("\n".join(scope.builtin_rules()))
    print(
        f"\nHere, of {len(docs)} docs: "
        + ", ".join(
            f"{len(kinds.get(k, []))} {LABELS[k]}" for k in ("doc", *scope.LEFT_OUT)
        )
    )
    for k in scope.LEFT_OUT:
        groups: dict[str, int] = {}
        for d in kinds.get(k, []):
            head = _deciding_dir(d, k)
            groups[head] = groups.get(head, 0) + 1
        for head, n in sorted(groups.items()):
            print(
                f"  {LABELS[k]:<12} {head}{f' ({n} docs)' if head.endswith('/') else ''}"
            )
    print("\n`gage scope PATH` shows the rule that decided each doc under PATH.")
    return 0


def cmd_selftest(_: argparse.Namespace) -> int:
    """Run the audit on the planted-drift fixture; any miss or extra is a failure."""

    def pairs(
        rows: Iterable[resolve.Finding], keep: Callable[[resolve.Finding], bool]
    ) -> set[tuple[str, str]]:
        return {(f.mention.doc, f.mention.text) for f in rows if keep(f)}

    with tempfile.TemporaryDirectory() as d:
        root = fixture.build(Path(d))
        plain = audit.run(root, scope.Scope()).findings
        loud = audit.run(root, scope.Scope(), noisy=True).findings
        narrowed = audit.run(root, scope.Scope(exclude=("i18n/**",))).findings
        with_history = audit.run(root, scope.Scope(history=True)).findings
        base = repo.resolve_rev(root, "HEAD")
        flags = check.run(fixture.stage(root), base, repo.INDEX, scope.Scope()).flags
    checks: list[
        tuple[str, AbstractSet[tuple[str, ...]], AbstractSet[tuple[str, ...]]]
    ] = [
        ("drift", pairs(plain, lambda f: f.certain), fixture.EXPECTED_DRIFT),
        (
            "never in the repository",
            pairs(plain, lambda f: f.kind.startswith("unknown")),
            fixture.EXPECTED_UNKNOWN,
        ),
        (
            "built at runtime",
            pairs(plain, lambda f: f.kind == "generated-name"),
            fixture.EXPECTED_GENERATED,
        ),
        (
            "bare file name",
            pairs(plain, lambda f: f.kind == "ambiguous-path"),
            fixture.EXPECTED_AMBIGUOUS,
        ),
        ("removal note", pairs(plain, lambda f: f.noted), fixture.EXPECTED_NOTED),
        (
            "--noisy prose",
            pairs(loud, lambda f: f.mention.noisy),
            fixture.EXPECTED_NOISY,
        ),
        (
            "--exclude i18n/**",
            pairs(narrowed, lambda f: f.certain),
            {e for e in fixture.EXPECTED_DRIFT if not e[0].startswith("i18n/")},
        ),
        (
            "--history",
            pairs(with_history, lambda f: f.certain),
            fixture.EXPECTED_DRIFT | fixture.EXPECTED_HISTORY_DRIFT,
        ),
        (
            "check on a staged change",
            {
                (fl.finding.mention.doc, fl.finding.mention.text, fl.reason)
                for fl in flags
            },
            fixture.EXPECTED_CHECK,
        ),
    ]
    bad = [
        (name, want - have, have - want) for name, have, want in checks if have != want
    ]
    for name, missed, extra in bad:
        print(
            f"selftest FAILED on {name}: missed {sorted(missed)}, extra {sorted(extra)}"
        )
    if not bad:
        print("selftest ok")
    return 1 if bad else 0


EXAMPLES = """\
examples:
  gage audit --all                    every doc's drift, with the commit that caused it
  gage audit docs/ --exclude 'i18n/**'
  gage check                          staged work: fails when it makes a doc false
  gage check origin/main...HEAD       a pull request against its target, for CI
  gage scope                          which docs a run leaves out, and how to change that
  gage scope blog/ --mark read        read a directory the built-in rules leave out
  gage scope --edit                   choose what to read in a list
  gage selftest                       an offline smoke check of the install

`gage <command> -h` has that command's flags. The guide:
https://github.com/JACK-COM/homebrew-panoply/blob/main/docs/gage/README.md"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gage",
        description="gage: catch docs that drifted from the code they describe.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("-v", "--version", action="version", version=f"gage {__version__}")
    sub = p.add_subparsers(dest="verb", title="commands", metavar="<command>")
    a = sub.add_parser(
        "audit", help="report docs that name code the repository no longer has"
    )
    a.add_argument(
        "paths",
        nargs="*",
        help="directories or files to audit (default: the whole repository)",
    )
    a.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="GLOB",
        help="audit only docs matching GLOB",
    )
    a.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="leave out docs matching GLOB",
    )
    a.add_argument(
        "--history",
        action="store_true",
        help="also read changelogs, release notes and blogs",
    )
    a.add_argument(
        "--noisy",
        action="store_true",
        help="also judge unmarked names in prose (never blocking)",
    )
    a.add_argument("--json", action="store_true", help="print findings as JSON")
    a.add_argument(
        "--plan", action="store_true", help="say what would be read, then stop"
    )
    a.add_argument(
        "--all",
        action="store_true",
        help="confirm a whole-repository audit without asking",
    )
    a.add_argument(
        "--fail-on-drift", action="store_true", help="exit 1 when any drift is found"
    )
    a.add_argument(
        "--root",
        help="start the repository search here (default: the current directory)",
    )
    a.set_defaults(fn=cmd_audit)
    c = sub.add_parser(
        "check", help="fail a change that makes a doc drift; staged work by default"
    )
    c.add_argument(
        "range",
        nargs="?",
        help="a..b, a...b (from their merge base, as a pull request) or a commit",
    )
    c.add_argument(
        "--staged",
        action="store_true",
        help="check staged work against HEAD (the default)",
    )
    c.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="GLOB",
        help="check only docs matching GLOB",
    )
    c.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="leave out docs matching GLOB",
    )
    c.add_argument(
        "--history",
        action="store_true",
        help="also read changelogs, release notes and blogs",
    )
    c.add_argument("--json", action="store_true", help="print flags as JSON")
    c.add_argument(
        "--root",
        help="start the repository search here (default: the current directory)",
    )
    c.set_defaults(fn=cmd_check, paths=[])
    sc = sub.add_parser(
        "scope",
        help="which docs a run reads, and the rule that leaves each other one out",
    )
    sc.add_argument(
        "paths",
        nargs="*",
        help="explain the docs under these paths (default: the rules and a summary)",
    )
    sc.add_argument(
        "--history",
        action="store_true",
        help="explain as `gage audit --history` would read",
    )
    sc.add_argument(
        "--mark",
        choices=("read", "history", "ignore", "default"),
        help="write a rule for the paths: read them, treat them as history, ignore them, "
        "or drop Gage's rule (default)",
    )
    sc.add_argument(
        "--edit",
        action="store_true",
        help="choose rules in an interactive list, then review and write",
    )
    sc.add_argument(
        "--user",
        action="store_true",
        help="write git's user attributes file, for every repository, instead of .gitattributes",
    )
    sc.add_argument(
        "--dry-run",
        action="store_true",
        help="show the change to the attributes file without writing",
    )
    sc.add_argument(
        "--root",
        help="start the repository search here (default: the current directory)",
    )
    sc.set_defaults(fn=cmd_scope)
    s = sub.add_parser(
        "selftest", help="offline smoke check: a built-in repository with planted drift"
    )
    s.set_defaults(fn=cmd_selftest)
    return p


def main(argv: list[str] | None = None) -> int:
    p = parser()
    a = p.parse_args(argv)
    if a.verb is None:
        p.print_help(sys.stderr)
        return 2
    try:
        return int(a.fn(a))
    except (RepoError, UsageError) as e:
        print(f"gage: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ngage: stopped; nothing was written.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        # The reader went away (`gage audit | head`); point stdout at nothing so the
        # interpreter's final flush cannot raise again.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
