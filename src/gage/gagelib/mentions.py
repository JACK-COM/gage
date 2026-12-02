"""What a document says about the code: the code names and file paths it mentions, with
where it mentions them. Pure: text in, mentions out.

Only code-shaped text is judged. A plain lowercase word in backticks (`true`, `main`) or a
bare capital word (`HOME`) could be a value, a command or an environment variable, so it
is never reported dead; precision on the first run is what makes a team keep the tool.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Extensions that make a span a file path rather than a dotted name (`os.path` is a name,
# `config.yml` a path). A closed list on purpose: an open `\.\w+$` reads `os.path` as a file.
FILE_EXTS = frozenset("""
py pyi js mjs cjs jsx ts tsx vue rb rake go java kt kts swift c h cc cpp hpp rs php cs
css scss sass less html htm md mdx markdown rst txt json yml yaml toml ini cfg conf env
sh bash zsh fish sql xml lock gradle plist csv tsv svg png jpg jpeg gif webp ico erb haml
""".split())
BARE_FILES = frozenset("Makefile Dockerfile Gemfile Rakefile Procfile Brewfile Vagrantfile".split())

IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
NAME = re.compile(rf"^{IDENT}(?:(?:\.|::|#){IDENT})*(?:\(\))?$")
SEGMENT_SPLIT = re.compile(r"\.|::|#")
SPAN = re.compile(r"(`+)(.+?)\1")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
# Prose tokens worth judging under --noisy: dotted, snake_case or camelCase only.
NOISY = re.compile(rf"(?<![\w`/.-])({IDENT}(?:(?:\.|::){IDENT})+|[a-z0-9]+_[a-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*)(?:\(\))?(?![\w`/-])")


@dataclass(frozen=True)
class Mention:
    doc: str          # repository-relative path of the document
    line: int         # 1-based
    text: str         # the span as written, without backticks
    kind: str         # "name" or "path"
    noisy: bool = False

    @property
    def segments(self) -> tuple[str, ...]:
        """A name's parts (`RetryPolicy.max_retries` has two); a path has none."""
        if self.kind != "name":
            return ()
        return tuple(SEGMENT_SPLIT.split(self.text.removesuffix("()")))


def code_shaped(name: str) -> bool:
    """A name worth judging: qualified, snake_case, camelCase, PascalCase, or a call."""
    core = name.removesuffix("()")
    if name.endswith("()") or SEGMENT_SPLIT.search(core):
        return True
    if core.replace("_", "").isupper():
        return False  # an environment variable as often as a constant; never judged alone
    return "_" in core.strip("_") or any(c.isupper() for c in core)


def classify(span: str) -> str | None:
    """"path", "name" or None for a span that is neither (a command, a value, a URL)."""
    s = span.strip()
    if not s or any(c in s for c in " \t*?[]{}<>$=~\"'") or "://" in s or s.startswith(("-", "/")):
        return None
    tail = s.rstrip("/").rsplit("/", 1)[-1]
    ext = tail.rsplit(".", 1)[-1].lower() if "." in tail else ""
    if "/" in s or ext in FILE_EXTS or tail in BARE_FILES:
        return "path" if s.strip("./") else None
    if NAME.match(s) and code_shaped(s):
        return "name"
    return None


def extract(doc: str, text: str, noisy: bool = False) -> list[Mention]:
    """Mentions in a markdown document, skipping fenced code blocks: a fence holds
    examples, and an example may name a thing that only exists in the example."""
    out: list[Mention] = []
    fence: str | None = None
    for n, line in enumerate(text.splitlines(), 1):
        m = FENCE.match(line)
        if m:
            marker = m.group(1)
            if fence is None:
                fence = marker[0] * 3
            elif marker.startswith(fence):
                fence = None
            continue
        if fence:
            continue
        for span in SPAN.finditer(line):
            kind = classify(span.group(2))
            if kind:
                out.append(Mention(doc, n, span.group(2).strip(), kind))
        if noisy:
            prose = SPAN.sub(" ", re.sub(r"\]\([^)]*\)|https?://\S+", " ", line))
            for tok in NOISY.finditer(prose):
                out.append(Mention(doc, n, tok.group(0), "name", noisy=True))
    return out
