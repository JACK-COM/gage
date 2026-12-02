"""The command line: argument parsing and exit codes only. Each verb hands a Scope to the
engine and a result to the reporter.

Exit codes: 0 ran clean (or drift found without --fail-on-drift), 1 drift found with
--fail-on-drift, a check that blocks, or a failed selftest, 2 a usage or repository error, 3 declined at the
confirmation prompt, 130 interrupted."""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from collections.abc import Callable, Iterable
from collections.abc import Set as AbstractSet
from pathlib import Path

from . import __version__, audit, check, fixture, repo, report, resolve, scope
from .repo import RepoError, find_root

# A whole-repo audit past this many docs asks first when a person is at the terminal.
CONFIRM_ABOVE = 200


class UsageError(RuntimeError):
    """A command line Gage cannot act on; the message is fit to print."""


def _selector(a: argparse.Namespace, root: Path) -> scope.Scope:
    paths = []
    for p in a.paths:
        full = (Path.cwd() / p).resolve()
        if not full.is_relative_to(root):
            raise UsageError(f"{p} is outside the repository at {root}")
        paths.append(full.relative_to(root).as_posix())
    return scope.Scope(tuple(paths), tuple(a.only), tuple(a.exclude))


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
    docs = planned[1]
    if a.plan:
        print(f"gage audit would read {len(docs)} docs under {root}")
        return 0
    if sel.is_whole_repo() and not a.all:
        if not sys.stdin.isatty():
            raise UsageError("a whole-repository audit needs --all when no terminal is attached; "
                             "name paths or pass --only to narrow it")
        if len(docs) > CONFIRM_ABOVE and not _confirm(f"Audit all {len(docs)} docs under {root}? [y/N] "):
            print("Stopped before reading anything.", file=sys.stderr)
            return 3
    result = audit.run(root, sel, noisy=a.noisy, planned=planned)
    print(report.as_json(result) if a.json else report.text(result))
    drifted = any(f.certain for f in result.findings)
    return 1 if a.fail_on_drift and drifted else 0


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # git's empty tree, for a first commit


def _ends(root: Path, spec: str | None, staged: bool) -> tuple[str, str]:
    """(base, head) for a check: staged work against HEAD by default; `a..b` from a to b;
    `a...b` from their merge base, as a pull request compares; a lone `a` from a to HEAD."""
    if staged or not spec:
        try:
            return repo.resolve_rev(root, "HEAD"), repo.INDEX
        except RepoError:
            return EMPTY_TREE, repo.INDEX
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
        raise UsageError(f"cannot read the range {a.range!r}: {e}") from e
    result = check.run(root, base, head, _selector(a, root))
    print(report.check_json(result) if a.json else report.check_text(result))
    return 1 if any(fl.blocking for fl in result.flags) else 0


def cmd_selftest(_: argparse.Namespace) -> int:
    """Run the audit on the planted-drift fixture; any miss or extra is a failure."""
    def pairs(rows: Iterable[resolve.Finding], keep: Callable[[resolve.Finding], bool]) -> set[tuple[str, str]]:
        return {(f.mention.doc, f.mention.text) for f in rows if keep(f)}

    with tempfile.TemporaryDirectory() as d:
        root = fixture.build(Path(d))
        plain = audit.run(root, scope.Scope()).findings
        loud = audit.run(root, scope.Scope(), noisy=True).findings
        narrowed = audit.run(root, scope.Scope(exclude=("i18n/**",))).findings
        base = repo.resolve_rev(root, "HEAD")
        flags = check.run(fixture.stage(root), base, repo.INDEX, scope.Scope()).flags
    checks: list[tuple[str, AbstractSet[tuple[str, ...]], AbstractSet[tuple[str, ...]]]] = [
        ("drift", pairs(plain, lambda f: f.certain), fixture.EXPECTED_DRIFT),
        ("never in the repository", pairs(plain, lambda f: f.kind.startswith("unknown")), fixture.EXPECTED_UNKNOWN),
        ("built at runtime", pairs(plain, lambda f: f.kind == "generated-name"), fixture.EXPECTED_GENERATED),
        ("--noisy prose", pairs(loud, lambda f: f.mention.noisy), fixture.EXPECTED_NOISY),
        ("--exclude i18n/**", pairs(narrowed, lambda f: f.certain),
         {e for e in fixture.EXPECTED_DRIFT if not e[0].startswith("i18n/")}),
        ("check on a staged change", {(fl.finding.mention.doc, fl.finding.mention.text, fl.reason) for fl in flags},
         fixture.EXPECTED_CHECK),
    ]
    bad = [(name, want - have, have - want) for name, have, want in checks if have != want]
    for name, missed, extra in bad:
        print(f"selftest FAILED on {name}: missed {sorted(missed)}, extra {sorted(extra)}")
    if not bad:
        print("selftest ok")
    return 1 if bad else 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gage", description="Finds documentation that no longer matches the code under it.")
    p.add_argument("--version", action="version", version=f"gage {__version__}")
    sub = p.add_subparsers(dest="verb", required=True)
    a = sub.add_parser("audit", help="report docs that name code the repository no longer has")
    a.add_argument("paths", nargs="*", help="directories or files to audit (default: the whole repository)")
    a.add_argument("--only", action="append", default=[], metavar="GLOB", help="audit only docs matching GLOB")
    a.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="leave out docs matching GLOB")
    a.add_argument("--noisy", action="store_true", help="also judge unmarked names in prose (never blocking)")
    a.add_argument("--json", action="store_true", help="print findings as JSON")
    a.add_argument("--plan", action="store_true", help="say what would be read, then stop")
    a.add_argument("--all", action="store_true", help="confirm a whole-repository audit without asking")
    a.add_argument("--fail-on-drift", action="store_true", help="exit 1 when any drift is found")
    a.add_argument("--root", help="start the repository search here (default: the current directory)")
    a.set_defaults(fn=cmd_audit)
    c = sub.add_parser("check", help="fail when a change makes the docs drift (staged work by default)")
    c.add_argument("range", nargs="?", help="a..b, a...b (from their merge base, as a pull request) or a commit")
    c.add_argument("--staged", action="store_true", help="check staged work against HEAD (the default)")
    c.add_argument("--only", action="append", default=[], metavar="GLOB", help="check only docs matching GLOB")
    c.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="leave out docs matching GLOB")
    c.add_argument("--json", action="store_true", help="print flags as JSON")
    c.add_argument("--root", help="start the repository search here (default: the current directory)")
    c.set_defaults(fn=cmd_check, paths=[])
    s = sub.add_parser("selftest", help="run on a built-in repository with planted drift")
    s.set_defaults(fn=cmd_selftest)
    return p


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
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
