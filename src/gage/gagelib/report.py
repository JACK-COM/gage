"""Findings as text for a person, or JSON for a machine. Knows nothing of how a finding
was made."""
from __future__ import annotations

import hashlib
import json
import posixpath
import re
import secrets
from datetime import datetime, timezone
from xml.sax.saxutils import escape, quoteattr
from typing import TYPE_CHECKING

from . import _languages
from .where import describe

if TYPE_CHECKING:
    from .audit import AuditResult
    from . import labels
    from .check import CheckResult, Flag
    from .model import Change
    from .resolve import Finding
    from .where import Selection


def _why(f: Finding, never: str = "never in this repository") -> str:
    c = f.change
    part = f"{f.missing} " if f.missing != f.mention.text else ""
    if f.kind == "removed-name" and c:
        return f"{part}left the code in {_at(c)} ({c.date})"
    if f.kind == "foreign-name" and c:
        return (f"{part}left the code in {_at(c)} ({c.date}), but no file holding it was named "
                f"{f.mention.segments[0]}: check whether the doc means it")
    if f.kind == "vendored-name" and c:
        return (f"{part}moved into bundled third-party code in {_at(c)} ({c.date}), "
                "which has since dropped it: check whether the doc means it")
    if f.kind == "generated-name" and c:
        return f"{part}left the code as a literal in {_at(c)} ({c.date}), but the code still builds names from its parts"
    if f.kind == "ambiguous-path" and c:
        return f"a path by this name was {_moved(c)} deep in the tree, but the doc gives no parent directory"
    if f.kind == "removed-path" and c:
        return _moved(c)
    if f.kind == "placeholder-name" and c:
        return f"{part}left the code in {_at(c)} ({c.date})"
    if f.kind == "shadowed-path" and c:
        return f"this repository holds it; in the other it was {_moved(c)}"
    if f.kind == "unknown-own":
        return f"this repository's own package `{f.mention.text.split('.', 1)[0]}` never had {f.missing}"
    if f.kind == "unknown-in-tree":
        return f"{never}, though {posixpath.dirname(f.mention.text.rstrip('/'))}/ is"
    if f.kind == "removed-label" and c:
        return f"left the interface's catalogs in {_at(c)} ({c.date})"
    if f.kind == "unknown-label":
        return "was never interface text as written: emphasis, another product's text, or a typo"
    if f.kind == "stale-param":
        return f"is not a parameter of `{f.function}`, which the doc describes"
    if f.kind == "commented-name":
        return f"{part}is held only in code comments, and no commit read took it out of the code"
    if f.kind == "unknown-built":
        return f"{part}is never a literal, but the code builds names from its parts"
    if never.startswith("never"):
        return f"{part}was {never}" if part else never
    return f"{part}{never}" if part else never


def listed(items: list[str], n: int = 5) -> str:
    """The first `n` of `items`, and how many more."""
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def untracked_line(paths: list[str]) -> str:
    """The catalogs marked but not tracked, which no run reads, and how to read them."""
    shown = listed(paths)
    it = "it" if len(paths) == 1 else "them"
    return f"Marked gage-catalog but not tracked by git, so not read: {shown}. Stage {it} (git add) to read {it}."


def echo_line(paths: list[str]) -> str:
    """The catalog-format files no attribute marks, read as echoes, and how to read one otherwise."""
    return (f"Read as echoes, their strings keeping no label live: {listed(paths)}. Mark a source catalog "
            "gage-catalog, or a file -gage-echo to read it as code.")


def label_lines(s: labels.Summary) -> list[str]:
    """What a run read for UI labels, when docs declare them, and every value it refused."""
    out = [f"UI labels: {s.labels} in {s.docs} doc{'s' * (s.docs != 1)} marking them (gage-label), against "
           f"{s.catalogs} catalog{'s' * (s.catalogs != 1)} of {s.strings:,} strings (gage-catalog)"] if s.docs else []
    if s.untracked:
        out.append(untracked_line(s.untracked))
    elif s.docs and not s.catalogs:
        out.append("No file is marked gage-catalog, so every label reads as in no catalog: mark the catalogs.")
    return out + [f"Not read as labels: {e}" for e in s.errors]


def _at(c: Change) -> str:
    """A commit as a person finds it: its short sha, after its repository when another holds it."""
    return f"{c.repo}@{c.sha[:9]}" if c.repo else c.sha[:9]


def _moved(c: Change) -> str:
    verb = f"renamed to {c.renamed_to}" if c.renamed_to else "deleted"
    return f"{verb} in {_at(c)} ({c.date})"


def _line(f: Finding, never: str = "never in this repository") -> str:
    m = f.mention
    return f"  {m.doc}:{m.line}  `{m.text}`  {_why(f, never)}"


def _history_note(left_out: list[str]) -> list[str]:
    if not left_out:
        return []
    return [f"Left out {len(left_out)} history docs (changelogs, release notes, blogs), which cite removed code "
            "on purpose; --history reads them, and `gage scope` shows the rules."]


def _unread_note(unread: list[str]) -> list[str]:
    if not unread:
        return []
    shown = ", ".join(unread[:3]) + (", …" if len(unread) > 3 else "")
    return ["", f"Not read: {len(unread)} AsciiDoc doc{'' if len(unread) == 1 else 's'} ({shown}); "
                "Gage reads Markdown, MDX and reStructuredText, so they went unchecked."]


def _section(title: str, rows: list[Finding], never: str = "never in this repository") -> list[str]:
    if not rows:
        return []
    ordered = sorted(rows, key=lambda f: (f.mention.doc, f.mention.line))
    return ["", f"{title}: {len(rows)}", *(_line(f, never) for f in ordered)]


def _here(r: AuditResult) -> str:
    if not r.against:
        return "this repository"
    return "this repository or the one it is audited against" if len(r.against) == 1 else \
        "this repository or those it is audited against"


def _never(r: AuditResult) -> str:
    """How a report says a name was not found: "never" only when the whole history was read."""
    if r.reach is None:
        return f"never in {_here(r)}"
    if r.reach == 0:
        return f"not in {_here(r)}'s shallow history, which shows no removals"
    return f"not in the last {r.reach} commit{'s' * (r.reach != 1)} of {_here(r)}"


def _against_note(r: AuditResult) -> list[str]:
    out = []
    if r.against_docs:
        repos = sorted({str(p) for ps in r.against_docs.values() for p in ps})
        shown = ", ".join(repos[:3]) + (", …" if len(repos) > 3 else "")
        out.append(f"{len(r.against_docs)} doc{'s' * (len(r.against_docs) != 1)} resolved against the places "
                   f"their front matter names (gage-against): {shown}")
    out += [f"Not resolved against: {e}" for e in r.against_errors]
    return out


def _reach_note(r: AuditResult) -> list[str]:
    if r.reach is None:
        return []
    shown = f"the last {r.reach} commit{'s' * (r.reach != 1)}" if r.reach else "no commit's"
    return [f"Shallow clone: history shows removals for {shown}, so a name that left the code before them "
            "reads as not found rather than drifted; fetch full history to date it."]


def language_lines(refused: tuple[str, ...] = ()) -> list[str]:
    """One line per user language row left out or extension it took, and one naming the
    languages ast-grep refused this run, so a row that stopped working is seen."""
    out = [f"Your languages: {f}" for f in _languages.FINDINGS]
    if refused:
        out.append(refused_note(refused))
    return out


def refused_note(refused: tuple[str, ...]) -> str:
    # Any rule role can be refused (comment, name, definition), so the note names no role.
    return (f"ast-grep refused rules for {', '.join(refused)}, so Gage read that code as text wherever it needed "
            f"them and may have missed drift there; `gage languages check {' '.join(refused)}` names each rule to fix.")


# What a run without ast-grep cannot see, printed by audit and check alike. Gage leaves
# installing it to the user, so the warning names what it costs.
NO_AST_GREP = ("ast-grep is not installed, so Gage read the code as text: code comments went unaudited, "
               "and a name only a comment still holds counted as live. Install ast-grep "
               "(https://ast-grep.github.io) to read them.")


def text(r: AuditResult, unknown: bool = False) -> str:
    """The audit for a person. Names never in this repository are mostly other systems'
    (a sibling repository, a library, a service), so they are counted, and listed only
    with `unknown`; JSON always carries every finding."""
    drift = [f for f in r.findings if f.certain]
    generated = [f for f in r.findings if f.kind == "generated-name" and not f.mention.noisy]
    bare = [f for f in r.findings if f.kind == "ambiguous-path" and not f.mention.noisy]
    foreign = [f for f in r.findings if f.kind == "foreign-name" and not f.mention.noisy]
    vendored = [f for f in r.findings if f.kind == "vendored-name" and not f.mention.noisy]
    noted = [f for f in r.findings if f.noted]
    shadowed = [f for f in r.findings if f.kind == "shadowed-path" and not f.mention.noisy]
    example = [f for f in r.findings if f.kind == "placeholder-name" and not f.mention.noisy]
    never = [f for f in r.findings if f.kind in ("unknown-name", "unknown-path") and not f.mention.noisy]
    own = [f for f in r.findings if f.kind in ("unknown-own", "unknown-in-tree") and not f.mention.noisy]
    assembled = [f for f in r.findings if f.kind == "unknown-built" and not f.mention.noisy]
    commented = [f for f in r.findings if f.kind == "commented-name" and not f.mention.noisy]
    unlabeled = [f for f in r.findings if f.kind == "unknown-label"]
    noisy = [f for f in r.findings if f.mention.noisy]
    out = [f"gage audit: {len(r.docs)} docs, {len(r.mentions)} mentions in {r.root}"
           + (f", resolved against {', '.join(map(str, r.against))} too" if r.against else ""),
           *selection_lines(r.selection), *_history_note(r.history_left_out), *_reach_note(r), *_against_note(r),
           *label_lines(r.labels), *language_lines(r.refused), *([] if r.structure else [NO_AST_GREP])]
    never_in = _never(r)
    out += _section("Drifted: the code had it, the docs still say it", drift)
    out += _section("Possibly built at runtime: check by hand", generated)
    out += _section("A bare name that matches only a path deleted deep in the tree: check by hand", bare)
    out += _section("Drift under another project's module name: check by hand", foreign)
    out += _section("Moved into bundled third-party code, which later dropped it: check by hand", vendored)
    out += _section("Drift a removal note cites, likely on purpose: check by hand", noted)
    out += _section("A path this repository holds, but the repository it is audited against deleted: "
                    "check which one the doc means", shadowed)
    out += _section("A placeholder name (foo, your_x, app1) the code once held, likely the doc's example: "
                    "check by hand", example)
    out += _section(f"{never_in[0].upper()}{never_in[1:]}, though it names its own package or directory: "
                    "check by hand", own, never_in)
    if unknown:
        out += _section(f"{never_in[0].upper()}{never_in[1:]}: another system's name, or a typo", never, never_in)
        out += _section("Never a literal, but the code builds it from parts that remain: probably live", assembled)
        out += _section("Held only in code comments, never removed from the code: check by hand", commented)
    elif never:
        out += ["", f"{never_in[0].upper()}{never_in[1:]}: {len(never)} names, mostly other systems' or typos; "
                    "--unknown lists them."]
    if unknown:
        out += _section("Never interface text as written: emphasis, another product's text, or a typo", unlabeled)
    elif unlabeled:
        out += ["", f"Never interface text as written: {len(unlabeled)} labels; --unknown lists them."]
    if commented and not unknown:
        out += ["", f"Held only in code comments: {len(commented)} names, mostly concepts the comments discuss; "
                    "--unknown lists them."]
    out += _section("Unmarked names in prose, from --noisy (never blocking)", noisy)
    out += _suspect_lines(r)
    if r.unreadable:
        out += ["", f"Not read (unreadable, or not UTF-8 text): {', '.join(r.unreadable)}"]
    if r.skipped:
        out += ["", f"Skipped (symlinks, never followed): {', '.join(r.skipped)}"]
    out += _unread_note(r.unread_formats)
    if not r.docs:
        out += ["", "No docs read, so nothing was checked."]
    elif not drift:
        out += ["", "No drift found" + (" in the docs read." if r.unread_formats else ".")]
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
            "commit_repo": f.change.repo if f.change else None,
            "date": f.change.date if f.change else None,
            "renamed_to": f.change.renamed_to if f.change else None,
            "function": f.function,
        } for f in r.findings],
        "unreadable": r.unreadable,
        "skipped": r.skipped,
        "history_left_out": r.history_left_out,
        "unread_formats": r.unread_formats,
        "selection": r.selection.as_dict() if r.selection else None,
        "against": [str(p) for p in r.against],
        "history_commits": r.reach,
        "structure": r.structure,
        "language_findings": list(_languages.FINDINGS),
        "refused_languages": list(r.refused),
        "against_docs": {d: [str(p) for p in ps] for d, ps in sorted(r.against_docs.items())},
        "against_errors": r.against_errors,
        "labels": _labels_json(r.labels),
        "suspects": None if r.suspects is None else [{
            "doc": s.mention.doc, "line": s.mention.line, "text": s.mention.text,
            "defined_in": s.definition.path, "defined_line": s.definition.start,
            "commit": s.sha, "changed": _day(s.changed), "written": _day(s.written),
        } for s in r.suspects],
    }, indent=2)


# A long list of suspects is read newest first; the rest wait in --json.
SUSPECTS_SHOWN = 20


def _day(t: int) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


def _suspect_lines(r: AuditResult) -> list[str]:
    """Changed and cited, from --suspects: never drift, so never blocking."""
    if r.suspects is None:
        return []
    if not r.suspects:
        return ["", "Changed and cited (--suspects): no cited definition changed after its doc line was written."]
    recent = sorted(r.suspects, key=lambda s: -s.changed)[:SUSPECTS_SHOWN]
    more = len(r.suspects) - len(recent)
    return ["", f"Changed and cited: the signature changed after the doc line was written; check the doc "
                f"still describes it: {len(r.suspects)}" + (f", the {len(recent)} most recent shown" if more else ""),
            *(f"  {s.mention.doc}:{s.mention.line}  `{s.mention.text}`  {s.definition.path}:{s.definition.start} "
              f"changed {_day(s.changed)} ({s.sha[:9]}), line written {_day(s.written)}" for s in recent),
            *([f"  {more} more: --json lists every one, or name paths to narrow the audit."] if more else [])]


def selection_lines(s: Selection | None) -> list[str]:
    """The `--where` line, then each doc in doubt and each front-matter block Gage could not read."""
    if s is None:
        return []
    out = [s.line()]
    if s.doubt:
        out += ["", f"In doubt: front matter that might select these docs, which Gage could not judge: {len(s.doubt)}",
                *(f"  {d}  {w}" for d, w in s.doubt)]
    if s.unread:
        shown = listed([d for d, _ in s.unread])
        out += ["", f"Front matter Gage could not read, naming no selected key: {shown}"]
    return out


CHECK_WHY = {
    "removed-here": "this change removes {missing}, and the doc still cites it",
    "cites-drift": "added by this change, but {why}",
    "removed-maybe-built": "this change removes {missing} as a literal, but the code still builds names from its parts",
    "added-unknown": "added by this change, and {missing} was never in this repository",
    "added-unwindowed": "added by this change, and {missing} is not in the newest commits read; `--full-history` dates it",
    "added-shallow": "added by this change, and {missing} is not in this shallow clone's history; a full or treeless clone dates it",
    "removed-noted": "this change removes {missing}, and the doc line notes the removal",
    "removed-foreign": "this change removes {missing}, which no file named for the doc's qualifier held: check whether the doc means it",
    "removed-edited": "this change removes {missing} and rewrites this line, which still cites it, perhaps as another system's name",
    "removed-constant": "this change removes {missing}; still right only where a library or another system reads it",
    "removed-unplaced": "this change deletes {missing} deep in the tree, and the doc gives no parent directory, so it may mean another",
    "ambiguous-path": "added by this change, but {why}",
    "param-gone": "this change leaves the doc naming {missing}, which `{function}` no longer takes",
    "label-gone": "this change takes {missing} out of every catalog, and the doc still names it",
    "label-unknown": "added by this change, and {missing} was never interface text as written",
}


def _flag_why(fl: Flag) -> str:
    f = fl.finding
    return CHECK_WHY[fl.reason].format(missing=f.missing, why=_why(f), function=f.function)


def _flag_line(fl: Flag) -> str:
    return f"  {fl.finding.mention.doc}:{fl.finding.mention.line}  `{fl.finding.mention.text}`  {_flag_why(fl)}"


def _by_place(flags: list[Flag]) -> list[Flag]:
    return sorted(flags, key=lambda fl: (fl.finding.mention.doc, fl.finding.mention.line))


def check_text(r: CheckResult) -> str:
    block = sorted((fl for fl in r.flags if fl.blocking), key=lambda fl: (fl.finding.mention.doc, fl.finding.mention.line))
    warn = sorted((fl for fl in r.flags if not fl.blocking), key=lambda fl: (fl.finding.mention.doc, fl.finding.mention.line))
    head = "staged changes" if r.head == ":" else r.head[:9]
    out = [f"gage check: {head} against {r.base[:9]}, {len(r.docs)} docs",
           *([f"Judged {len(r.docs)} of {r.considered} docs: only those the change touches or that cite what "
              "it removed could go false."] if r.narrowed and r.considered > len(r.docs) else []),
           *selection_lines(r.selection), *_history_note(r.history_left_out), *label_lines(r.labels),
           *language_lines(r.refused),
           *([] if r.structure else [NO_AST_GREP, "A change that leaves a removed name only in a comment "
                                     "passes here, and blocks where ast-grep is installed."])]
    if r.selection and r.selection.doubt:
        out += ["These block: a gate never passes a doc it could not judge. Fix the front matter, "
                "or narrow the gate so it leaves the doc out."]
    if r.emptied and r.selection:
        out += ["", f"Blocking: this change removes the last doc where {describe(r.selection.terms)}. "
                    "Remove or update the gate in this change, or pass --allow-empty."]
    if block:
        out += ["", f"Blocking: {len(block)}", *(_flag_line(fl) for fl in block)]
    if warn:
        out += ["", f"Check by hand: {len(warn)}", *(_flag_line(fl) for fl in warn)]
    if r.history_cut:
        out += ["", window_note(r.history_cut)]
    if r.shallow is not None:
        out += ["", shallow_note(r.shallow)]
    out += _unread_note(r.unread_formats)
    if not r.docs and not r.narrowed:
        out += ["", "No docs read, so nothing was checked."]
    elif not r.blocking:
        out += ["", "This change adds no drift" + (" to the docs read." if r.unread_formats else ".")]
    return "\n".join(out)


def _labels_json(s: labels.Summary) -> dict[str, object]:
    return {"docs": s.docs, "labels": s.labels, "catalogs": s.catalogs, "strings": s.strings, "errors": s.errors,
            "untracked_catalogs": s.untracked}


def window_note(cut: int) -> str:
    return (f"A name under \"Check by hand\" is not in the newest {cut:,} commits; one removed before them "
            "is drift. `--full-history` dates it, and blocks if it is.")


def shallow_note(reach: int) -> str:
    return (f"This clone is shallow: only its newest {reach:,} commits show what they removed, so a name under "
            "\"Check by hand\" may have left the code earlier. Fetch full history, or clone with "
            "`--filter=tree:0` and restore the removal cache, to date it.")


def check_json(r: CheckResult) -> str:
    return json.dumps({
        "base": r.base, "head": r.head, "docs": len(r.docs), "history_left_out": r.history_left_out,
        "unread_formats": r.unread_formats,
        "selection": r.selection.as_dict() if r.selection else None,
        "emptied": r.emptied,
        "structure": r.structure,
        "language_findings": list(_languages.FINDINGS),
        "refused_languages": list(r.refused),
        "narrowed": r.narrowed,
        "considered": r.considered,
        "history_cut": r.history_cut,
        "shallow": r.shallow,
        "labels": _labels_json(r.labels),
        "blocking": r.blocking,
        "flags": [{
            "doc": fl.finding.mention.doc, "line": fl.finding.mention.line, "text": fl.finding.mention.text,
            "reason": fl.reason, "blocking": fl.blocking, "kind": fl.finding.kind, "missing": fl.finding.missing,
            "function": fl.finding.function,
        } for fl in r.flags],
    }, indent=2)


def _gate_problems(r: CheckResult) -> list[tuple[str, str]]:
    """(path, message) for what blocks a check beside its flags: a doc whose front matter the
    gate could not judge, and a change that removes the last doc the gate selects."""
    out = [(d, f"the --where gate could not judge this doc: {why}") for d, why in (r.selection.doubt if r.selection else [])]
    if r.emptied and r.selection:
        out.append((".", f"this change removes the last doc where {describe(r.selection.terms)}"))
    return out


def check_codequality(r: CheckResult) -> str:
    """The flags as a GitLab Code Quality report, which a merge request shows inline: a
    blocking flag is a blocker, a flag to check by hand is minor. The fingerprint leaves the
    line out, so a flag keeps its identity when lines above it move; a name flagged on several
    lines of one doc is told apart by its order there."""
    def issue(path: str, line: int, desc: str, check: str, severity: str, key: str) -> dict[str, object]:
        return {"type": "issue", "check_name": f"gage/{check}", "description": desc, "severity": severity,
                "categories": ["Documentation"], "location": {"path": path, "lines": {"begin": line}},
                "fingerprint": hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest()}
    seen: dict[str, int] = {}
    out = []
    for fl in _by_place(r.flags):
        m = fl.finding.mention
        key = f"{m.doc}\0{m.text}\0{fl.reason}"
        seen[key] = seen.get(key, 0) + 1
        out.append(issue(m.doc, m.line, f"`{m.text}` {_flag_why(fl)}", fl.reason,
                         "blocker" if fl.blocking else "minor", f"{key}\0{seen[key]}"))
    out += [issue(path, 1, msg, "gate", "blocker", f"{path}\0{msg}") for path, msg in _gate_problems(r)]
    return json.dumps(out, indent=2)


def check_junit(r: CheckResult) -> str:
    """The check as a JUnit report, which most CI systems read. A doc with nothing blocking is
    one passing test case; a blocking flag is a failing case of its own, carrying `file` and
    `line`, which a reporter reading those attributes (mikepenz/action-junit-report) places
    on a pull request's diff. Flags to check by hand go in the doc's first case's output."""
    by_doc: dict[str, list[Flag]] = {}
    for fl in _by_place(r.flags):
        by_doc.setdefault(fl.finding.mention.doc, []).append(fl)
    gate = _gate_problems(r)

    def case(name: str, path: str, line: int | None, failure: str, out: list[str]) -> str:
        # a problem of the whole change (path ".") names no file a reporter could place it on
        where = "" if path == "." else f" file={quoteattr(_xml(path))}" + (f' line="{line}"' if line else "")
        body = (f"<failure message={quoteattr(_xml(failure))} type=\"drift\">{escape(_xml(failure))}</failure>"
                if failure else "")
        if out:
            body += f"<system-out>{escape(_xml('Check by hand:' + NL + NL.join(out)))}</system-out>"
        return f"  <testcase classname=\"gage.check\" name={quoteattr(_xml(name))}{where}>{body}</testcase>"

    cases: list[tuple[bool, str]] = []
    for doc in sorted(set(r.docs) | set(by_doc) | {p for p, _ in gate}):
        flags = by_doc.get(doc, [])
        warn = [_flag_line(fl).strip() for fl in flags if not fl.blocking]
        failing = [(f"{doc}:{fl.finding.mention.line} `{fl.finding.mention.text}`", fl.finding.mention.line,
                    f"`{fl.finding.mention.text}` {_flag_why(fl)}") for fl in flags if fl.blocking]
        failing += [(f"{doc}: gate", 1, m) for p, m in gate if p == doc]
        if not failing:
            cases.append((False, case(doc, doc, None, "", warn)))
        for i, (name, line, why) in enumerate(failing):
            cases.append((True, case(name, doc, line, why, warn if i == 0 else [])))
    failures = sum(1 for failed, _ in cases if failed)
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<testsuite name="gage check" tests="{len(cases)}" failures="{failures}" errors="0">',
        *(c for _, c in cases),
        "</testsuite>",
    ])


NL = "\n"
# XML 1.0 has no form for these, so a doc quoting one would make the report unreadable
_XML_ILLEGAL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xml(text: str) -> str:
    return _XML_ILLEGAL.sub("\ufffd", text)


def _command(text: str, prop: bool = False) -> str:
    """Escapes text for a GitHub workflow command: a property also escapes `:` and `,`."""
    out = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return out.replace(":", "%3A").replace(",", "%2C") if prop else out


def check_github(r: CheckResult) -> str:
    """The check as GitHub Actions workflow commands, which a pull request shows as notes on
    its diff: a blocking flag is an error, a flag to check by hand a warning, each at its doc
    and line, a path relative to the repository's top level, which GitHub reads against its
    workspace. The text report follows, since GitHub shows only ten notes of each kind per
    step and fifty per job, and the log keeps every one. Commands are stopped around it, so
    nothing a doc quotes can act as one."""
    def note(level: str, path: str, line: int, title: str, msg: str) -> str:
        place = "" if path == "." else f"file={_command(path, True)},line={line},"
        return f"::{level} {place}title={_command(title, True)}::{_command(msg)}"
    out = [note("error" if fl.blocking else "warning", fl.finding.mention.doc, fl.finding.mention.line,
                f"gage: {fl.reason}", f"`{fl.finding.mention.text}` {_flag_why(fl)}") for fl in _by_place(r.flags)]
    out += [note("error", path, 1, "gage: gate", msg) for path, msg in _gate_problems(r)]
    token = secrets.token_hex(16)
    return "\n".join([*out, f"::stop-commands::{token}", check_text(r), f"::{token}::"])
