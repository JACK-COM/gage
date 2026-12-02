"""Which suffixes a Sphinx project reads as reStructuredText, from its conf.py. Pure: text
in, rules out.

conf.py is arbitrary code (it imports the project, its extensions, Django), so it is
parsed, never run: only a literal `source_suffix` and later literal subscript assignments
are read. A computed one falls back to Sphinx's default, `.rst`, and says so."""
from __future__ import annotations

import ast
import posixpath
from dataclasses import dataclass, field

# Top-level names only a Sphinx configuration assigns; a settings module named conf.py
# assigns none of them.
SPHINX_NAMES = frozenset(["source_suffix", "extensions", "html_theme", "master_doc", "root_doc"])
RST_PARSERS = frozenset(["restructuredtext", "rst"])


@dataclass
class Rules:
    """Per Sphinx directory (`docs`, or "" for the root): the extra suffixes read as
    reStructuredText beneath it, the suffixes another parser reads (named, never read),
    and notes for a person ("docs/conf.py: source_suffix is computed")."""
    rst: dict[str, tuple[str, ...]] = field(default_factory=dict)
    other: dict[str, tuple[str, ...]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    confs: list[str] = field(default_factory=list)  # the conf.py files that are Sphinx's
    excludes: dict[str, tuple[str, ...]] = field(default_factory=dict)  # per directory: `exclude_patterns`


def configs(tracked: list[str]) -> list[str]:
    """Candidate conf.py files, deepest last, so a nearer one overrides a farther one."""
    return sorted((t for t in tracked if posixpath.basename(t) == "conf.py"), key=lambda t: t.count("/"))


def _literal(node: ast.expr) -> object:
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        return _COMPUTED


_COMPUTED = object()


def suffixes(text: str) -> tuple[dict[str, str] | None, bool]:
    """(suffix -> parser, is Sphinx) from a conf.py's source. The map is None when
    `source_suffix` is computed; absent, it is Sphinx's default, `.rst`."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None, False
    assigned: set[str] = set()
    found: dict[str, str] | None = {".rst": "restructuredtext"}
    for node in tree.body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = node.value
        for t in targets:
            if isinstance(t, ast.Name):
                assigned.add(t.id)
                if t.id == "source_suffix" and value is not None:
                    found = _as_map(_literal(value))
            elif (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == "source_suffix"
                  and found is not None and value is not None):
                key, parser = _literal(t.slice), _literal(value)
                if isinstance(key, str) and isinstance(parser, str):
                    found[key] = parser
                else:
                    found = None
    if _changed_elsewhere(tree):
        found = None
    return found, bool(assigned & SPHINX_NAMES)


def _is_suffix(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id == "source_suffix"


def _changed_elsewhere(tree: ast.Module) -> bool:
    """Whether `source_suffix` changes anywhere the top-level literal reading cannot follow:
    `+=`, a method call (`.update`, `.append`), or an assignment inside `if` or `try`."""
    top = {id(n) for n in tree.body}
    for node in ast.walk(tree):
        if isinstance(node, ast.AugAssign) and _is_suffix(node.target):
            return True
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _is_suffix(node.func.value):
            return True
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and id(node) not in top:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(_is_suffix(t) or (isinstance(t, ast.Subscript) and _is_suffix(t.value)) for t in targets):
                return True
    return False


def excludes(text: str) -> tuple[str, ...]:
    """A literal top-level `exclude_patterns`, the globs Sphinx never reads as sources."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return ()
    found: tuple[str, ...] = ()
    for node in tree.body:
        if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "exclude_patterns" for t in node.targets)):
            value = _literal(node.value)
            found = tuple(value) if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value) else ()
    return found


def _as_map(value: object) -> dict[str, str] | None:
    if isinstance(value, str):
        return {value: "restructuredtext"}
    if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        return {v: "markdown" if v == ".md" else "restructuredtext" for v in value}
    if isinstance(value, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        return dict(value)
    return None


def rules(texts: dict[str, str], read_suffixes: tuple[str, ...]) -> Rules:
    """The rules from each Sphinx conf.py in `texts` (path -> source). Suffixes Gage already
    reads (`read_suffixes`) add nothing."""
    out = Rules()
    for path in sorted(texts, key=lambda t: t.count("/")):
        found, is_sphinx = suffixes(texts[path])
        if not is_sphinx:
            continue
        out.confs.append(path)
        where = posixpath.dirname(path)
        out.excludes[where] = excludes(texts[path])
        # Every Sphinx directory gets an entry, an empty one included, so a nearer conf.py
        # that reads only `.rst` overrides a farther one that reads `.txt`.
        out.rst[where] = ()
        out.other[where] = ()
        if found is None:
            out.notes.append(f"{path}: source_suffix is computed, so only .rst is read under {where or 'the root'}")
            continue
        rst = tuple(s.lower() for s, p in found.items() if p.lower() in RST_PARSERS and s.lower() not in read_suffixes)
        other = tuple(s.lower() for s, p in found.items()
                      if p.lower() not in RST_PARSERS and p.lower() != "markdown" and s.lower() not in read_suffixes)
        out.rst[where] = rst
        out.other[where] = other
    return out
