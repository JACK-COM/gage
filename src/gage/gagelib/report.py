"""Findings as text for a person, or JSON for a machine. Knows nothing of how a finding
was made."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .audit import AuditResult
    from .check import CheckResult, Flag
    from .model import Change
    from .resolve import Finding


def _why(f: Finding) -> str:
    c = f.change
    part = f"{f.missing} " if f.missing != f.mention.text else ""
    if f.kind == "removed-name" and c:
        return f"{part}left the code in {c.sha[:9]} ({c.date})"
    if f.kind == "generated-name" and c:
        return f"{part}left the code as a literal in {c.sha[:9]} ({c.date}), but the code still builds names from its parts"
    if f.kind == "ambiguous-path" and c:
        return f"a path by this name was {_moved(c)} deep in the tree, but the doc gives no parent directory"
    if f.kind == "removed-path" and c:
        return _moved(c)
    return f"{part}was never in this repository"


def _moved(c: Change) -> str:
    verb = f"renamed to {c.renamed_to}" if c.renamed_to else "deleted"
    return f"{verb} in {c.sha[:9]} ({c.date})"


def _line(f: Finding) -> str:
    m = f.mention
    return f"  {m.doc}:{m.line}  `{m.text}`  {_why(f)}"


def _history_note(left_out: list[str]) -> list[str]:
    if not left_out:
        return []
    return [f"Left out {len(left_out)} history docs (changelogs, release notes, blogs), which cite removed code "
            "on purpose; --history reads them, and `gage scope` shows the rules."]


def _section(title: str, rows: list[Finding]) -> list[str]:
    if not rows:
        return []
    ordered = sorted(rows, key=lambda f: (f.mention.doc, f.mention.line))
    return ["", f"{title}: {len(rows)}", *(_line(f) for f in ordered)]


def text(r: AuditResult) -> str:
    drift = [f for f in r.findings if f.certain]
    generated = [f for f in r.findings if f.kind == "generated-name" and not f.mention.noisy]
    bare = [f for f in r.findings if f.kind == "ambiguous-path" and not f.mention.noisy]
    noted = [f for f in r.findings if f.noted]
    unknown = [f for f in r.findings if f.kind.startswith("unknown") and not f.mention.noisy]
    noisy = [f for f in r.findings if f.mention.noisy]
    out = [f"gage audit: {len(r.docs)} docs, {len(r.mentions)} mentions in {r.root}", *_history_note(r.history_left_out)]
    out += _section("Drifted: the code had it, the docs still say it", drift)
    out += _section("Possibly built at runtime: check by hand", generated)
    out += _section("A bare name that matches only a path deleted deep in the tree: check by hand", bare)
    out += _section("Drift a removal note cites, likely on purpose: check by hand", noted)
    out += _section("Never in this repository: another system's name, or a typo", unknown)
    out += _section("Unmarked names in prose, from --noisy (never blocking)", noisy)
    if r.unreadable:
        out += ["", f"Not read (unreadable, or not UTF-8 text): {', '.join(r.unreadable)}"]
    if r.skipped:
        out += ["", f"Skipped (symlinks, never followed): {', '.join(r.skipped)}"]
    if not drift:
        out += ["", "No drift found."]
    return "\n".join(out)


def as_json(r: AuditResult) -> str:
    return json.dumps({
        "root": str(r.root),
        "docs": len(r.docs),
        "mentions": len(r.mentions),
        "findings": [{
            "doc": f.mention.doc, "line": f.mention.line, "text": f.mention.text,
            "kind": f.kind, "missing": f.missing, "certain": f.certain, "noisy": f.mention.noisy,
            "noted": f.noted,
            "commit": f.change.sha if f.change else None,
            "date": f.change.date if f.change else None,
            "renamed_to": f.change.renamed_to if f.change else None,
        } for f in r.findings],
        "unreadable": r.unreadable,
        "skipped": r.skipped,
        "history_left_out": r.history_left_out,
    }, indent=2)


CHECK_WHY = {
    "removed-here": "this change removes {missing}, and the doc still cites it",
    "cites-drift": "added by this change, but {why}",
    "removed-maybe-built": "this change removes {missing} as a literal, but the code still builds names from its parts",
    "added-unknown": "added by this change, and {missing} was never in this repository",
    "removed-noted": "this change removes {missing}, and the doc line notes the removal",
    "removed-edited": "this change removes {missing} and rewrites this line, which still cites it, perhaps as another system's name",
    "removed-unplaced": "this change deletes {missing} deep in the tree, and the doc gives no parent directory, so it may mean another",
    "ambiguous-path": "added by this change, but {why}",
}


def _flag_line(fl: Flag) -> str:
    f = fl.finding
    why = CHECK_WHY[fl.reason].format(missing=f.missing, why=_why(f))
    return f"  {f.mention.doc}:{f.mention.line}  `{f.mention.text}`  {why}"


def check_text(r: CheckResult) -> str:
    block = sorted((fl for fl in r.flags if fl.blocking), key=lambda fl: (fl.finding.mention.doc, fl.finding.mention.line))
    warn = sorted((fl for fl in r.flags if not fl.blocking), key=lambda fl: (fl.finding.mention.doc, fl.finding.mention.line))
    head = "staged changes" if r.head == ":" else r.head[:9]
    out = [f"gage check: {head} against {r.base[:9]}, {len(r.docs)} docs", *_history_note(r.history_left_out)]
    if block:
        out += ["", f"Blocking: {len(block)}", *(_flag_line(fl) for fl in block)]
    if warn:
        out += ["", f"Check by hand: {len(warn)}", *(_flag_line(fl) for fl in warn)]
    if not block:
        out += ["", "This change adds no drift."]
    return "\n".join(out)


def check_json(r: CheckResult) -> str:
    return json.dumps({
        "base": r.base, "head": r.head, "docs": len(r.docs), "history_left_out": r.history_left_out,
        "flags": [{
            "doc": fl.finding.mention.doc, "line": fl.finding.mention.line, "text": fl.finding.mention.text,
            "reason": fl.reason, "blocking": fl.blocking, "kind": fl.finding.kind, "missing": fl.finding.missing,
        } for fl in r.flags],
    }, indent=2)
