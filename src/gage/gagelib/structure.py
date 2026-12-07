"""Code structure through ast-grep, read with the Panoply language table (`_languages`, a
panoply-lib copy): which names the code holds only inside comments and docstrings, where
those comments are, and where a name is defined.

Optional by design. Without ast-grep, or for a language the table lacks or a rule ast-grep
refuses, every answer is "nothing known" and Gage reads by text as before; `available`
says which. ast-grep reads files, so the text read, from the work tree or a revision, is
written to a scratch directory first, at its tracked path."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import _languages as table
from . import mentions as mentions_mod
from . import repo, scope

# ast-grep takes every path on its command line; this keeps one call inside any OS's limit.
FILES_PER_SCAN = 400
SCAN_SECONDS = 300
# Pathspec globs for every file the language table reads.
CODE_GLOBS = tuple(f"**/*.{e}" for e in sorted(table.BY_EXT))


# Every language whose rules ast-grep refused during this run. Kept here, not returned, because
# several readers drop their refused set on purpose (a refused language reads as text there),
# yet the report must still say which rows stopped working: a row a parser upgrade broke
# otherwise degrades without a word. A run calls forget_refused() first.
_refused: set[str] = set()
# Every language whose scan failed (ast-grep gone or stuck) this run, so its note prints once.
_failed: set[str] = set()


def refused() -> frozenset[str]:
    """The languages ast-grep refused a rule for since the last forget_refused()."""
    return frozenset(_refused)


def forget_refused() -> None:
    _refused.clear()
    _failed.clear()


def available() -> bool:
    """Whether ast-grep is on PATH now; looked up each time, since PATH can change."""
    return shutil.which("ast-grep") is not None


def language_of(path: str) -> str | None:
    lang: str | None = table.language_of(path)
    return lang


def texts(root: Path, paths: Iterable[str], rev: str | None) -> dict[str, str]:
    """Each path's text at `rev` (the work tree when None); unreadable files are left out."""
    paths = sorted(set(paths))
    if rev is None:
        out: dict[str, str] = {}
        for p in paths:
            try:
                out[p] = (root / p).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                pass
        return out
    return repo.read_many(root, paths, rev)


def _scan_all(rules_for: dict[str, str], files: dict[str, str]) -> tuple[list[dict[str, Any]], set[str]]:
    """(hits, refused languages) from scanning `files` (path to text) with each language's
    rules in `rules_for`, the files written under a scratch directory at their own paths."""
    by_lang: dict[str, list[str]] = {}
    for p in files:
        lang = language_of(p)
        if lang in rules_for:
            by_lang.setdefault(lang, []).append(p)
    hits: list[dict[str, Any]] = []
    refused: set[str] = set()
    with tempfile.TemporaryDirectory() as tmp:
        for p in (p for ps in by_lang.values() for p in ps):
            dest = Path(tmp) / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(files[p], encoding="utf-8")
        for lang, paths in by_lang.items():
            for i in range(0, len(paths), FILES_PER_SCAN):
                try:
                    # `./` keeps a file named like an option (`-x.py`) a path
                    got, no = table.scan(rules_for[lang], [f"./{p}" for p in paths[i:i + FILES_PER_SCAN]],
                                         cwd=tmp, timeout=SCAN_SECONDS)
                    for h in got:
                        h["file"] = h["file"].removeprefix("./")
                except (OSError, subprocess.TimeoutExpired) as e:
                    # ast-grep gone or stuck: read by text, but its rules are not at fault, so
                    # the report's refused note (which sends the user to fix them) stays out
                    reason = f"no answer within {SCAN_SECONDS}s" if isinstance(e, subprocess.TimeoutExpired) else e
                    if lang not in _failed:
                        _failed.add(lang)
                        print(f"gage: ast-grep failed on {lang} ({reason}), so its structure is missing "
                              "for that code and Gage may have missed drift there", file=sys.stderr)
                    refused.add(lang)
                    break
                if no:
                    refused.add(lang)
                    _refused.add(lang)
                    break
                hits += got
    return hits, refused


def comment_spans(files: dict[str, str]) -> dict[str, list[tuple[int, int]] | None]:
    """Each file's comment and docstring byte spans, or None where nothing is known: a
    language the table lacks, ast-grep missing, or a rule it refused."""
    spans: dict[str, list[tuple[int, int]] | None] = {p: None for p in files}
    if not available():
        return spans
    langs = {lang for p in files if (lang := language_of(p))}
    hits, refused = _scan_all({lang: table.comment_rules(lang) for lang in langs}, files)
    for p in files:
        if language_of(p) in langs - refused:
            spans[p] = []
    for h in hits:
        b = h["range"]["byteOffset"]
        got = spans.get(h["file"])
        if got is not None:
            got.append((b["start"], b["end"]))
    return spans


def _pattern(word: str, whole_word: bool) -> re.Pattern[bytes]:
    w = re.escape(word.encode())
    return re.compile(rb"(?<![A-Za-z0-9_])" + w + rb"(?![A-Za-z0-9_])" if whole_word else w)


def only_in_comments(word: str, text: str, spans: list[tuple[int, int]], whole_word: bool = True) -> bool:
    """Whether every occurrence of `word` in `text` lies inside one of `spans`."""
    at = [m.start() for m in _pattern(word, whole_word).finditer(text.encode("utf-8"))]
    return bool(at) and all(any(a <= i < b for a, b in spans) for i in at)


def comment_only(root: Path, words: Iterable[str], rev: str | None, exclude: Iterable[str],
                 whole_word: bool = True, *, own: bool = False) -> set[str]:
    """Which of `words` the code at `rev` holds only inside comments and docstrings. A comment
    citing a removed name is the stale doc itself, so it must not keep the name live. A
    string literal is not a comment: a name built or looked up from text stays live."""
    words = set(words)
    if not words or not available():
        return set()
    holders = repo.word_files(root, words, rev, exclude, whole_word, own=own)
    candidates = {w: fs for w, fs in holders.items() if w in words and all(language_of(f) for f in fs)}
    if not candidates:
        return set()
    files = texts(root, set().union(*candidates.values()), rev)
    spans = comment_spans(files)
    out = set()
    for w, fs in candidates.items():
        if all(f in files and (s := spans.get(f)) is not None and only_in_comments(w, files[f], s, whole_word)
               for f in fs):
            out.add(w)
    return out


def code_held(root: Path, words: Iterable[str], rev: str | None, exclude: Iterable[str]) -> set[str]:
    """Which of `words` the code at `rev` holds as a name: a node of one of the table's name
    kinds, in a file the table reads. A word only ever in comments, strings or markup is
    not known to have been code. A word whose language ast-grep refused counts as held,
    since nothing says it was not code."""
    words = {w for w in words if re.fullmatch(r"\w+", w)}
    if not words or not available():
        return set()
    holders = {w: {f for f in fs if language_of(f)} for w, fs in repo.word_files(root, words, rev, exclude).items()
               if w in words}
    holders = {w: fs for w, fs in holders.items() if fs}
    if not holders:
        return set()
    files = texts(root, set().union(*holders.values()), rev)
    held = set()
    for w, fs in holders.items():
        langs = {lang for f in fs if f in files and (lang := language_of(f))}
        hits, refused = _scan_all({lang: table.name_rules(lang, w) for lang in langs},
                                  {f: files[f] for f in fs if f in files})
        if hits or refused:
            held.add(w)
    return held


def present(root: Path, words: Iterable[str], exclude: Iterable[str], whole_word: bool = True,
            rev: str | None = repo.WORKTREE, *, own: bool = False) -> set[str]:
    """`repo.present`, less the words the code holds only in comments and docstrings."""
    found = repo.present(root, words, exclude=exclude, whole_word=whole_word, rev=rev, own=own)
    return found - comment_only(root, found, rev, exclude, whole_word, own=own)


# A doctest or REPL line in a docstring is an example, as a fenced block is in a doc.
_EXAMPLE = re.compile(r"^\s*(?:>>>|\.\.\.)(?:\s|$)")


def own_code(root: Path, rev: str | None = repo.WORKTREE) -> list[str]:
    """The files of the repository's own code at `rev` the language table reads: no docs,
    and none .gitattributes marks vendored or generated."""
    return [p for p in repo.own_files(root, scope.NOT_CODE_GLOBS, rev) if language_of(p)]


def comment_mentions(root: Path, paths: list[str], rev: str | None = repo.WORKTREE) -> list[mentions_mod.Mention]:
    """Backticked names and paths in the comments and docstrings of `paths` at `rev`, each a
    mention whose doc is the code file: a comment is a doc the code carries."""
    return mentions_in(texts(root, paths, rev)) if paths and available() else []


def comment_blocks(files: dict[str, str]) -> list[tuple[str, int, int, str]]:
    """Every comment and docstring in `files` as (path, first line, last line, text), lines
    1-based; empty without ast-grep."""
    if not files or not available():
        return []
    hits, _ = _scan_all({lang: table.comment_rules(lang) for lang in {language_of(p) for p in files} if lang}, files)
    return sorted((h["file"], h["range"]["start"]["line"] + 1, h["range"]["end"]["line"] + 1, h["text"]) for h in hits)


def mentions_in(files: dict[str, str]) -> list[mentions_mod.Mention]:
    """`comment_mentions` over texts already read (path to text). Doctest lines are examples
    and are skipped."""
    if not files or not available():
        return []
    hits, _ = _scan_all({lang: table.comment_rules(lang) for lang in {language_of(p) for p in files} if lang}, files)
    out: list[mentions_mod.Mention] = []
    for h in hits:
        first = h["range"]["start"]["line"] + 1
        for i, line in enumerate(h["text"].split("\n")):
            if _EXAMPLE.match(line):
                continue
            for m in mentions_mod.SPAN.finditer(line):
                kind = mentions_mod.classify(m.group(2))
                if kind:
                    out.append(mentions_mod.Mention(h["file"], first + i, mentions_mod.LINE_SUFFIX.sub("", m.group(2).strip()), kind))
    return sorted(set(out), key=lambda m: (m.doc, m.line, m.text))


# A keyword that introduces a definition: the name is the next word, past Kotlin's generic
# parameters (`fun <T> f`) and an extension's receiver (`fun Map<K, V>.g`, `fun String?.h`).
_DEFINER = re.compile(r"\b(?:(?:def|class|func|fun|function|interface|type|enum|struct|protocol|object|typealias"
                      r"|module|actor)\s+)+(?:self\.)?(?:\([^)]*\)\s*)?(?:<[^>]*>\s*)?(?:[A-Za-z_]\w*(?:<[^>]*>)?\??\.)*([A-Za-z_]\w*)")
# A modifier word, when another word follows it: `static get foo()`, never `get(key)`.
_MODIFIER = re.compile(r"(?:async|static|get|set|public|private|protected|readonly|override|abstract|export"
                       r"|default|declare|const|let|var)\s+(?=[A-Za-z_*#])")
# A kind whose signature can run over several lines; any other counts by its first line.
_CALLABLE = re.compile(r"function|method|variable_declarator")
# The line ending a signature: a Python header's colon, or a brace or arrow opening a body.
_HEADER_END = re.compile(r"(?::|\{|=>|=)\s*(?:#.*|//.*)?$")


@dataclass(frozen=True)
class Defined:
    name: str
    path: str
    start: int      # 1-based
    signature: int  # the signature's last line
    last: int       # the node's last line: what it encloses


# Swift's initializers carry no name node, so the shared language table cannot list them;
# Gage reads them by kind, named `init`, for the parameter check.
_SWIFT_INIT = "id: swift-init\nlanguage: swift\nrule:\n  kind: init_declaration"


def definitions(files: dict[str, str]) -> tuple[list[Defined], set[str]]:
    """(every definition the table's rules find in `files`, the languages ast-grep refused)."""
    if not files or not available():
        return [], set()
    langs = {lang for p in files if (lang := language_of(p))}
    rules = {lang: table.definition_rules(lang) for lang in langs}
    # A user's row names its definitions from the tree, since _DEFINER knows only the
    # built-in languages' keywords; the built-in rows keep the keyword reading.
    for lang in langs & table.USER:
        if table.ROWS[lang]["definition"]:
            rules[lang] += "\n---\n" + table.defined_name_rules(lang)
    if "swift" in rules:
        rules["swift"] += "\n---\n" + _SWIFT_INIT
    hits, refused = _scan_all(rules, files)
    names = [h for h in hits if h["ruleId"].startswith("name-")]
    hits = [h for h in hits if not h["ruleId"].startswith("name-")]
    out = []
    for h in hits:
        lang = language_of(h["file"])
        if not lang:
            continue
        if h["ruleId"] == "swift-init":
            start = h["range"]["start"]["line"] + 1
            out.append(Defined("init", h["file"], start, start + _signature_lines(h["text"], "function") - 1,
                               h["range"]["end"]["line"] + 1))
            continue
        entry = table.ROWS[lang]["definition"][int(h["ruleId"].rsplit("-", 1)[1])]
        if lang in table.USER:
            name = _enclosed_name(h, names)
        else:
            header = re.sub(r"@\w+(?:\([^)]*\))?\s*", "", h["text"]).split("\n", 1)[0]  # decorators, attributes
            name = _defined_name(header)
        if name:
            start = h["range"]["start"]["line"] + 1
            out.append(Defined(name, h["file"], start, start + _signature_lines(h["text"], entry["kind"]) - 1,
                               h["range"]["end"]["line"] + 1))
    return out, refused


def _enclosed_name(defn: dict[str, Any], names: list[dict[str, Any]]) -> str | None:
    """The text of the first `name-<n>` hit inside the `def-<n>` hit `defn`, in its file."""
    n = defn["ruleId"].rsplit("-", 1)[1]
    lo, hi = defn["range"]["byteOffset"]["start"], defn["range"]["byteOffset"]["end"]
    inside = [h for h in names if h["file"] == defn["file"] and h["ruleId"] == f"name-{n}"
              and lo <= h["range"]["byteOffset"]["start"] < hi]
    first: str | None = min(inside, key=lambda h: h["range"]["byteOffset"]["start"])["text"] if inside else None
    return first


def _defined_name(header: str) -> str | None:
    """The name a definition's first line defines: the word after a defining keyword
    (`def get(`, `func (r T) Get(`, `def self.make`), else the first word that is not a
    modifier (`static get size()`, `foo = () =>`, Go's `Foo struct`)."""
    if m := _DEFINER.search(header):
        return m.group(1)
    rest = _MODIFIER.sub("", header.lstrip(), count=8) if _MODIFIER.match(header.lstrip()) else header.lstrip()
    m2 = re.match(r"[*#]?([A-Za-z_]\w*)", rest)
    return m2.group(1) if m2 else None


def _signature_lines(text: str, kind: str) -> int:
    """How many lines a definition's signature takes: up to the line opening its body."""
    if not _CALLABLE.search(kind):
        return 1
    lines = text.split("\n")
    return next((i + 1 for i, line in enumerate(lines[:40]) if _HEADER_END.search(line)), 1)
