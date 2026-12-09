"""The command line: argument parsing and exit codes only. Each verb hands a Scope to the
engine and a result to the reporter.

Exit codes: 0 ran clean, or found drift without --fail-on-drift; 1 found drift with
--fail-on-drift, a check that blocks, or a failed selftest; 2 a usage or repository error;
3 declined at the confirmation prompt; 130 interrupted."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from collections.abc import Set as AbstractSet
from dataclasses import replace
from pathlib import Path

from . import (
    __version__,
    audit,
    check,
    fixture,
    history,
    languagescmd,
    removalcache,
    repo,
    report,
    resolve,
    review,
    scope,
    structure,
    where,
)
from .cliutil import UsageError, confirm, repo_paths, unread_notes
from .repo import RepoError, find_root
from .scopecmd import cmd_scope
from .wherecmd import judge_selection, where_terms

# A whole-repo audit past this many docs asks first when a person is at the terminal.
CONFIRM_ABOVE = 200


def _selector(a: argparse.Namespace, root: Path) -> scope.Scope:
    return scope.Scope(
        tuple(repo_paths(a, root)), tuple(a.only), tuple(a.exclude), history=a.history, where=where_terms(a)
    )


def cmd_audit(a: argparse.Namespace) -> int:
    root = find_root(Path(a.root or ".").resolve())
    sel = _selector(a, root)
    targets: list[Path] = []
    for given in a.against:
        try:
            targets.append(audit.against_target(Path(given), root))
        except ValueError as e:
            raise UsageError(f"--against {given}: {e}") from e
    against = tuple(dict.fromkeys(targets))
    nested = repo.ignored_repositories(root)
    inner = scope.Scope((), sel.only, sel.exclude, history=sel.history, where=sel.where)
    also = tuple(nested) if a.nested else ()
    # Nested docs are read only when no paths are named; named paths say which docs to read.
    inner_plans = {d: audit.plan(root / d, inner, quiet=True) for d in also} if not sel.paths else {}
    planned = audit.plan(root, sel)
    for note in unread_notes(sel.paths, planned.tracked, root):
        print(note, file=sys.stderr)
    docs = planned.docs + [d + doc for d, p in inner_plans.items() for doc in p.docs]
    chosen = planned.selection
    for d, p in inner_plans.items():
        if chosen and p.selection:
            chosen = where.merge(chosen, p.selection, d)
    if chosen:
        judge_selection(root, sel, planned.tracked, chosen, a.allow_empty)
    if a.plan:
        print(f"gage audit would read {len(docs)} docs under {root}"
              + (f", resolved against {', '.join(map(str, against))} too" if against else ""))
        if chosen:
            print("\n".join(report.selection_lines(chosen) + [f"  {d}" for d in docs]))
        return 0
    if sel.is_whole_repo() and not a.all:
        if not sys.stdin.isatty():
            raise UsageError(
                "a whole-repository audit needs --all when no terminal is attached; "
                "name paths or pass --only to narrow it"
            )
        if len(docs) > CONFIRM_ABOVE and not confirm(
            f"Audit all {len(docs)} docs under {root}? [y/N] "
        ):
            print("Stopped before reading anything.", file=sys.stderr)
            return 3
    if nested and not a.nested:
        _nested_note(nested)
    result = audit.run(root, sel, noisy=a.noisy, planned=planned, also=also, against=against, comments=a.comments,
                       suspects=a.suspects)
    for d, p in inner_plans.items():
        result = audit.nest(result, audit.run(root / d, inner, noisy=a.noisy, planned=p), d)
    if chosen:
        result = replace(result, selection=chosen)
    print(report.as_json(result) if a.json else report.text(result, unknown=a.unknown))
    if result.findings and not a.json:
        print(f"\n{review.FOOTER}")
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


def _nested_note(nested: list[str]) -> None:
    shown = ", ".join(nested[:3]) + (f" and {len(nested) - 3} more" if len(nested) > 3 else "")
    print(f"gage: .gitignore leaves out {len(nested)} nested repositor{'y' if len(nested) == 1 else 'ies'} "
          f"({shown}); names only they hold read as drift or never seen. --nested reads them too.",
          file=sys.stderr)


def cmd_check(a: argparse.Namespace) -> int:
    root = find_root(Path(a.root or ".").resolve())
    if a.staged and a.range:
        raise UsageError("give --staged or a range, not both")
    try:
        base, head = _ends(root, a.range, a.staged)
    except RepoError as e:
        raise UsageError(f"cannot check {a.range!r}: {e}") from e
    sel = _selector(a, root)
    # Probed only on request: check runs in hooks and CI, where the note would be noise.
    result = check.run(root, base, head, sel, tuple(repo.ignored_repositories(root)) if a.nested else (),
                       comments=a.comments, full_history=a.full_history)
    if result.selection and not result.emptied:
        judge_selection(root, sel, repo.tracked(root, head), result.selection, a.allow_empty, rev=head)
    if result.emptied and a.allow_empty:
        print(f"gage: this change removes the last doc where {where.describe(sel.where)}, "
              "and --allow-empty passes it", file=sys.stderr)
        result = replace(result, emptied=False)
    if a.json and a.format not in ("text", "json"):
        raise UsageError(f"give --json or --format {a.format}, not both")
    form = "json" if a.json else a.format
    print({"json": report.check_json, "codequality": report.check_codequality, "junit": report.check_junit,
           "github": report.check_github, "text": report.check_text}[form](result))
    if result.flags and form in _TEXT_FORMS:
        print(f"\n{review.FOOTER}")
    if result.history_cut and form not in _TEXT_FORMS:  # the text report carries it; a CI log reads stderr
        print(f"gage: {report.window_note(result.history_cut)}", file=sys.stderr)
    if result.shallow is not None and form not in _TEXT_FORMS:
        print(f"gage: {report.shallow_note(result.shallow)}", file=sys.stderr)
    if result.refused and form not in _TEXT_FORMS:
        print(f"gage: {report.refused_note(result.refused)}", file=sys.stderr)
    return 1 if result.blocking else 0


# the formats that end in the text report, which carries the review footer and the window note
_TEXT_FORMS = ("text", "github")


def cmd_help(a: argparse.Namespace) -> int:
    print(review.TEXT)
    return 0


def cmd_cache(a: argparse.Namespace) -> int:
    """Fill the removal cache for the repository, so a later run reads no history."""
    where = removalcache.directory()
    if where is None:
        raise UsageError(f"{removalcache.ENV} is not set, so there is no cache to fill; "
                         f"set it to 1 or to a directory")
    root = find_root(Path(a.root or ".").resolve())
    started = time.time()
    try:
        n = history.fill(root, where, audit.OWN_CODE)
    except (sqlite3.Error, OSError) as e:
        print(f"gage: the removal cache in {where} could not be used ({e})", file=sys.stderr)
        return 2
    print(f"gage: the removal cache in {where} holds all {n:,} commits of this repository's history")
    if a.prune:
        # A failed prune leaves a filled cache, which a CI job must still save: warn only.
        try:
            dropped = history.prune(root, where, started)
        except (sqlite3.Error, OSError) as e:
            print(f"gage: could not prune the removal cache in {where} ({e})", file=sys.stderr)
            return 0
        if dropped:
            print(f"gage: dropped {dropped} older {'walk' if dropped == 1 else 'walks'} this run did not use")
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
        ("drift", pairs(plain, lambda f: f.certain and f.kind not in ("stale-param", "removed-label")), fixture.EXPECTED_DRIFT),
        (
            "stale docstring parameter",
            pairs(plain, lambda f: f.kind == "stale-param"),
            fixture.EXPECTED_STALE if structure.available() else set(),
        ),
        (
            "never in the repository",
            pairs(plain, lambda f: f.kind in ("unknown-name", "unknown-path")),
            fixture.EXPECTED_UNKNOWN,
        ),
        (
            "missing under a directory that exists",
            pairs(plain, lambda f: f.kind == "unknown-in-tree"),
            fixture.EXPECTED_IN_TREE,
        ),
        (
            "never a literal, but assembled",
            pairs(plain, lambda f: f.kind == "unknown-built"),
            fixture.EXPECTED_ASSEMBLED,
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
        ("UI label a catalog lost", pairs(plain, lambda f: f.kind == "removed-label"), fixture.EXPECTED_LABEL),
        ("UI label in no catalog", pairs(plain, lambda f: f.kind == "unknown-label"), fixture.EXPECTED_LABEL_UNKNOWN),
        (
            "--noisy prose",
            pairs(loud, lambda f: f.mention.noisy),
            fixture.EXPECTED_NOISY,
        ),
        (
            "--exclude i18n/**",
            pairs(narrowed, lambda f: f.certain and f.kind not in ("stale-param", "removed-label")),
            {e for e in fixture.EXPECTED_DRIFT if not e[0].startswith("i18n/")},
        ),
        (
            "--history",
            pairs(with_history, lambda f: f.certain and f.kind not in ("stale-param", "removed-label")),
            fixture.EXPECTED_DRIFT | fixture.EXPECTED_HISTORY_DRIFT,
        ),
        (
            "check on a staged change",
            {
                (fl.finding.mention.doc, fl.finding.mention.text, fl.reason)
                for fl in flags
            },
            fixture.EXPECTED_CHECK | (fixture.EXPECTED_CHECK_STALE if structure.available() else set()),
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
  gage scope --where category=guides  the docs whose front matter says category: guides
  gage selftest                       an offline smoke check of the install
  gage help review                    for an agent: turn findings into a review

`gage <command> -h` has that command's flags. The guide:
https://github.com/JACK-COM/homebrew-panoply/blob/main/docs/gage/README.md"""


def _where_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--where",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="only docs whose front matter (the YAML block between --- lines at the top) has "
        "KEY set to VALUE, or a list holding it; repeat a key to accept more values, add keys "
        "to require each. Values match as written: `on` is the text on, never true",
    )
    p.add_argument(
        "--allow-empty",
        action="store_true",
        help="with --where, pass with a notice when nothing is selected, rather than fail",
    )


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
        help="also judge unmarked dotted, snake_case and camelCase names in prose (never blocking)",
    )
    a.add_argument(
        "--suspects",
        action="store_true",
        help="also list doc lines citing a live name whose definition changed after the line was written "
        "(needs ast-grep; never blocking)",
    )
    a.add_argument(
        "--no-comments",
        dest="comments",
        action="store_false",
        help="leave out code comments and docstrings, which are read when ast-grep is installed: "
             "their backticked names and their parameter lists",
    )
    a.add_argument(
        "--unknown",
        action="store_true",
        help="list names never in this repository (other systems' names, typos); counted otherwise",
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
        "--nested",
        action="store_true",
        help="also audit repositories nested in this one that .gitignore leaves out, and read "
        "their tracked code and history for this repository's docs; --only and --exclude apply "
        "inside each",
    )
    a.add_argument(
        "--against",
        metavar="DIR",
        action="append",
        default=[],
        help="also resolve the docs' names and paths against another repository's code and "
        "history, or a plain directory's files (an installed package, never dated), for docs "
        "that describe code kept there; repeat for several; a path both hold reads as this "
        "repository's, and --only and --exclude apply here only",
    )
    a.add_argument(
        "--fail-on-drift", action="store_true", help="exit 1 when any drift is found"
    )
    _where_flags(a)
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
        "--full-history",
        action="store_true",
        help=f"date a name an added line cites through all history, not only the newest "
        f"{check.CHECK_HISTORY:,} commits; a name removed earlier otherwise warns instead of blocking",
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
    c.add_argument(
        "--no-comments",
        dest="comments",
        action="store_false",
        help="leave out code comments and docstrings, which are read when ast-grep is installed: "
             "their backticked names and their parameter lists",
    )
    c.add_argument("--json", action="store_true", help="print flags as JSON (--format json)")
    c.add_argument(
        "--format",
        choices=("text", "json", "codequality", "junit", "github"),
        default="text",
        help="how to print: text, json, a GitLab Code Quality report, JUnit XML for other CI systems, "
             "or GitHub Actions notes on a pull request's diff, followed by the text report",
    )
    c.add_argument(
        "--nested",
        action="store_true",
        help="also read the code and history of repositories nested in this one that "
        ".gitignore leaves out, for this change's docs; their own docs are not checked",
    )
    c.add_argument(
        "--root",
        help="start the repository search here (default: the current directory)",
    )
    _where_flags(c)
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
    _where_flags(sc)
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
    c = sub.add_parser(
        "cache", help=f"read the history the removal cache lacks, so later runs and CI jobs start warm ({removalcache.ENV})"
    )
    c.add_argument("--root", help="start the repository search here (default: the current directory)")
    c.add_argument("--prune", action="store_true",
                   help="then drop every walk this run did not use: one left by an older scope, "
                        ".gitattributes setting or Gage version, which otherwise stays 30 days; run it "
                        "where no other gage uses the same cache")
    c.set_defaults(fn=cmd_cache)
    languagescmd.add_parser(sub)
    s = sub.add_parser(
        "selftest", help="offline smoke check: a built-in repository with planted drift"
    )
    s.set_defaults(fn=cmd_selftest)
    h = sub.add_parser("help", help="guidance on a topic: review (turning findings into a review)")
    h.add_argument("topic", choices=("review",))
    h.set_defaults(fn=cmd_help)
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
