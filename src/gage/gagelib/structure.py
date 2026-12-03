"""Code structure through ast-grep, read with the Panoply language table (`_languages`, a
panoply-lib copy): which names the code holds only inside comments and docstrings, where
those comments are, and where a name is defined.

Optional by design. Without ast-grep, or for a language the table lacks or a rule ast-grep
refuses, every answer is "nothing known" and Gage reads by text as before; `available`
says which. ast-grep reads files, so text at a revision is written to a scratch directory
first, at its tracked path."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable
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
                    got, no = table.scan(rules_for[lang], paths[i:i + FILES_PER_SCAN], cwd=tmp, timeout=SCAN_SECONDS)
                except (OSError, subprocess.TimeoutExpired):
                    got, no = [], True  # ast-grep gone or stuck: nothing known, read by text
                if no:
                    refused.add(lang)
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
    not known to have been code."""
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
        hits, _ = _scan_all({lang: table.name_rules(lang, w) for lang in langs}, {f: files[f] for f in fs if f in files})
        if hits:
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
    """The files of the repository's own code at `rev` the language table reads: no docs, no
    files .gitattributes marks vendored or generated (read from the work tree, as git does)."""
    raw = repo._git(root, "ls-files", "-z", *repo._pathspec(scope.NOT_CODE_GLOBS, own=True))
    own = [p for p in raw.decode("utf-8", "replace").split("\0") if p and language_of(p)]
    return own if rev is repo.WORKTREE else sorted(set(own) & set(repo.tracked(root, rev)))


def comment_mentions(root: Path, paths: list[str], rev: str | None = repo.WORKTREE) -> list[mentions_mod.Mention]:
    """Backticked names and paths in the comments and docstrings of `paths` at `rev`, each a
    mention whose doc is the code file: a comment is a doc the code carries."""
    return mentions_in(texts(root, paths, rev)) if paths and available() else []


def mentions_in(files: dict[str, str]) -> list[mentions_mod.Mention]:
    """`comment_mentions` over texts already read (path to text). Doctest lines are examples
    and are skipped."""
    if not files or not available():
        return []
    hits, _ = _scan_all({lang: table.comment_rules(lang) for lang in {language_of(p) for p in files} if lang}, files)
    out: list[mentions_mod.Mention] = []
    for h in hits:
        first = h["range"]["start"]["line"] + 1
        for i, line in enumerate(h["text"].splitlines()):
            if _EXAMPLE.match(line):
                continue
            for m in mentions_mod.SPAN.finditer(line):
                kind = mentions_mod.classify(m.group(2))
                if kind:
                    out.append(mentions_mod.Mention(h["file"], first + i, mentions_mod.LINE_SUFFIX.sub("", m.group(2).strip()), kind))
    return sorted(set(out), key=lambda m: (m.doc, m.line, m.text))
