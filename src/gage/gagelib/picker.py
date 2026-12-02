"""`gage scope --edit`: choose, per directory or file, whether a run reads its docs, treats
them as history, or ignores them. The model is pure and tested; the two front ends (a
curses list, and a numbered prompt where curses or a terminal is missing) only move a
cursor and cycle choices.

A row's built-in choice is what the rules give with no attribute set; its current choice is
what git reports now. Choosing the built-in choice writes nothing; any other choice writes
one line in Gage's block of the attributes file."""
from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass

from . import attrfile, scope

CHOICES = ("read", "history", "ignore")
KIND_TO_CHOICE = {"doc": "read", "history": "history", "ignored": "ignore", "third-party": "ignore"}
# Directories shallower than this are offered whatever they hold; deeper ones only when the
# built-in rules leave them out, so a repository with thousands of docs stays a short list.
DEPTH = 2


@dataclass
class Row:
    path: str        # what the list shows: a directory with a trailing slash, or a file
    pattern: str     # the attributes pattern a choice is written under
    builtin: str | None  # the choice the built-in rules give; None for a glob, which covers many
    current: str     # the choice in force now
    choice: str      # the choice being made

    def options(self) -> tuple[str, ...]:
        """A row with no built-in choice (a glob, or a pattern only the block names) can also
        go back to `default`, which drops Gage's line for it."""
        return CHOICES if self.builtin is not None else (*CHOICES, "default")

    def cycle(self) -> None:
        opts = self.options()
        self.choice = opts[(opts.index(self.choice) + 1) % len(opts)]


def candidates(docs: list[str]) -> list[tuple[str, bool]]:
    """(path, is_dir) worth offering: directories holding docs down to DEPTH, and below it
    the topmost directory or file the built-in rules leave out."""
    dirs: set[str] = set()
    files: set[str] = set()
    for doc in docs:
        parts = doc.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            left_out = scope.place(scope.probe(d)).kind != "doc"
            if i <= DEPTH or left_out:
                dirs.add(d)
            if left_out:
                break  # the topmost directory left out speaks for everything under it
        else:
            if scope.place(doc).kind != "doc":
                files.add(doc)
    out = {**{d: True for d in dirs}, **{f: False for f in files}}
    return sorted(out.items())


def build_rows(docs: list[str], current: Callable[[str], str], existing: list[attrfile.Entry],
               found: list[tuple[str, bool]] | None = None,
               skipped: list[str] | None = None) -> list[Row]:
    """Rows for the candidates (`found`, when already computed) and for every pattern
    already in Gage's block. `current` gives the kind in force for a probe path, as git
    reports it. A path no attributes line can name is left out, with the reason appended
    to `skipped`."""
    rows = []
    for path, is_dir in (found if found is not None else candidates(docs)):
        probe = scope.probe(path) if is_dir else path
        try:
            pattern = attrfile.pattern_for(path, is_dir)
        except attrfile.AttrFileError as e:
            if skipped is not None:
                skipped.append(str(e))
            continue
        rows.append(Row(path + ("/" if is_dir else ""), pattern,
                        KIND_TO_CHOICE[scope.place(probe).kind], KIND_TO_CHOICE[current(probe)], ""))
    seen = {r.pattern for r in rows}
    for entry in existing:
        if entry.pattern not in seen:
            rows.append(Row(entry.pattern, entry.pattern, None, entry.choice, ""))
    for r in rows:
        r.choice = r.current
    return rows


def changes(rows: list[Row], existing: list[attrfile.Entry]) -> tuple[dict[str, str], set[str]]:
    """(patterns to set, patterns to drop from the block) for the rows whose choice
    changed. Returning to the built-in choice drops Gage's line when Gage wrote one; when a
    rule outside the block decides instead, an explicit line overrides it."""
    written = {e.pattern for e in existing}
    set_to: dict[str, str] = {}
    drop: set[str] = set()
    for r in rows:
        if r.choice == r.current:
            continue
        if r.choice == "default" or (r.choice == r.builtin and r.pattern in written):
            drop.add(r.pattern)
        else:
            set_to[r.pattern] = r.choice
    return set_to, drop


def _line(r: Row, width: int) -> str:
    note = "" if r.builtin is None or r.choice == r.builtin else f"  (built-in: {r.builtin})"
    mark = "*" if r.choice != r.current else " "
    return f"{mark}[{r.choice:<7}] {r.path:<{width}}{note}"


HELP = ("Space or Enter cycles read / history / ignore (and default, for a pattern only the block names); "
        "w reviews and writes; q quits without writing.")


def pick_curses(rows: list[Row]) -> bool:
    """Run the curses list over `rows`, changing their choices. True when the person asked to
    write, False when they quit."""
    import curses

    def put(win: curses.window, y: int, text: str, attr: int = 0) -> None:
        try:
            win.addnstr(y, 0, text, max(1, win.getmaxyx()[1] - 1), attr)
        except curses.error:  # off a terminal too small to hold the line
            pass

    def ui(win: curses.window) -> bool:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        pos, top = 0, 0
        width = max(len(r.path) for r in rows)
        while True:
            h, _w = win.getmaxyx()
            body = max(1, h - 3)
            top = min(max(top, pos - body + 1), pos)
            win.erase()
            if h < 4:
                put(win, 0, "Terminal too small; enlarge it, or press q.")
            else:
                put(win, 0, HELP)
                put(win, 1, "* marks a change; unmarked rows stay as they are.", curses.A_DIM)
                for i, r in enumerate(rows[top:top + body]):
                    put(win, i + 2, _line(r, width), curses.A_REVERSE if top + i == pos else 0)
            win.refresh()
            key = win.getch()
            if key in (curses.KEY_UP, ord("k")):
                pos = max(0, pos - 1)
            elif key in (curses.KEY_DOWN, ord("j")):
                pos = min(len(rows) - 1, pos + 1)
            elif key in (ord(" "), curses.KEY_ENTER, 10, 13):
                rows[pos].cycle()
            elif key in (ord("w"), ord("W")):
                return True
            elif key in (ord("q"), ord("Q"), 27):
                return False

    if not rows:
        return False
    return curses.wrapper(ui)


def pick_prompt(rows: list[Row], read: Callable[[], str] | None = None,
                out: Callable[[str], None] | None = None) -> bool:
    """The same choice as a numbered list, for a terminal without curses: `3=h 5=r` sets rows
    3 and 5; an empty line reviews and writes; `q` quits."""
    read = read or (lambda: sys.stdin.readline())
    out = out or (lambda s: print(s, file=sys.stderr))
    if not rows:
        return False
    width = max(len(r.path) for r in rows)
    letters = {c[0]: c for c in (*CHOICES, "default")}
    while True:
        for i, r in enumerate(rows, 1):
            out(f"{i:>3} {_line(r, width)}")
        out("Set rows as N=r|h|i|d (read, history, ignore, default for a block-only pattern), e.g. `3=h 5=r`; "
            "empty line to review and write; q to quit.")
        answer = read()
        if not answer or answer.strip().lower() == "q":  # end of input, or q
            return False
        if not answer.strip():
            return True
        for token in answer.split():
            n, _, c = token.partition("=")
            if (n.isascii() and n.isdigit() and 1 <= int(n) <= len(rows) and c[:1].lower() in letters
                    and letters[c[:1].lower()] in rows[int(n) - 1].options()):
                rows[int(n) - 1].choice = letters[c[:1].lower()]
            else:
                out(f"Skipped {token!r}: give a row number, =, and r, h or i (d for a block-only pattern).")
