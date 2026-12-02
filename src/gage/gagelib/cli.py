"""The command line: argument parsing and exit codes only. Each verb hands a Scope to the
engine and a result to the reporter.

Exit codes: 0 ran clean, or found drift without --fail-on-drift; 1 found drift with
--fail-on-drift, a check that blocks, or a failed selftest; 2 a usage or repository error;
3 declined at the confirmation prompt; 130 interrupted."""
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


def _repo_paths(a: argparse.Namespace, root: Path) -> list[str]:
    """The given paths, repository-relative. A relative path is read from `--root` when one
    is given, as `git -C` reads it, and from the current directory otherwise."""
    start = Path(a.root).resolve() if a.root else Path.cwd()
    paths = []
    for p in a.paths:
        full = (start / p).resolve()
        if not full.is_relative_to(root):
            raise UsageError(f"{p} is outside the repository at {root}")
        paths.append(full.relative_to(root).as_posix())
    return paths


def _selector(a: argparse.Namespace, root: Path) -> scope.Scope:
    return scope.Scope(tuple(_repo_paths(a, root)), tuple(a.only), tuple(a.exclude), history=a.history)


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
            raise UsageError("a whole-repository audit needs --all when no terminal is attached; "
                             "name paths or pass --only to narrow it")
        if len(docs) > CONFIRM_ABOVE and not _confirm(f"Audit all {len(docs)} docs under {root}? [y/N] "):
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


LABELS = {"doc": "read", "history": "history", "ignored": "ignored", "third-party": "third-party",
          "not-doc": "not a doc"}


def _deciding_dir(doc: str, kind: str) -> str:
    """The topmost directory whose own verdict is `kind`, so a summary groups `blog/2024/`
    and `blog/2025/` under `blog/`; the doc itself when no directory decides."""
    parts = doc.split("/")
    for i in range(1, len(parts)):
        d = "/".join(parts[:i])
        if scope.place(scope.probe(d)).kind == kind:
            return d + "/"
    return doc


def cmd_scope(a: argparse.Namespace) -> int:
    """With no paths: the built-in rules, and what they and the attributes leave out here.
    With paths: each doc under them, whether `gage audit PATH` reads it, and the rule that
    decided."""
    root = find_root(Path(a.root or ".").resolve())
    tracked = repo.tracked(root)
    paths = _repo_paths(a, root)
    if paths:
        sel = scope.Scope(tuple(paths), history=a.history)
        docs = [t for t in tracked if t.lower().endswith(scope.DOC_SUFFIXES)
                and any(p == "." or t == p or t.startswith(p.rstrip("/") + "/") for p in paths)]
        extra = [p for p in paths if p not in tracked and Path(root, p).is_file()]
        attrs = repo.attributes(root, scope.attr_paths(docs, sel) + extra, scope.ATTRIBUTES)
        read = set(scope.select(docs, sel, attrs)[0])
        if not docs and not extra:
            print("No docs under " + ", ".join(paths))
        for t in [*docs, *extra]:
            v = scope.place(t, attrs.get(t))
            if t in extra:
                print(f"{LABELS[v.kind]:<12} {t} (untracked; a run reads only tracked files)  {v.rule}")
            elif t in read and v.kind != "doc":
                why = "--history" if v.kind == "history" and a.history else "named on the command line"
                print(f"{'read':<12} {t}  {why}; a whole-repository run leaves it out: {v.rule}")
            else:
                print(f"{LABELS[v.kind]:<12} {t}  {v.rule}")
        return 0
    docs = [t for t in tracked if t.lower().endswith(scope.DOC_SUFFIXES)]
    attrs = repo.attributes(root, docs, scope.ATTRIBUTES)
    kinds: dict[str, list[str]] = {}
    for d in docs:
        kinds.setdefault(scope.place(d, attrs.get(d)).kind, []).append(d)
    print("# Built-in rules, approximately, in .gitattributes form. Gage matches them ignoring case.\n"
          "# Override one for a repository in .gitattributes, or for every repository in git's\n"
          "# user attributes file (~/.config/git/attributes): `blog/** -gage-history` reads a\n"
          "# blog, `examples/** gage-ignore` leaves a directory out.")
    print("\n".join(scope.builtin_rules()))
    print(f"\nHere, of {len(docs)} docs: " + ", ".join(
        f"{len(kinds.get(k, []))} {LABELS[k]}" for k in ("doc", *scope.LEFT_OUT)))
    for k in scope.LEFT_OUT:
        groups: dict[str, int] = {}
        for d in kinds.get(k, []):
            head = _deciding_dir(d, k)
            groups[head] = groups.get(head, 0) + 1
        for head, n in sorted(groups.items()):
            print(f"  {LABELS[k]:<12} {head}{f' ({n} docs)' if head.endswith('/') else ''}")
    print("\n`gage scope PATH` shows the rule that decided each doc under PATH.")
    return 0


def cmd_selftest(_: argparse.Namespace) -> int:
    """Run the audit on the planted-drift fixture; any miss or extra is a failure."""
    def pairs(rows: Iterable[resolve.Finding], keep: Callable[[resolve.Finding], bool]) -> set[tuple[str, str]]:
        return {(f.mention.doc, f.mention.text) for f in rows if keep(f)}

    with tempfile.TemporaryDirectory() as d:
        root = fixture.build(Path(d))
        plain = audit.run(root, scope.Scope()).findings
        loud = audit.run(root, scope.Scope(), noisy=True).findings
        narrowed = audit.run(root, scope.Scope(exclude=("i18n/**",))).findings
        with_history = audit.run(root, scope.Scope(history=True)).findings
        base = repo.resolve_rev(root, "HEAD")
        flags = check.run(fixture.stage(root), base, repo.INDEX, scope.Scope()).flags
    checks: list[tuple[str, AbstractSet[tuple[str, ...]], AbstractSet[tuple[str, ...]]]] = [
        ("drift", pairs(plain, lambda f: f.certain), fixture.EXPECTED_DRIFT),
        ("never in the repository", pairs(plain, lambda f: f.kind.startswith("unknown")), fixture.EXPECTED_UNKNOWN),
        ("built at runtime", pairs(plain, lambda f: f.kind == "generated-name"), fixture.EXPECTED_GENERATED),
        ("bare file name", pairs(plain, lambda f: f.kind == "ambiguous-path"), fixture.EXPECTED_AMBIGUOUS),
        ("removal note", pairs(plain, lambda f: f.noted), fixture.EXPECTED_NOTED),
        ("--noisy prose", pairs(loud, lambda f: f.mention.noisy), fixture.EXPECTED_NOISY),
        ("--exclude i18n/**", pairs(narrowed, lambda f: f.certain),
         {e for e in fixture.EXPECTED_DRIFT if not e[0].startswith("i18n/")}),
        ("--history", pairs(with_history, lambda f: f.certain), fixture.EXPECTED_DRIFT | fixture.EXPECTED_HISTORY_DRIFT),
        ("check on a staged change", {(fl.finding.mention.doc, fl.finding.mention.text, fl.reason) for fl in flags},
         fixture.EXPECTED_CHECK),
    ]
    bad = [(name, want - have, have - want) for name, have, want in checks if have != want]
    for name, missed, extra in bad:
        print(f"selftest FAILED on {name}: missed {sorted(missed)}, extra {sorted(extra)}")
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
  gage selftest                       an offline smoke check of the install

`gage <command> -h` has that command's flags. The guide:
https://github.com/JACK-COM/homebrew-panoply/blob/main/docs/gage/README.md"""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gage", description="gage: catch docs that drifted from the code they describe.",
        epilog=EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-v", "--version", action="version", version=f"gage {__version__}")
    sub = p.add_subparsers(dest="verb", title="commands", metavar="<command>")
    a = sub.add_parser("audit", help="report docs that name code the repository no longer has")
    a.add_argument("paths", nargs="*", help="directories or files to audit (default: the whole repository)")
    a.add_argument("--only", action="append", default=[], metavar="GLOB", help="audit only docs matching GLOB")
    a.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="leave out docs matching GLOB")
    a.add_argument("--history", action="store_true", help="also read changelogs, release notes and blogs")
    a.add_argument("--noisy", action="store_true", help="also judge unmarked names in prose (never blocking)")
    a.add_argument("--json", action="store_true", help="print findings as JSON")
    a.add_argument("--plan", action="store_true", help="say what would be read, then stop")
    a.add_argument("--all", action="store_true", help="confirm a whole-repository audit without asking")
    a.add_argument("--fail-on-drift", action="store_true", help="exit 1 when any drift is found")
    a.add_argument("--root", help="start the repository search here (default: the current directory)")
    a.set_defaults(fn=cmd_audit)
    c = sub.add_parser("check", help="fail a change that makes a doc drift; staged work by default")
    c.add_argument("range", nargs="?", help="a..b, a...b (from their merge base, as a pull request) or a commit")
    c.add_argument("--staged", action="store_true", help="check staged work against HEAD (the default)")
    c.add_argument("--only", action="append", default=[], metavar="GLOB", help="check only docs matching GLOB")
    c.add_argument("--exclude", action="append", default=[], metavar="GLOB", help="leave out docs matching GLOB")
    c.add_argument("--history", action="store_true", help="also read changelogs, release notes and blogs")
    c.add_argument("--json", action="store_true", help="print flags as JSON")
    c.add_argument("--root", help="start the repository search here (default: the current directory)")
    c.set_defaults(fn=cmd_check, paths=[])
    sc = sub.add_parser("scope", help="which docs a run reads, and the rule that leaves each other one out")
    sc.add_argument("paths", nargs="*", help="explain the docs under these paths (default: the rules and a summary)")
    sc.add_argument("--history", action="store_true", help="explain as `gage audit --history` would read")
    sc.add_argument("--root", help="start the repository search here (default: the current directory)")
    sc.set_defaults(fn=cmd_scope)
    s = sub.add_parser("selftest", help="offline smoke check: a built-in repository with planted drift")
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
