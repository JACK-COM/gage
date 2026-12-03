"""Plain data shared across modules, with no behaviour and no imports from the rest of
Gage, so the pure modules never pull in the git adapter."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Change:
    """The commit that removed a name, or deleted or renamed a path."""
    sha: str
    date: str
    renamed_to: str | None = None
    # The repository holding `sha` when it is not the audited one: a nested repository's
    # directory under the root (`api`, `ws/api`), or an --against repository's absolute path.
    repo: str | None = None
    # The same commit added the name in a vendored or generated file: it moved into bundled
    # third-party code, and a later change there, never the repository's own, dropped it.
    vendored: bool = False


@dataclass(frozen=True)
class Facts:
    """What the repository says about a set of mentions; everything `resolve` needs."""
    tracked: list[str]
    present: set[str]                      # name segments the code has as whole words
    in_code: set[str]                      # path mentions the code names as text
    removed: dict[str, Change]             # absent segments, with the commit that removed them
    path_history: list[tuple[str, Change]] = field(default_factory=list)
    built: set[str] = field(default_factory=set)             # absent names a template in the code can produce
    packages: set[str] = field(default_factory=set)          # the repository's own top-level package names
    ignored: set[str] = field(default_factory=set)           # dead path mentions .gitignore excludes
    foreign: set[str] = field(default_factory=set)           # dotted names whose drift is a namesake's
    commented: set[str] = field(default_factory=set)         # names the code holds only in comments, never removed from code
