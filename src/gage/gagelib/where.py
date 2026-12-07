"""`--where KEY=VALUE`: narrow a run to the docs whose front matter says so. The same key
given twice ORs its values; different keys AND. It narrows the docs scope already chose and
never widens them.

Gage never reads "could not see" as "not selected": a doc whose block it cannot read, or whose
value for a key it cannot compare, is held apart as in doubt, and every run says how many docs
it selected of how many it could have. Pure: the caller hands in a reader for doc text."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from . import frontmatter, scope

Terms = scope.Terms
SHOWN = 12  # values an empty-selection error lists before counting the rest


class WhereError(ValueError):
    """A selection Gage refuses to run: a malformed flag, or one that selects nothing."""


def terms(specs: list[str]) -> Terms:
    """The `--where` flags as (key, values) pairs, in the order each key first appears."""
    by: dict[str, set[str]] = {}
    for spec in specs:
        key, eq, value = spec.partition("=")
        key, value = key.strip(), value.strip()
        if not eq or not key or not value:
            raise WhereError(f"--where takes KEY=VALUE, not {spec!r}")
        if "." in key:
            raise WhereError(f"--where reads top-level front-matter keys only, not {key!r}")
        by.setdefault(key, set()).add(value)
    return tuple((k, frozenset(v)) for k, v in by.items())


def describe(t: Terms) -> str:
    """`category=helpers or guides and status=live`."""
    return " and ".join(f"{k}=" + " or ".join(sorted(v)) for k, v in t)


@dataclass(frozen=True)
class Selection:
    """What `--where` did to the docs scope chose. `doubt` holds docs that might belong but
    could not be judged, each with why: `check` fails on them and `audit` warns. `unread`
    holds blocks Gage cannot read that name no selected key, so they cannot belong."""
    terms: Terms
    docs: list[str]
    in_scope: int
    doubt: list[tuple[str, str]] = field(default_factory=list)
    unread: list[tuple[str, str]] = field(default_factory=list)
    no_format: list[str] = field(default_factory=list)  # reStructuredText: no front matter Gage reads
    values: dict[str, set[str]] = field(default_factory=dict)
    with_front_matter: int = 0
    present: set[str] = field(default_factory=set)  # selected keys some doc has, set or empty

    def line(self) -> str:
        """The line every `--where` run prints, so a CI log shows what the gate covered."""
        extra = []
        if self.doubt:
            extra.append(f"{len(self.doubt)} in doubt")
        if self.no_format:
            extra.append(f"{len(self.no_format)} reStructuredText, whose front matter Gage does not read")
        tail = "; " + ", ".join(extra) if extra else ""
        return (f"Selected {len(self.docs)} doc{'s' * (len(self.docs) != 1)} where {describe(self.terms)} "
                f"(of {self.in_scope} in scope{tail})")

    def as_dict(self) -> dict[str, object]:
        return {
            "where": {k: sorted(v) for k, v in self.terms},
            "selected": len(self.docs),
            "in_scope": self.in_scope,
            "doubt": [{"doc": d, "why": w} for d, w in self.doubt],
            "unread_front_matter": [{"doc": d, "why": w} for d, w in self.unread],
            "no_front_matter_format": self.no_format,
        }


def narrow(docs: list[str], read: Callable[[str], str | None], t: Terms) -> Selection:
    """The docs among `docs` whose front matter matches every key in `t`."""
    chosen: list[str] = []
    doubt: list[tuple[str, str]] = []
    unread: list[tuple[str, str]] = []
    no_format: list[str] = []
    values: dict[str, set[str]] = {k: set() for k, _ in t}
    present: set[str] = set()
    with_fm = 0
    keys = {k for k, _ in t}
    for doc in docs:
        if scope.is_rst(doc):
            no_format.append(doc)
            continue
        text = read(doc)
        if text is None:
            doubt.append((doc, "could not be read: a symlink, never followed, or text that is not UTF-8"))
            continue
        block = frontmatter.parse(text)
        if block.kind == "none":
            continue
        with_fm += 1
        if block.kind == "unread":
            named = sorted(keys & block.heads)
            (doubt if named else unread).append(
                (doc, block.reason + (f", and a line starts with {', '.join(k + ':' for k in named)}" if named else "")))
            continue
        got = []
        for key, wanted in t:
            if key in block.fields:
                present.add(key)
            values[key].update(block.fields.get(key) or ())
            got.append(frontmatter.matches(block, key, wanted))
        if False in got:
            continue
        if None in got:
            odd = [k for (k, _), g in zip(t, got, strict=True) if g is None]
            doubt.append((doc, f"{', '.join(odd)} has a value Gage cannot compare "
                               "(a nested map, a multi-line or flow-map value, an anchor, or a repeated key)"))
            continue
        chosen.append(doc)
    return Selection(t, chosen, len(docs), doubt, unread, no_format, values, with_fm, present)


def merge(outer: Selection, inner: Selection, prefix: str) -> Selection:
    """`outer` with a nested repository's selection added, its paths under `prefix`."""
    def moved(rows: list[tuple[str, str]]) -> list[tuple[str, str]]:
        return [(prefix + d, w) for d, w in rows]
    values = {k: outer.values.get(k, set()) | inner.values.get(k, set()) for k, _ in outer.terms}
    return Selection(outer.terms, outer.docs + [prefix + d for d in inner.docs], outer.in_scope + inner.in_scope,
                     outer.doubt + moved(inner.doubt), outer.unread + moved(inner.unread),
                     outer.no_format + [prefix + d for d in inner.no_format], values,
                     outer.with_front_matter + inner.with_front_matter, outer.present | inner.present)


def _shown(value: str) -> str:
    """A value a doc supplied, fit for a terminal: control characters escaped, long ones cut."""
    cut = value[:40] + ("..." if len(value) > 40 else "")
    return cut if cut.isprintable() else repr(cut)


def why_empty(s: Selection, scope_left_out: dict[str, int]) -> str:
    """Why a selection holds nothing: no front matter at all, matching docs that scope left out
    (`scope_left_out` counts them by the rule that did), a key no doc has, or values none has."""
    what = describe(s.terms)
    if scope_left_out:
        n = sum(scope_left_out.values())
        kinds = ", ".join(f"{k}: {c}" for k, c in sorted(scope_left_out.items()))
        return (f"{n} doc{'s match' if n != 1 else ' matches'} {what}, but scope leaves {'them' if n != 1 else 'it'} out "
                f"({kinds}); `gage scope PATH` names the rule")
    if not s.with_front_matter:
        rst = f" ({len(s.no_format)} reStructuredText docs are not read for it)" if s.no_format else ""
        return f"no doc in scope has front matter, the `---` block at the top of a Markdown doc{rst}"
    for key, wanted in s.terms:
        seen = s.values.get(key, set())
        if key not in s.present:
            return f"no doc in scope has {key} in its front matter"
        if not seen:
            return f"every doc in scope that has {key} leaves it empty"
        if not seen & wanted:
            shown = [_shown(v) for v in sorted(seen)]
            more = f" and {len(shown) - SHOWN} more" if len(shown) > SHOWN else ""
            return f"no doc in scope has {key}=" + " or ".join(sorted(wanted)) + f"; {key} has: {', '.join(shown[:SHOWN])}{more}"
    return f"no doc in scope matches all of {what}"
