"""The command line: argument parsing and exit codes only. Each verb hands a Scope to the
engine and a result to the reporter."""
from __future__ import annotations

import argparse
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import __version__, audit, fixture, report, resolve, scope
from .repo import RepoError, find_root

# A whole-repo audit past this many docs asks first when a person is at the terminal.
CONFIRM_ABOVE = 200


def _selector(a: argparse.Namespace, root: Path) -> scope.Scope:
    paths = []
    for p in a.paths:
        rel = Path(p).resolve().relative_to(root) if Path(p).resolve().is_relative_to(root) else Path(p)
        paths.append(rel.as_posix())
    return scope.Scope(tuple(paths), tuple(a.only), tuple(a.exclude))


def cmd_audit(a: argparse.Namespace) -> int:
    root = find_root(Path(a.root or ".").resolve())
    sel = _selector(a, root)
    _, docs = audit.plan(root, sel)
    if a.plan:
        print(f"gage audit would read {len(docs)} docs under {root}")
        return 0
    if sel.is_whole_repo() and not a.all:
        if not sys.stdin.isatty():
            print("gage: a whole-repository audit needs --all when no terminal is attached; "
                  "name paths or pass --only to narrow it", file=sys.stderr)
            return 2
        if len(docs) > CONFIRM_ABOVE:
            answer = input(f"Audit all {len(docs)} docs under {root}? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                print("Stopped before reading anything.")
                return 1
    result = audit.run(root, sel, noisy=a.noisy)
    print(report.as_json(result) if a.json else report.text(result))
    return 0


def cmd_selftest(_: argparse.Namespace) -> int:
    """Run the audit on the planted-drift fixture; any miss or extra is a failure."""
    def pairs(rows: list, keep: Callable[[resolve.Finding], bool]) -> set[tuple[str, str]]:
        return {(f.mention.doc, f.mention.text) for f in rows if keep(f)}

    with tempfile.TemporaryDirectory() as d:
        root = fixture.build(Path(d))
        plain = audit.run(root, scope.Scope()).findings
        loud = audit.run(root, scope.Scope(), noisy=True).findings
        narrowed = audit.run(root, scope.Scope(exclude=("i18n/**",))).findings
    checks = [
        ("drift", pairs(plain, lambda f: f.certain), fixture.EXPECTED_DRIFT),
        ("never in the repository", pairs(plain, lambda f: f.kind.startswith("unknown")), fixture.EXPECTED_UNKNOWN),
        ("built at runtime", pairs(plain, lambda f: f.kind == "generated-name"), fixture.EXPECTED_GENERATED),
        ("--noisy prose", pairs(loud, lambda f: f.mention.noisy), fixture.EXPECTED_NOISY),
        ("--exclude i18n/**", pairs(narrowed, lambda f: f.certain),
         {e for e in fixture.EXPECTED_DRIFT if not e[0].startswith("i18n/")}),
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
    a.add_argument("--root", help="start the repository search here (default: the current directory)")
    a.set_defaults(fn=cmd_audit)
    s = sub.add_parser("selftest", help="run on a built-in repository with planted drift")
    s.set_defaults(fn=cmd_selftest)
    return p


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    try:
        return int(a.fn(a))
    except RepoError as e:
        print(f"gage: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ngage: stopped; nothing was written.", file=sys.stderr)
        return 130
