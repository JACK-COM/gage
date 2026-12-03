"""Front matter, for `--where KEY=VALUE`: the `---` block at the top of a doc, read as flat
`key: value` lines. Pure: text in, block out. Stdlib only, so no YAML semantics: a value is
its raw text, and `on` is the string "on", never a boolean.

Gage never reads "could not see" as "not selected". A block it cannot read is named, and if
a line of it starts with the selected key, the doc might belong to the selection, so `check`
fails on it rather than skip it. A value Gage cannot compare (a nested map, a multi-line
scalar, a flow map, an anchor, a duplicated key) is None, never a guess.

Every scan here is linear: a doc is untrusted input, and a lazy key regex took over a
second on one line of 20,000 spaces."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Values = tuple[str, ...] | None


@dataclass(frozen=True)
class Block:
    """`kind` is "none" (no front matter), "yaml" (read) or "unread" (a block Gage cannot
    read, with `reason`). `fields` maps each top-level key to its values, or to None when
    they cannot be compared. `heads` holds every key that starts a line anywhere in the
    block, read or not, nested ones included: what makes an unreadable block matter."""
    kind: Literal["none", "yaml", "unread"]
    reason: str = ""
    fields: dict[str, Values] = field(default_factory=dict)
    heads: frozenset[str] = frozenset()


NONE = Block("none")
_QUOTES = ('"', "'")


def _is_item(line: str) -> bool:
    """A block list item: `-` alone or followed by whitespace."""
    return line.startswith("-") and (len(line) == 1 or line[1] in " \t")


def _rest_is_comment(rest: str) -> bool:
    rest = rest.strip()
    return not rest or rest.startswith("#")


def _quoted(s: str) -> tuple[str, str] | None:
    """(inner text, what follows the closing quote) for `s` opening with a quote, or None
    when the quote never closes."""
    end = s.find(s[0], 1)
    return (s[1:end], s[end + 1:]) if end > 0 else None


def _key(line: str) -> tuple[str, str] | None:
    """(key, raw value) for a key line, else None. A key is the text before the first `:`
    followed by whitespace or the line's end, quoted or not. A backtick, `#` or list
    marker first means prose, a comment or an item, never a key."""
    if not line or line[0] in " \t#`" or _is_item(line):
        return None
    if line.startswith(_QUOTES):
        q = _quoted(line)
        if q is None or not q[1].startswith(":") or (len(q[1]) > 1 and q[1][1] not in " \t"):
            return None
        return q[0], q[1][1:]
    i = line.find(":")
    while i != -1 and i + 1 < len(line) and line[i + 1] not in " \t":
        i = line.find(":", i + 1)
    if i <= 0:
        return None
    key = line[:i].strip()
    return (key, line[i + 1:]) if key else None


def _scalar(raw: str) -> str | None:
    """One scalar's text, or None when it cannot be compared: an anchor, alias, tag or
    flow collection, or a quoted scalar with text after its closing quote."""
    raw = raw.strip()
    if raw.startswith(_QUOTES):
        q = _quoted(raw)
        return q[0] if q is not None and _rest_is_comment(q[1]) else None
    if raw[:1] in ("&", "*", "!", "[", "{", "|", ">"):
        return None
    for mark in (" #", "\t#"):  # a plain scalar's comment
        if (i := raw.find(mark)) != -1:
            raw = raw[:i]
    return raw.strip()


def _flow_list(raw: str) -> Values:
    """An inline `[a, 'b']` list, split outside quotes; None if it nests or never closes."""
    items, cur, i = [], "", 1
    while i < len(raw):
        c = raw[i]
        if c in _QUOTES:
            end = raw.find(c, i + 1)
            if end == -1:
                return None
            cur += raw[i:end + 1]
            i = end + 1
            continue
        if c in "[{":
            return None
        if c in ",]":
            if cur.strip():
                if (v := _scalar(cur)) is None:
                    return None
                items.append(v)
            cur = ""
            if c == "]":
                return tuple(items) if _rest_is_comment(raw[i + 1:]) else None
        else:
            cur += c
        i += 1
    return None


def _value(raw: str) -> tuple[str, Values]:
    """(shape, values): shape "empty" (a block list may follow), "flow" (an inline list), "scalar", or
    "opaque" (values None)."""
    raw = raw.strip()
    if _rest_is_comment(raw):
        return "empty", ()
    if raw.startswith("["):
        got = _flow_list(raw)
        return ("flow", got) if got is not None else ("opaque", None)
    v = _scalar(raw)
    return ("scalar", (v,)) if v is not None else ("opaque", None)


def _heads(lines: list[str], toml: bool) -> frozenset[str]:
    out = set()
    for line in lines:
        line = line.lstrip()
        if toml:
            i = line.find("=")
            key = line[:i].strip() if i > 0 else ""
            if key.startswith(_QUOTES) and (q := _quoted(key)) is not None:
                key = q[0]
            if key and not key.startswith(("#", "[")):
                out.add(key)
        elif (k := _key(line)) is not None:
            out.add(k[0])
    return frozenset(out)


def _closed(lines: list[str], fence: tuple[str, ...]) -> int | None:
    """The index of the closing fence, or None: an unclosed `---` is a thematic break."""
    return next((i for i, line in enumerate(lines[1:], 1) if line.rstrip() in fence), None)


def parse(text: str) -> Block:
    """The front matter at the top of `text`. Lines end in LF or CRLF; a lone CR is not a
    line end, so a classic-Mac file has none."""
    lines = [line.removesuffix("\r") for line in text.removeprefix("\ufeff").split("\n")]
    first = lines[0].rstrip()
    if first == "+++":
        end = _closed(lines, ("+++",))
        if end is None:
            return NONE
        return Block("unread", "TOML front matter", heads=_heads(lines[1:end], toml=True))
    if first != "---":
        return NONE
    end = _closed(lines, ("---", "..."))
    if end is None:
        return NONE
    body = lines[1:end]
    heads = _heads(body, toml=False)
    fields: dict[str, Values] = {}
    current: str | None = None   # the key whose value the following lines continue
    shape = ""                   # that value's shape, per `_value`
    seen: set[str] = set()
    for n, line in enumerate(body, 2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[0] in " \t" or _is_item(line):
            if current is None:
                return Block("unread", f"line {n}: an indented line or list item before any key", heads=heads)
            item = line.strip()
            if shape in ("empty", "list") and _is_item(item) and fields[current] is not None:
                v = _scalar(item[1:]) if _key(item[1:].strip()) is None and not _is_item(item[1:].strip()) else None
                shape = "list"
                fields[current] = None if v is None else (*(fields[current] or ()), v)
            else:
                shape = "opaque"     # a nested map, or a scalar running onto more lines
                fields[current] = None
            continue
        k = _key(line)
        if k is None:
            return Block("unread", f"line {n}: not a key, list item or comment", heads=heads)
        current, raw = k
        shape, values = _value(raw)
        # A duplicated key cannot be compared: YAML refuses it, and which copy wins is a guess.
        fields[current] = None if current in seen else values
        seen.add(current)
    return Block("yaml", fields=fields, heads=heads)


def matches(block: Block, key: str, values: frozenset[str]) -> bool | None:
    """Whether `block` selects for `key` in `values`: True, False, or None when the key's
    value cannot be compared. A list matches by containment."""
    if key not in block.fields:
        return False
    got = block.fields[key]
    if got is None:
        return None
    return any(v in values for v in got)
