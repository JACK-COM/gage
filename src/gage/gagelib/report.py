"""Findings as text for a person, or JSON for a machine. Knows nothing of how a finding
was made."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .audit import AuditResult
    from .resolve import Finding


def _why(f: Finding) -> str:
    c = f.change
    part = f"{f.missing} " if f.missing != f.mention.text else ""
    if f.kind == "removed-name" and c:
        return f"{part}left the code in {c.sha[:9]} ({c.date})"
    if f.kind == "generated-name" and c:
        return f"{part}left the code as a literal in {c.sha[:9]} ({c.date}), but the code still builds names from its parts"
    if f.kind == "removed-path" and c:
        verb = f"renamed to {c.renamed_to}" if c.renamed_to else "deleted"
        return f"{verb} in {c.sha[:9]} ({c.date})"
    return f"{part}was never in this repository"


def _line(f: Finding) -> str:
    m = f.mention
    return f"  {m.doc}:{m.line}  `{m.text}`  {_why(f)}"


def _section(title: str, rows: list[Finding]) -> list[str]:
    if not rows:
        return []
    ordered = sorted(rows, key=lambda f: (f.mention.doc, f.mention.line))
    return ["", f"{title}: {len(rows)}", *(_line(f) for f in ordered)]


def text(r: AuditResult) -> str:
    drift = [f for f in r.findings if f.certain]
    generated = [f for f in r.findings if f.kind == "generated-name" and not f.mention.noisy]
    unknown = [f for f in r.findings if f.kind.startswith("unknown") and not f.mention.noisy]
    noisy = [f for f in r.findings if f.mention.noisy]
    out = [f"gage audit: {len(r.docs)} docs, {len(r.mentions)} mentions in {r.root}"]
    out += _section("Drifted: the code had it, the docs still say it", drift)
    out += _section("Possibly built at runtime: check by hand", generated)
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
            "commit": f.change.sha if f.change else None,
            "date": f.change.date if f.change else None,
            "renamed_to": f.change.renamed_to if f.change else None,
        } for f in r.findings],
        "unreadable": r.unreadable,
        "skipped": r.skipped,
    }, indent=2)
