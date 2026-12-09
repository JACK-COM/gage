"""`gage scope`: explain which docs a run reads and why, and write the attribute rules that
change it (`--mark`, `--edit`)."""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

from . import attrfile, audit, labels, picker, repo, report, scope
from .cliutil import UsageError, confirm, repo_path, repo_paths
from .wherecmd import judge_selection, where_terms
from .repo import find_root


def _repo_glob(raw: str, start: Path, root: Path) -> str:
    """A glob as typed, made repository-relative by the directory it was typed from. It is
    never resolved, which would drop a trailing slash and fold `..`."""
    if raw.startswith("/") or ".." in raw.split("/"):
        raise UsageError(f"{raw}: write a glob relative to the repository, without `..` or a leading /")
    here = start.resolve().relative_to(root).as_posix() if start.resolve() != root else ""
    return f"{here}/{raw.removeprefix('./')}" if here else raw.removeprefix("./")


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
    if ask and not confirm(f"Write {shown}? [y/N] "):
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
                rel = repo_path(raw, start, root)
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
    tracked = repo.tracked(root)
    audit.configure(root, tracked, None)
    docs = [t for t in tracked if scope.is_doc(t)]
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


def _where(a: argparse.Namespace, root: Path) -> int:
    """`gage scope [PATHS] --where KEY=VALUE`: the docs a run with the same flags selects,
    each doc in doubt with why, and the line every such run prints."""
    sel = scope.Scope(tuple(repo_paths(a, root)), history=a.history, where=where_terms(a))
    planned = audit.plan(root, sel)
    chosen = planned.selection
    if chosen is None:  # `plan` narrows whenever the scope has `--where` terms
        raise RuntimeError("--where gave no selection")
    judge_selection(root, sel, planned.tracked, chosen, a.allow_empty)
    print("\n".join(report.selection_lines(chosen)))
    for d in planned.docs:
        print(f"{'selected':<12} {d}")
    return 0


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
    if a.where and (a.edit or a.mark):
        raise UsageError("--where previews a selection; it does not go with --mark or --edit")
    if a.edit:
        return _edit(a, root)
    if a.mark:
        return _mark(a, root)
    if a.user or a.dry_run:
        raise UsageError("--user and --dry-run go with --mark or --edit")
    if a.where:
        return _where(a, root)
    if a.allow_empty:
        raise UsageError("--allow-empty goes with --where")
    tracked = repo.tracked(root)
    audit.configure(root, tracked, None)
    paths = repo_paths(a, root)
    if paths:
        sel = scope.Scope(tuple(paths), history=a.history)
        docs = [
            t
            for t in tracked
            if scope.is_doc(t)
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
    docs = [t for t in tracked if scope.is_doc(t)]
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
    _label_lines(root, tracked, [d for d in kinds.get("doc", [])])
    print("\n`gage scope PATH` shows the rule that decided each doc under PATH.")
    return 0


def _label_lines(root: Path, tracked: list[str], docs: list[str]) -> None:
    """The UI-label declarations: which files are catalogs and how which docs mark a label."""
    cats = labels.catalogs(root, tracked, None)
    marked, errors = labels.declared(root, docs, None)
    # Listing untracked files costs a walk of the work tree: only where it explains a miss.
    untracked = labels.untracked_catalogs(root) if marked and not cats.paths else []
    if not cats.paths and not marked and not errors:
        print("\nUI labels: none declared. To check the interface text docs cite against string catalogs,\n"
              "mark the catalogs and say how docs mark a label, in .gitattributes:\n"
              "  locale/en.po gage-catalog\n  docs/** gage-label=bold")
        return
    print(f"\nUI labels: {len(cats.paths)} catalog{'s' * (len(cats.paths) != 1)} (gage-catalog), "
          f"{cats.count:,} strings")
    for path in cats.paths[:10]:
        print(f"  catalog      {path}")
    if len(cats.paths) > 10:
        print(f"  ... and {len(cats.paths) - 10} more")
    by: dict[str, int] = {}
    for names in marked.values():
        key = ",".join(names)
        by[key] = by.get(key, 0) + 1
    for key, n in sorted(by.items()):
        print(f"  gage-label={key}: {n} doc{'s' * (n != 1)}")
    if untracked:
        print(f"  {report.untracked_line(untracked)}")
    elif marked and not cats.paths:
        print("  No file is marked gage-catalog, so every label reads as in no catalog.")
    if marked and (echoed := labels.echoes(root, tracked, None)):
        print(f"  {report.echo_line(echoed)}")
    for e in errors:
        print(f"  Not read as labels: {e}")
