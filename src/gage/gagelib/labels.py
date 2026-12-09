"""UI labels: the text a doc's house style marks as interface text, checked against the
string catalogs the repository declares. Both are declared, never guessed, because what
marks a label is a style guide's rule (bold in one, a `:guilabel:` role in another):

    locale/**/*.po   gage-catalog          a file holding the interface's strings
    docs/**          gage-label=bold       how docs under this path mark a label

A label is live while any catalog holds it, after normalizing (case, spacing, a trailing
ellipsis or colon, an access-key `&` or `_`, a gettext `Context|` prefix) and allowing a
catalog string's placeholders (`%{name}`, `%s`, `{0}`) to stand for any text, or while the
code shows it whole, as an untranslated page does; an echo (`gage-echo`, or a translation
nothing marks) shows nothing. A label no longer live is drift when the
doc quotes, case included, a string a commit removed from a catalog; otherwise it was never
interface text as written (emphasis, another product's text, a typo) and only warns. Git runs
through `repo`'s runner."""
from __future__ import annotations

import html
import json
import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import history, repo, resolve, scope
from .mentions import REMOVAL, Mention, _prose
from .model import Change

CATALOG_ATTR = "gage-catalog"
# A file that repeats interface strings whose source is elsewhere (a translation, a snapshot):
# its text never keeps a label live, or a translation still holding a string the source
# dropped would hide the removal for as long as it lags. Names are untouched.
ECHO_ATTR = "gage-echo"
# Formats that are an echo unless marked: never code, so a catalog or nothing. A closed list on
# purpose: `_format` also reads .ts, .xml, .yml, .yaml and .properties, which are often code.
ECHO_SUFFIXES = (".po", ".pot", ".strings", ".stringsdict", ".xliff", ".xlf", ".resx")
# What `_shown` leaves out: a file marked `gage-echo`, and one of those formats unless marked
# `-gage-echo`. A marked catalog is left out too, harmlessly: `Catalogs` already holds it. git
# weighs these attributes from the work tree, never from an older commit searched.
_ECHO_SPEC = (f":(exclude,attr:{ECHO_ATTR})",
              *(f":(exclude,icase,glob,attr:!{ECHO_ATTR})**/*{s}" for s in ECHO_SUFFIXES))
LABEL_ATTR = "gage-label"
MARKERS = ("bold", "italic", "quote", "guilabel", "code")  # and tag-<Element>, for an HTML or MDX element,
# and shortcode-<name>[:<attr>], for a site generator's shortcode carrying the catalog's own key
# Under `code`, a code span is a label only when some catalog holds or held it; otherwise it
# is code, read as a name as always, and never warned about as a label.
CODE_LABEL = "code-label"
TAG = re.compile(r"tag-([A-Za-z][\w.-]*)")
SHORTCODE = re.compile(r"shortcode-([A-Za-z][\w./-]*)(?::([A-Za-z][\w-]*))?")
# A shortcode passes the catalog's key itself, so it is compared exactly, case and context
# included: a key in another case no longer looks its string up.
KEY_LABEL = "key-label"
_KEYED = "\0"  # marks a key's pending form in the catalog walk, apart from any label's
MARKER_NAMES = f"{', '.join(MARKERS)}, tag-<Element> or shortcode-<name>[:<attr>]"

# Markers, each with the group holding the label.
_BOLD = [re.compile(r"\*\*(?![\s*])(.+?)(?<![\s*])\*\*"), re.compile(r"(?<![\w_])__(?![\s_])(.+?)(?<![\s_])__(?![\w_])"),
         re.compile(r"<(?:b|strong)\b[^>]*>(.+?)</(?:b|strong)>", re.I)]
_ITALIC = [re.compile(r"(?<![*\w])\*(?![\s*])([^*]+?)(?<![\s*])\*(?![*\w])"),
           re.compile(r"(?<![\w_])_(?![\s_])([^_]+?)(?<![\s_])_(?![\w_])"),
           re.compile(r"<(?:em|i)\b[^>]*>(.+?)</(?:em|i)>", re.I)]
_QUOTE = [re.compile(r"“([^”]+)”"), re.compile(r'(?<![=\w])"([^"\n]+)"(?!\w)')]
_GUILABEL = [re.compile(r"(?::|\{)(?:guilabel|menuselection)(?::|\})`([^`]+)`")]
_SPLIT = re.compile(r"\s+(?:>|›|»|→|->|-->)\s+|\s*-->\s*")
_CODE_SPAN = re.compile(r"(`+)(?!`)(.*?)(?<!`)\1(?!`)")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_FENCE = re.compile(r"^\s*(```+|~~~+)")
_PLACEHOLDER = re.compile(r"%\{[^}]*\}|%\([^)]*\)[a-z]|%(?:\d+\$)?[-+#0]*\d*(?:\.\d+)?[sdifuxXeEgGcp@]|\{\{[^}]*\}\}|\$\{[^}]*\}"
                          r"|\{[^{}]*\}|<[a-z][^>]*/>")
_ELLIPSIS = re.compile(r"(?:…|\.\.\.|:)+$")


def markers(value: str) -> tuple[list[str], list[str]]:
    """(the markers a `gage-label` value names, the parts it names that are no marker)."""
    good: list[str] = []
    bad: list[str] = []
    for part in (p for p in value.split(",") if p):
        (good if part in MARKERS or TAG.fullmatch(part) or SHORTCODE.fullmatch(part) else bad).append(part)
    return good, bad


def normalize(text: str, fold: bool = True) -> str:
    """How a label and a catalog string compare: spacing aside, an access key's `&` or `_`
    dropped, a trailing ellipsis or colon dropped, and with `fold` case aside. Liveness
    folds case, so a label in any case is live; drift does not, so a doc is told its label
    left only when it quotes the interface's text exactly."""
    text = re.sub(r"&(?=\w)|(?<![\w_])_(?=\w)", "", text.replace("&&", "&"))
    text = _ELLIPSIS.sub("", " ".join(text.split())).strip()
    return text.casefold() if fold else text


def _shortcode(name: str, attr: str | None) -> list[re.Pattern[str]]:
    """A shortcode `{{< name ... >}}` or `{{% name ... %}}` on one line: its `attr="..."`
    value, or without `attr` its first quoted argument or the text it encloses. Only
    double-quoted values are read, up to the first quote."""
    n, o, c = re.escape(name), r"\{\{[<%]\s*", r"\s*[>%]\}\}"
    if attr:
        return [re.compile(rf'{o}{n}\s[^}}]*?(?<![\w-]){re.escape(attr)}\s*=\s*"([^"]+)"')]
    return [re.compile(rf'{o}{n}\s+"([^"]+)"'), re.compile(rf"{o}{n}{c}(.+?){o}/{n}{c}")]


def _patterns(names: Sequence[str]) -> list[tuple[re.Pattern[str], bool, str]]:
    """(regex, whether its matches split into a menu path, the mention kind) for the
    markers `names`."""
    out: list[tuple[re.Pattern[str], bool, str]] = []
    for name in names:
        if name == "bold":
            out += [(p, True, "label") for p in _BOLD]
        elif name == "italic":
            out += [(p, True, "label") for p in _ITALIC]
        elif name == "quote":
            out += [(p, False, "label") for p in _QUOTE]
        elif name == "guilabel":
            out += [(p, True, "label") for p in _GUILABEL]
        elif m := TAG.fullmatch(name):
            out.append((re.compile(rf"<{re.escape(m.group(1))}\b[^>]*>(.+?)</{re.escape(m.group(1))}>"), True, "label"))
        elif m := SHORTCODE.fullmatch(name):
            out += [(p, False, KEY_LABEL) for p in _shortcode(m.group(1), m.group(2))]
    return out


_WRAPS = {"*": "*", "_": "_", '"': '"', "'": "'", "“": "”", "‘": "’"}


def _unwrap(part: str) -> str:
    """`part` without the marks wrapping it whole (`"Save"`, `*Save*`): a quote inside a
    label (`Add as "Needing edit"`) is the interface's own text."""
    part = part.strip()
    while len(part) > 1 and _WRAPS.get(part[0]) == part[-1]:
        part = part[1:-1].strip()
    return part


def extract(doc: str, text: str, names: Sequence[str]) -> list[Mention]:
    """The labels `doc` marks with the markers `names`, each part of a menu path
    (`Settings > General`, `File --> Save`) its own label. Code blocks and code spans are
    skipped, a link keeps its text, and text holding a URL or a backtick is no label."""
    patterns = _patterns(names)
    out: list[Mention] = []
    fence: str | None = None
    literal_indent: int | None = None  # a reStructuredText literal block's opening line's indent
    for n, line in enumerate(text.split("\n"), 1):
        if m := _FENCE.match(line):
            if fence is None:
                fence = m.group(1)[0]
            elif m.group(1)[0] == fence:
                fence = None
            continue
        if fence:
            continue
        indent = len(line) - len(line.lstrip())
        if literal_indent is not None:
            if not line.strip() or indent > literal_indent:
                continue
            literal_indent = None
        if line.rstrip().endswith("::") and not line.lstrip().startswith(".. "):
            literal_indent = indent
        elif line.lstrip().startswith((".. code", ".. sourcecode", ".. literalinclude")):
            literal_indent = indent
        prose = _CODE_SPAN.sub(lambda c: " " * len(c.group(0)), line)  # a role's text is a code span
        if "code" in names:
            for c in _CODE_SPAN.finditer(line):
                if not line[:c.start()].endswith((":", "}")):  # a role's text, which guilabel reads
                    out += [Mention(doc, n, part.strip(), CODE_LABEL) for part in _SPLIT.split(c.group(2))
                            if part.strip() and len(part.strip()) <= 80 and normalize(part)]
        found: list[tuple[str, str]] = []
        bare = prose  # the line without its labels, to read a removal note in ("**Export** was removed")
        for pattern, menu, kind in patterns:
            for m in pattern.finditer(line if pattern in _GUILABEL else prose):
                bare = bare.replace(m.group(0), " ")
                if kind == KEY_LABEL:  # the catalog's key whole, whatever it holds
                    if key := _key_form(m.group(1)):
                        found.append((key, kind))
                    continue
                span = _LINK.sub(r"\1", m.group(1))
                for part in (_SPLIT.split(span) if menu else [span]):
                    part = _unwrap(part)
                    if part and len(part) <= 80 and "`" not in part and "://" not in part and normalize(part):
                        found.append((part, kind))
        noted = bool(found) and bool(REMOVAL.search(_prose(bare)))
        out += [Mention(doc, n, part, kind, noted=noted) for part, kind in found]
    return sorted(set(out), key=lambda m: (m.line, m.text))


# --- catalogs ----------------------------------------------------------------------------------

def _format(path: str) -> str:
    ext = posixpath.splitext(path)[1].lower()
    return {".po": "po", ".pot": "po", ".strings": "strings", ".xml": "xml", ".resx": "xml", ".ts": "xml",
            ".stringsdict": "xml", ".xliff": "xml", ".xlf": "xml", ".yml": "yaml", ".yaml": "yaml",
            ".properties": "properties"}.get(ext, "quoted")


_QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
_XML_MARKUP = re.compile(r"<!--.*?-->|<\?.*?\?>|<![A-Z][^>]*>|<[^>]*>", re.S)
_CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
_YAML_KEY = re.compile(r"""(?:"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s"'#].*?)\s*:(?:\s+(.*))?$""")
_YAML_BLOCK = re.compile(r"[|>][-+0-9]*\s*(?:#.*)?$")
_PROPERTY = re.compile(r"\s*(?:\\.|[^=:\s\\])+\s*[=:\s]\s*(.*)$", re.S)


def _unquote(body: str) -> str:
    try:
        return str(json.loads(f'"{body}"'))
    except ValueError:
        return body.replace('\\"', '"')


def strings_in(text: str, fmt: str) -> Iterator[str]:
    """The interface strings a catalog's `text` in format `fmt` holds, as written. `text` may
    be a diff hunk's removed lines, which start and end anywhere in the file."""
    if fmt == "xml":
        yield from _xml(text)
    elif fmt == "yaml":
        yield from _yaml(text)
    elif fmt == "properties":
        yield from _properties(text)
    elif fmt == "po":
        yield from _po(text)
    else:  # .strings, JSON, .xcstrings, .arb and anything else: every quoted string
        yield from (_unquote(q) for q in _QUOTED.findall(text))


def _po(text: str) -> Iterator[str]:
    """Each `msgid` and `msgid_plural`, joined over its continuation lines."""
    held: list[str] | None = None
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith(("msgid ", "msgid_plural ")):
            if held is not None:
                yield "".join(held)
            q = _QUOTED.search(s)
            held = [_unquote(q.group(1))] if q else []
        elif s.startswith('"') and held is not None:
            held += [_unquote(q.group(1)) for q in _QUOTED.finditer(s)]
        elif held is not None:
            yield "".join(held)
            held = None
    if held is not None:
        yield "".join(held)


def _xml(text: str) -> Iterator[str]:
    """Element text, entities decoded and CDATA read, over lines too. A fragment's leading
    tail of a tag and trailing head of one are dropped."""
    text = _CDATA.sub(lambda m: html.escape(m.group(1), quote=False), text)
    if (gt := text.find(">")) != -1 and (text.find("<") == -1 or gt < text.find("<")):
        text = text[gt + 1:]
    if (lt := text.rfind("<")) > text.rfind(">"):
        text = text[:lt]
    for part in _XML_MARKUP.split(text):
        if t := html.unescape(part).strip():
            yield t


def _yaml(text: str) -> Iterator[str]:
    """Each scalar value, a key's or a list item's: quoted, plain (a ` #` comment cut) or a
    `|` or `>` block. Keys, anchors' names and aliases are not interface text."""
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        s = line.lstrip()
        indent = len(line) - len(s)
        item = False
        while s == "-" or s.startswith("- "):
            s, item = s[1:].lstrip(), True
        if not s or s.startswith("#"):
            continue
        if m := _YAML_KEY.match(s):
            value = (m.group(1) or "").strip()
        elif item:
            value = s
        else:
            continue  # a plain scalar's continuation or a marker: never a value of its own
        value = re.sub(r"^(?:[&!]\S*\s+)+", "", value)
        if _YAML_BLOCK.match(value):
            body: list[str] = []
            while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
                body.append(lines[i].strip())
                i += 1
            value = ("\n" if value.startswith("|") else " ").join(body).strip()
            if value:
                yield value
        elif value.startswith('"'):
            if q := _QUOTED.match(value):
                yield _unquote(q.group(1))
        elif value.startswith("'"):
            if q := re.match(r"'((?:[^']|'')*)'", value):
                yield q.group(1).replace("''", "'")
        elif value and not value.startswith(("*", "[", "{", "#")):
            yield re.split(r"\s#", value, maxsplit=1)[0].strip()


def _properties(text: str) -> Iterator[str]:
    """Each value, joined over lines a trailing backslash continues, its escapes decoded."""
    logical: list[str] = []
    joining = False
    for line in text.split("\n"):
        part = line.lstrip() if joining else line
        cont = (len(part) - len(part.rstrip("\\"))) % 2 == 1
        part = part[:-1] if cont else part
        if joining:
            logical[-1] += part
        else:
            logical.append(part)
        joining = cont
    for line in logical:
        if line.lstrip().startswith(("#", "!")):
            continue
        if (m := _PROPERTY.match(line)) and (value := m.group(1).strip()):
            yield re.sub(r"\\u([0-9a-fA-F]{4})|\\(.)", lambda e: chr(int(e.group(1), 16)) if e.group(1)
                         else {"t": "\t", "n": "\n"}.get(e.group(2), e.group(2)), value)


def _forms(s: str, fold: bool = True) -> set[str]:
    """`s` and, for a gettext context string (`Namespace|Label`), the label after the last
    `|`: GNU gettext's sgettext convention, which `s_()`-style helpers follow."""
    out = {normalize(s, fold)}
    if "|" in s:
        out.add(normalize(s.rsplit("|", 1)[1], fold))
    return out - {""}


# A template's own text must hold this many letters or digits, so `%{a} of %{b}` or a lone
# `%s` never stands for every label.
TEMPLATE_TEXT = 4


def template(form: str) -> re.Pattern[str] | None:
    """The pattern a normalized catalog string with placeholders matches, each placeholder
    standing for any text; None when it has no placeholder or too little text of its own."""
    parts = _PLACEHOLDER.split(form)
    if len(parts) < 2 or sum(c.isalnum() for c in "".join(parts)) < TEMPLATE_TEXT:
        return None
    return re.compile(".+?".join(re.escape(p) for p in parts))


_WORD = re.compile(r"\w+")


def _key(form: str) -> str:
    """The longest word of a template's own text that no placeholder touches, so any label
    the template matches holds that word whole; "" when every word touches one."""
    parts = _PLACEHOLDER.split(form)
    words = [m.group() for i, part in enumerate(parts) for m in _WORD.finditer(part)
             if not (m.start() == 0 and i > 0) and not (m.end() == len(part) and i < len(parts) - 1)]
    return max(words, key=len, default="")


@dataclass
class Catalogs:
    """The interface strings a repository's catalogs hold at one revision."""
    paths: list[str] = field(default_factory=list)
    held: set[str] = field(default_factory=set)
    exact: set[str] = field(default_factory=set)  # the same, case kept
    keys: set[str] = field(default_factory=set)  # each string as `_key_form` gives it: what a key names
    # templates by a whole word of their own text, so a label tries only those sharing one:
    # A large catalog holds thousands, and every label against every one is millions of tries
    templates: dict[str, list[re.Pattern[str]]] = field(default_factory=dict)
    count: int = 0  # distinct strings read, each counted once whatever forms it is held under

    def holds(self, label: str) -> bool:
        n = normalize(label)
        return n in self.held or self._templated(n)

    def quotes(self, label: str) -> bool:
        """Whether a catalog holds `label` as written, case included; a template in any case."""
        return normalize(label, False) in self.exact or self._templated(normalize(label))

    def add(self, form: str) -> None:
        """Hold the normalized `form`, as a template too when it has placeholders."""
        self.held.add(form)
        if t := template(form):
            self.templates.setdefault(_key(form), []).append(t)

    def _templated(self, n: str) -> bool:
        return any(t.fullmatch(n) for w in {"", *_WORD.findall(n)} for t in self.templates.get(w, ()))


def catalogs_named(root: Path, paths: list[str], rev: str | None) -> list[str]:
    """Of `paths`, those the `gage-catalog` attribute marks at `rev`."""
    states = repo.attributes(root, paths, (CATALOG_ATTR,), rev)
    return sorted(p for p, s in states.items() if _marked(s, CATALOG_ATTR))


def _marked(state: dict[str, str], attr: str) -> bool:
    """Whether `state` sets `attr`, bare or with a value."""
    return state.get(attr) not in (None, "unset", "unspecified")


def untracked_catalogs(root: Path) -> list[str]:
    """The files `gage-catalog` marks that git does not track: unstaged, they read as no catalog."""
    return catalogs_named(root, repo.untracked(root), None)


def echoes(root: Path, tracked: list[str], rev: str | None) -> list[str]:
    """Of `tracked`, the files in an echo format that no attribute marks: not `gage-catalog`,
    and `gage-echo` unspecified, the one state `_ECHO_SPEC`'s default reads as an echo (a
    value such as `gage-echo=yes` is neither set nor unspecified to git, so it reads as code).
    Their strings keep no label live, which a writer who meant one as the source catalog
    needs to hear."""
    fmt = [p for p in tracked if p.casefold().endswith(ECHO_SUFFIXES)]
    states = repo.attributes(root, fmt, (CATALOG_ATTR, ECHO_ATTR), rev)
    return sorted(p for p, s in states.items()
                  if not _marked(s, CATALOG_ATTR) and s.get(ECHO_ATTR) in (None, "unspecified"))


def catalogs(root: Path, tracked: list[str], rev: str | None) -> Catalogs:
    """The catalogs `tracked` holds at `rev` (those the `gage-catalog` attribute marks), read."""
    paths = catalogs_named(root, tracked, rev)
    out = Catalogs(paths)
    texts = repo.read_many(root, paths, rev) if rev is not None else {
        p: body for p in paths if (body := _read(root / p)) is not None}
    seen: set[str] = set()
    for path, text in texts.items():
        for s in strings_in(text, _format(path)):
            seen.add(s)
            forms = _forms(s)
            for f in forms:
                out.add(f)
            out.exact |= _forms(s, False)
            out.keys.add(_key_form(s))
    out.count = len(seen)
    return out


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


# What code shows whole, one pass each: a string literal in either quote, an element's
# text, and a line of plain text alone, as an element's text in a template is.
_SHOWN = (["-o", "-E", '"[^"]{1,120}"'], ["-o", "-E", "'[^']{1,120}'"], ["-o", "-E", ">[^<>]{1,120}<"],
          ["-E", '^[[:space:]]*[[:alpha:]][^"<>=;(){}]{0,119}$'])


def shown(root: Path, rev: str | None) -> tuple[frozenset[str], frozenset[str]]:
    """`_shown`, cached for a commit only: the work tree and index change under a process.
    The echo pathspecs read the work tree's .gitattributes even at a commit, which a run
    never changes, so the cache still holds."""
    return _shown(root, rev) if rev in (repo.WORKTREE, repo.INDEX) else _shown_at(root, rev)


@lru_cache(maxsize=4)
def _shown_at(root: Path, rev: str) -> tuple[frozenset[str], frozenset[str]]:
    return _shown(root, rev)


def _shown(root: Path, rev: str | None) -> tuple[frozenset[str], frozenset[str]]:
    """(every text the repository's non-doc files at `rev` show whole, echoes left out,
    normalized with case folded; the same with case kept). Whole is a string literal (`"Save"`, `'Save'`), an
    element's text (`>Save<`), or a line of its own; a word inside an identifier or a
    sentence is not. Measured on Zulip: four passes, under two seconds; a search per label
    took 40 seconds for 300 labels."""
    exact: set[str] = set()
    for args in _SHOWN:
        for hit in repo.grep_lines(root, args, rev, scope.DOC_GLOBS, _ECHO_SPEC):
            exact.add(normalize(hit[1:-1] if args[0] == "-o" else hit, False))
    return frozenset(t.casefold() for t in exact), frozenset(exact)


def missing_from(root: Path, rev: str | None, cats: Catalogs, found: list[Mention]) -> list[Mention]:
    """The labels of `found` no longer live at `rev`: a key no catalog or code holds as
    written, any other label none holds in any case."""
    alive = live(root, rev, cats, {m.text for m in found if m.kind != KEY_LABEL})
    keys = keyed(cats, {m.text for m in found if m.kind == KEY_LABEL})
    return [m for m in found if (m.text not in keys if m.kind == KEY_LABEL else normalize(m.text) not in alive)]


def _key_form(s: str) -> str:
    """A key as compared: spacing collapsed and nothing else, since a key is an identifier
    the site looks up, so case, context, punctuation and access keys all count."""
    return " ".join(s.split())


def keyed(cats: Catalogs, texts: Iterable[str]) -> set[str]:
    """Of the keys `texts`, those a catalog holds. Never the code: a key names a catalog
    string, and one only the code shows looks nothing up."""
    return {t for t in texts if _key_form(t) in cats.keys}


def live(root: Path, rev: str | None, cats: Catalogs, texts: Iterable[str]) -> set[str]:
    """Of the labels `texts`, normalized, those live at `rev` in any case: a catalog holds
    them, or the code shows them whole, as interface text nobody translated is."""
    texts = set(texts)
    held = {normalize(t) for t in texts if cats.holds(t)}
    rest = {normalize(t) for t in texts} - held
    return held | (rest & shown(root, rev)[0] if rest else set())


def quoted(root: Path, rev: str | None, cats: Catalogs, texts: Iterable[str]) -> set[str]:
    """Of the labels `texts`, as written, those a catalog or the code at `rev` holds exactly,
    case included: what a doc may be told it no longer matches."""
    texts = set(texts)
    held = {t for t in texts if cats.quotes(t)}
    rest = texts - held
    return held | ({t for t in rest if normalize(t, False) in shown(root, rev)[1]} if rest else set())


def declared(root: Path, docs: list[str], rev: str | None) -> tuple[dict[str, list[str]], list[str]]:
    """(each doc's markers, as its `gage-label` attribute names them; one line per value
    naming no marker)."""
    out: dict[str, list[str]] = {}
    errors: set[str] = set()
    for doc, state in repo.attributes(root, docs, (LABEL_ATTR,), rev).items():
        value = state.get(LABEL_ATTR, "unspecified")
        if value in ("unspecified", "unset"):
            continue
        if value == "set":
            errors.add(f"{LABEL_ATTR} needs a value naming the marker: {MARKER_NAMES}")
            continue
        good, bad = markers(value)
        if good:
            out[doc] = good
        if bad:
            errors.add(f"{LABEL_ATTR}={value}: {', '.join(bad)} names no marker; use {MARKER_NAMES}")
    return out, sorted(errors)


def removals(root: Path, labels: Iterable[str], rev: str | None = repo.WORKTREE,
             limit: int | None = None, keys: Iterable[str] = ()) -> dict[str, Change]:
    """For each label, as written, the newest commit whose diff removed a catalog line
    holding it exactly, case included (a template in any case). Called only for labels no
    catalog holds now, so that commit is when the label left the interface. A label absent
    from the result was never a catalog string as written. Each of `keys` matches only a
    removed string whole, under `_KEYED`, never a context's label or a template."""
    by_form: dict[str, set[str]] = {}
    for t in labels:
        by_form.setdefault(normalize(t, False), set()).add(t)
    for t in keys:
        by_form.setdefault(_KEYED + _key_form(t), set()).add(t)
    pending = set(by_form)
    start = repo._history_start(root, rev)
    if start is None or not pending:
        return {}
    out: dict[str, Change] = {}
    sha = date = ""
    fmt = "quoted"
    in_hunk = False
    block: list[str] = []

    def flush() -> None:
        for s in strings_in("\n".join(block), fmt):
            if (k := _KEYED + _key_form(s)) in pending:
                out.update((key, Change(sha, date)) for key in by_form[k])
                pending.discard(k)
            for f in _forms(s, False):
                t = template(f.casefold())
                for form in [f] if f in pending else [p for p in pending if not p.startswith(_KEYED)
                                                      and t.fullmatch(p.casefold())] if t else []:
                    for label in by_form[form]:
                        out[label] = Change(sha, date)
                    pending.discard(form)
        block.clear()

    # The catalog paths named, never `:(attr:gage-catalog)`: git then weighs attributes for
    # every path of every commit, ten times slower on Zulip (20 seconds against 2). A path
    # history deleted or renamed counts when the attribute marks it.
    ever = {p for p, _ in history.path_changes(root, rev)}
    paths = catalogs_named(root, repo.tracked(root, rev) + sorted(ever), rev)
    if not paths:
        return {}
    cap = [] if limit is None else ["-n", str(limit)]
    with closing(repo._stream(root, "log", *cap, *start, "--format=%x00%H %cs", "-p", "--no-renames", "-U0",
                              "--no-color", "--no-textconv", "--no-ext-diff", "--no-show-signature",
                              "--", *paths)) as lines:
        for line in lines:
            if line.startswith("-") and in_hunk:
                block.append(line[1:])
                continue
            flush()
            if not pending:
                break
            if line.startswith("\0"):
                sha, date = line[1:].split(" ", 1)
                in_hunk = False
            elif line.startswith("diff --git "):
                in_hunk = False
                fmt = _format(line.rsplit(" b/", 1)[-1].removesuffix('"'))
            elif line.startswith("@@"):
                in_hunk = True
        flush()
    return out


@dataclass
class Summary:
    """What a run read for labels: shown on its first lines, so a run with none says so."""
    docs: int = 0
    labels: int = 0
    catalogs: int = 0
    strings: int = 0
    errors: list[str] = field(default_factory=list)
    # (doc, line, text) of code spans a catalog holds: UI text, so never read as code names
    spans: set[tuple[str, int, str]] = field(default_factory=set)
    untracked: list[str] = field(default_factory=list)  # catalogs marked but never staged


def check_labels(root: Path, tracked: list[str], docs: list[str], read: Callable[[list[str]], dict[str, str]],
                 rev: str | None, limit: int | None = None) -> tuple[list[Mention], list[resolve.Finding], Summary]:
    """(every label the `docs` mark, a finding for each no catalog holds, what was read), the
    marked docs' texts from `read`. A label a catalog lost is dated drift (`removed-label`);
    one no catalog ever held is `unknown-label`."""
    marked, errors = declared(root, docs, rev)
    if not marked:
        return [], [], Summary(errors=errors)
    texts = read(sorted(marked))
    found = [m for doc, names in marked.items() if doc in texts for m in extract(doc, texts[doc], names)]
    cats = catalogs(root, tracked, rev)
    missing = missing_from(root, rev, cats, found)
    dated = removals(root, {m.text for m in missing if m.kind != KEY_LABEL}, rev, limit,
                     {m.text for m in missing if m.kind == KEY_LABEL})
    findings = [resolve.Finding(m, "removed-label", m.text, dated[m.text]) if m.text in dated
                else resolve.Finding(m, "unknown-label", m.text) for m in missing
                if m.kind != CODE_LABEL or m.text in dated]
    found, spans = _settle(found, set(missing), {f.mention for f in findings})
    return found, findings, Summary(len(marked), len(found), len(cats.paths), cats.count, errors, spans,
                                    untracked_catalogs(root) if rev is None and not cats.paths else [])


def _settle(found: list[Mention], missing: set[Mention], flagged: set[Mention]
            ) -> tuple[list[Mention], set[tuple[str, int, str]]]:
    """(the labels, without the code spans that are code; where the code spans that are UI
    text sit). A code span is UI text when a catalog holds it (it is not `missing`) or a
    finding dates it to one (`flagged`)."""
    out = [m for m in found if m.kind != CODE_LABEL or m not in missing or m in flagged]
    return out, {(m.doc, m.line, m.text) for m in out if m.kind == CODE_LABEL}


def in_change(root: Path, base: str, head: str, docs: list[str], read: Callable[[list[str]], dict[str, str]],
              added: dict[str, set[int]], limit: int | None
              ) -> tuple[list[Mention], list[tuple[resolve.Finding, str]], Summary]:
    """(the labels `docs` mark at `head`, each one a change from `base` makes false with
    its `check` reason, what was read). A label every catalog held at `base` and none holds
    at `head` is `label-gone`, or `removed-noted` in a removal note. On a line the change
    adds, a label a catalog lost earlier is `cites-drift` and one never in a catalog is
    `label-unknown`."""
    marked, errors = declared(root, docs, head)
    if not marked:
        return [], [], Summary(errors=errors)
    texts = read(sorted(marked))
    found = [m for doc, names in marked.items() if doc in texts for m in extract(doc, texts[doc], names)]
    here = catalogs(root, repo.tracked(root, head), head)
    missing = missing_from(root, head, here, found)
    if not missing:
        found, spans = _settle(found, set(), set())
        return found, [], Summary(len(marked), len(found), len(here.paths), here.count, errors, spans)
    then = catalogs(root, repo.tracked(root, base), base)
    was = (quoted(root, base, then, {m.text for m in missing if m.kind != KEY_LABEL})
           | keyed(then, {m.text for m in missing if m.kind == KEY_LABEL}))
    out: list[tuple[resolve.Finding, str]] = []
    fresh = {m for m in missing if m.line in added.get(m.doc, set()) and m.text not in was}
    dated = removals(root, {m.text for m in fresh if m.kind != KEY_LABEL}, head, limit,
                     {m.text for m in fresh if m.kind == KEY_LABEL})
    for m in missing:
        if m.text in was:
            out.append((resolve.Finding(m, "removed-label", m.text), "removed-noted" if m.noted else "label-gone"))
        elif m in fresh and m.text in dated:
            finding = resolve.Finding(m, "removed-label", m.text, dated[m.text])
            out.append((finding, "removed-noted" if m.noted else "cites-drift"))
        elif m in fresh and m.kind != CODE_LABEL:
            out.append((resolve.Finding(m, "unknown-label", m.text), "label-unknown"))
    found, spans = _settle(found, set(missing), {f.mention for f, _ in out})
    return found, out, Summary(len(marked), len(found), len(here.paths), here.count, errors, spans)


def exposed(root: Path, base: str, head: str, removed: list[tuple[str, str]], tracked: list[str]) -> set[str]:
    """The docs whose labels a change from `base` to `head` can take out of the interface. A
    label leaves only with a string a catalog lost or a removed code line that held it, so
    only those labels (a lost template standing for one included) are weighed, and a doc
    is exposed when one it marks is live no longer."""
    if not removed:
        return set()
    marked, _ = declared(root, [t for t in tracked if scope.is_doc(t)], head)
    if not marked:
        return set()
    texts = repo.read_many(root, sorted(marked), head)
    found = [m for doc, names in marked.items() if doc in texts for m in extract(doc, texts[doc], names)]
    blob = [normalize(t) for _, t in removed]
    # A catalog's lost strings are those it held at `base` and not at `head`, each file read
    # whole: a diff's removed lines cut a string an XML element or a YAML block spreads over.
    changed = catalogs_named(root, sorted({p for p, _ in removed}), base)
    before, after = repo.read_many(root, changed, base), repo.read_many(root, changed, head)
    patterns: list[re.Pattern[str]] = []
    for path in changed:
        fmt = _format(path)
        for s in set(strings_in(before.get(path, ""), fmt)) - set(strings_in(after.get(path, ""), fmt)):
            for f in _forms(s):
                blob.append(f)
                patterns += [p for p in [template(f)] if p]
    joined = "\n".join(blob)
    weighed = {n for m in found if (n := normalize(m.text)) and (n in joined or any(p.fullmatch(n) for p in patterns))}
    if not weighed:
        return set()
    gone = {m.doc for m in missing_from(root, head, catalogs(root, tracked, head),
                                        [m for m in found if normalize(m.text) in weighed])}
    return gone
