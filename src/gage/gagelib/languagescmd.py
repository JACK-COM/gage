"""`gage languages`: the languages Gage reads comments in, and the rows a user adds.

A user's rows live in the top-level `languages` section of the Panoply settings, which
every piece taking the language table reads, so a language added here reaches them all.
Writes go through the settings module's lock and refuse an unreadable settings file."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import _languages as table
from . import _settings as settings
from . import structure
from .cliutil import UsageError


def _source(lang: str) -> str:
    if lang not in table.USER:
        return "built-in"
    return "yours, replacing the built-in row" if lang in table.LANGUAGES else "yours"


def _list() -> int:
    for lang, row in sorted(table.ROWS.items()):
        exts = ", ".join(f".{e}" for e in row["ext"]) or "(no extension left)"
        print(f"{lang:12} {exts}  ({_source(lang)})")
    for f in table.FINDINGS:
        print(f"note: {f}")
    print(f"Your rows live in {settings.path()} under `languages`; `gage languages add` writes them.")
    if not structure.available():
        print("ast-grep is not installed, so no language's comments are read.")
    return 0


def _read_rows(raw: str) -> dict[str, Any]:
    try:
        text = sys.stdin.read() if raw == "-" else Path(raw).read_text(encoding="utf-8")
        rows = json.loads(text)
    except (OSError, ValueError) as e:
        raise UsageError(f"{raw}: {e}") from None
    if not isinstance(rows, dict) or not rows:
        raise UsageError(f"{raw}: expected a JSON object of rows keyed by language, such as "
                         '{"zig": {"ext": ["zig"], "name": {"value": ["identifier"]}}}')
    return rows


def _check(lang: str, row: dict[str, Any]) -> list[str]:
    bad: list[str] = table.check_row(lang, row, row.get("sample"))
    return bad


def _add(raw: str, dry_run: bool) -> int:
    given = _read_rows(raw)
    rows, findings = table.user_rows({"languages": given})
    if findings:
        raise UsageError("nothing was written:\n  " + "\n  ".join(f.removesuffix("; the row is ignored")
                                                                for f in findings))
    if structure.available():
        bad = [b for lang, row in rows.items() for b in _check(lang, row)]
        if bad:
            print("gage: nothing was written; ast-grep's reading of the rows:", *bad, sep="\n  ", file=sys.stderr)
            return 1
        unsampled = sorted(lang for lang, row in rows.items() if "sample" not in row)
        if unsampled:
            print(f"Checked that ast-grep accepts every rule; {', '.join(unsampled)} carry no `sample`, "
                  "so what the rules find went unchecked.")
    else:
        print("ast-grep is not installed, so the rules went unchecked; run `gage languages check` once it is.")
    current = {lang: table.ROWS[lang] for lang in table.USER}
    for f in table.merge({**current, **rows})[2]:
        if any(f.startswith(f"languages.{lang}:") for lang in rows):
            print(f"note: {f}")
    if dry_run:
        print(json.dumps({"languages": given}, indent=2))
        return 0

    def change(data: dict[str, Any], found: list[str]) -> dict[str, Any] | None:
        if settings.unreadable(found):
            raise UsageError(f"{found[0]}; fix or remove it first, since writing over it would lose every "
                             "piece's settings")
        old = data.get("languages")
        section: dict[str, Any] = old if isinstance(old, dict) else {}
        return {**data, "languages": {**section, **given}}

    _write(change)
    for lang in given:
        replaces = " (replaces the built-in row)" if lang in table.LANGUAGES else ""
        print(f"added {lang}{replaces} to {settings.path()}; every Panoply piece that reads languages uses it")
    return 0


def _remove(names: list[str]) -> int:
    names = list(dict.fromkeys(names))
    missing: list[str] = []

    def change(data: dict[str, Any], found: list[str]) -> dict[str, Any] | None:
        if settings.unreadable(found):
            raise UsageError(found[0])
        old = data.get("languages")
        section: dict[str, Any] = dict(old) if isinstance(old, dict) else {}
        missing[:] = [n for n in names if n not in section]
        if missing:
            return None
        for n in names:
            del section[n]
        new = {k: v for k, v in data.items() if k != "languages"}
        return {**new, "languages": section} if section else new

    _write(change)
    if missing:
        raise UsageError(f"not among your rows: {', '.join(missing)}; `gage languages` lists them")
    back = [n for n in names if n in table.LANGUAGES]
    print(f"removed {', '.join(names)}" + (f"; the built-in row applies again for {', '.join(back)}" if back else ""))
    return 0


def _write(change: Any) -> None:
    """settings.update, with the lock or the disk failing as a message rather than a traceback."""
    try:
        settings.update(change)
    except (TimeoutError, OSError) as e:
        raise UsageError(f"could not write {settings.path()}: {e}") from None


def _check_cmd(names: list[str]) -> int:
    if not structure.available():
        raise UsageError("ast-grep is not on PATH, so nothing can be checked")
    unknown = [n for n in names if n not in table.ROWS]
    if unknown:
        raise UsageError(f"no such language: {', '.join(unknown)}")
    langs = names or sorted(table.USER)
    if not langs:
        print("You have added no languages; name a built-in one to check it.")
        return 0
    failed = 0
    for lang in langs:
        row = table.ROWS[lang]
        sample = row.get("sample") or (table.SAMPLES.get(lang) if lang not in table.USER else None)
        bad = table.check_row(lang, row, sample)
        failed += bool(bad)
        reach = "" if sample else ", without a sample: only that ast-grep accepts its rules"
        print(f"{lang}: {'ok' if not bad else 'failing'}{reach}", *bad, sep="\n  " if bad else "")
    return 1 if failed else 0


def _probe(lang: str, raw: str) -> int:
    if not structure.available():
        raise UsageError("ast-grep is not on PATH, so nothing can be probed")
    path = Path(raw)
    if not path.is_file():
        raise UsageError(f"{raw}: no such file")
    try:
        kinds = table.probe(lang, path)
    except ValueError as e:
        raise UsageError(str(e)) from None
    if kinds is None:
        raise UsageError(f"ast-grep does not know {lang!r}, or read {raw} as another language; "
                         "name the language as `ast-grep --help` lists it, and give the file its extension")
    if not kinds:
        print(f"no candidate kind matches in {raw}")
    for kind, hits in kinds:
        role = "comment" if kind in table.COMMENT_CANDIDATES else "name"
        print(f"{kind:40} {hits:5} hits  ({role} candidate)")
    return 0


def cmd_languages(a: argparse.Namespace) -> int:
    if a.action is None:
        return _list()
    if a.action == "add":
        return _add(a.file, a.dry_run)
    if a.action == "remove":
        return _remove(a.names)
    if a.action == "check":
        return _check_cmd(a.names)
    return _probe(a.lang, a.file)


def add_parser(sub: Any) -> None:
    lp = sub.add_parser(
        "languages",
        help="the languages whose comments Gage reads, and adding your own (shared with every Panoply piece)",
    )
    acts = lp.add_subparsers(dest="action", metavar="<action>")
    ad = acts.add_parser("add", help="add or replace rows from a JSON file of rows keyed by language (- for stdin)")
    ad.add_argument("file")
    ad.add_argument("--dry-run", action="store_true", help="check the rows and show them without writing")
    rm = acts.add_parser("remove", help="remove your rows; a built-in row of the same name applies again")
    rm.add_argument("names", nargs="+")
    ck = acts.add_parser("check", help="check rows against ast-grep (default: every row you added)")
    ck.add_argument("names", nargs="*")
    pr = acts.add_parser("probe", help="list the name and comment node kinds a sample file holds, read as LANG")
    pr.add_argument("lang")
    pr.add_argument("file")
    lp.set_defaults(fn=cmd_languages)
