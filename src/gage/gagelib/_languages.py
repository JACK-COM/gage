# GENERATED from panoply-lib/languages.py (a035e66) by sync.sh: edit the source and rerun sync.sh, never this copy.
"""languages: where each language ast-grep parses keeps its names, definitions and comments.

One row per ast-grep language:

- `ext`: the file extensions that select it.
- `name`: the node kinds holding a name, by role: `value` for a variable, function or
  member name, `type` for a type name. A caller builds one rule per kind (`kind` plus a
  `regex` on the spelling), because a kind-free rule is refused and a bare-name pattern
  parses as an expression identifier, which never matches a Swift type.
- `definition`: the nodes that define a name, each `{"kind": K, "name": N}` where N finds
  the defined name among the node's direct children (`{"field": "name"}`, or a child kind
  where the grammar gives no field), with an optional `where` rule the node must also meet.
- `comment`: rules matching a comment, a docstring included: a doc a code file carries.

A kind a parser upgrade renames makes ast-grep refuse the rule. A caller reports that
language as stale and reads it by text, so an upgrade announces itself rather than
undercounting.

LANGUAGES stays a plain literal (no names, calls or comprehensions), because a reader that
must never run this file, such as an editor hook, loads it as data with `ast.literal_eval`. Every
kind under `name` is searched as a name, so a new role takes its own key beside it.

`python3 languages.py` checks every row against the installed ast-grep: the table must read
as a literal; every kind and rule must be accepted and match at least once in the row's
sample; the name rules must find exactly the whole-word occurrences of `Foo` and `bar` there,
so a sample's comments never use those words; and a bogus kind must be refused, which proves
the refusal check can still see a refusal. `python3 languages.py --probe` lists the candidate
name kinds that match each sample, for re-deriving a row after an ast-grep upgrade. Both need
ast-grep on PATH and fail without it, because a check that cannot run is not a pass.
"""
import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

LANGUAGES = {
    "swift": {
        "ext": ["swift"],
        "name": {"value": ["simple_identifier"], "type": ["type_identifier"]},
        "definition": [{"kind": "function_declaration", "name": {"field": "name"}},
                       {"kind": "class_declaration", "name": {"field": "name"}},
                       {"kind": "protocol_declaration", "name": {"field": "name"}}],
        "comment": [{"kind": "comment"}, {"kind": "multiline_comment"}],
    },
    "kotlin": {
        "ext": ["kt", "kts"],
        "name": {"value": ["simple_identifier"], "type": ["type_identifier"]},
        "definition": [{"kind": "function_declaration", "name": {"kind": "simple_identifier"}},
                       {"kind": "class_declaration", "name": {"kind": "type_identifier"}},
                       {"kind": "object_declaration", "name": {"kind": "type_identifier"}},
                       {"kind": "type_alias", "name": {"kind": "type_identifier"}}],
        "comment": [{"kind": "line_comment"}, {"kind": "multiline_comment"}],
    },
    "python": {
        "ext": ["py", "pyi"],
        "name": {"value": ["identifier"], "type": []},
        "definition": [{"kind": "function_definition", "name": {"field": "name"}},
                       {"kind": "class_definition", "name": {"field": "name"}}],
        "comment": [{"kind": "comment"},
                    {"kind": "string", "inside": {"kind": "expression_statement",
                                                  "not": {"follows": {"not": {"kind": "comment"}, "stopBy": "end"}},
                                                  "inside": {"any": [{"kind": "block"}, {"kind": "module"}]}}}],
    },
    "typescript": {
        "ext": ["ts", "mts", "cts"],
        "name": {"value": ["identifier", "property_identifier", "shorthand_property_identifier",
                           "shorthand_property_identifier_pattern"],
                 "type": ["type_identifier"]},
        "definition": [{"kind": "function_declaration", "name": {"field": "name"}},
                       {"kind": "class_declaration", "name": {"field": "name"}},
                       {"kind": "method_definition", "name": {"field": "name"}},
                       {"kind": "interface_declaration", "name": {"field": "name"}},
                       {"kind": "type_alias_declaration", "name": {"field": "name"}},
                       {"kind": "enum_declaration", "name": {"field": "name"}},
                       {"kind": "variable_declarator", "name": {"field": "name"},
                        "where": {"has": {"field": "value", "any": [{"kind": "arrow_function"},
                                                                    {"kind": "function_expression"}]}}}],
        "comment": [{"kind": "comment"}],
    },
    "tsx": {
        "ext": ["tsx"],
        "name": {"value": ["identifier", "property_identifier", "shorthand_property_identifier",
                           "shorthand_property_identifier_pattern"],
                 "type": ["type_identifier"]},
        "definition": [{"kind": "function_declaration", "name": {"field": "name"}},
                       {"kind": "class_declaration", "name": {"field": "name"}},
                       {"kind": "method_definition", "name": {"field": "name"}},
                       {"kind": "interface_declaration", "name": {"field": "name"}},
                       {"kind": "type_alias_declaration", "name": {"field": "name"}},
                       {"kind": "enum_declaration", "name": {"field": "name"}},
                       {"kind": "variable_declarator", "name": {"field": "name"},
                        "where": {"has": {"field": "value", "any": [{"kind": "arrow_function"},
                                                                    {"kind": "function_expression"}]}}}],
        "comment": [{"kind": "comment"}],
    },
    "javascript": {
        "ext": ["js", "jsx", "mjs", "cjs"],
        "name": {"value": ["identifier", "property_identifier", "shorthand_property_identifier",
                           "shorthand_property_identifier_pattern"],
                 "type": []},
        "definition": [{"kind": "function_declaration", "name": {"field": "name"}},
                       {"kind": "class_declaration", "name": {"field": "name"}},
                       {"kind": "method_definition", "name": {"field": "name"}},
                       {"kind": "variable_declarator", "name": {"field": "name"},
                        "where": {"has": {"field": "value", "any": [{"kind": "arrow_function"},
                                                                    {"kind": "function_expression"}]}}}],
        "comment": [{"kind": "comment"}],
    },
    "go": {
        "ext": ["go"],
        "name": {"value": ["identifier", "field_identifier"], "type": ["type_identifier"]},
        "definition": [{"kind": "function_declaration", "name": {"field": "name"}},
                       {"kind": "method_declaration", "name": {"field": "name"}},
                       {"kind": "type_spec", "name": {"field": "name"}}],
        "comment": [{"kind": "comment"}],
    },
    "ruby": {
        "ext": ["rb"],
        "name": {"value": ["identifier"], "type": ["constant"]},
        "definition": [{"kind": "method", "name": {"field": "name"}},
                       {"kind": "singleton_method", "name": {"field": "name"}},
                       {"kind": "class", "name": {"field": "name"}},
                       {"kind": "module", "name": {"field": "name"}}],
        "comment": [{"kind": "comment"}],
    },
}

# File extension (no dot) to ast-grep language, derived from the rows.
BY_EXT = {e: lang for lang, row in LANGUAGES.items() for e in row["ext"]}

_TS = ("// a line comment\n/* a block comment */\n/** a doc comment */\n"
       "interface Foo { bar: number }\nconst x = { bar: 1 }; let bar = 2;\n"
       "function baz(a: Foo) { const { bar } = a; return { bar, y: a.bar } }\n"
       "class C { m() {} }\ntype T = 1\nenum E { A }\nconst q = () => 1\n")
# One sample per row, each naming `Foo` and `bar` in every position the row's name kinds cover,
# and holding every definition and comment the row's rules find; its comments never say Foo or bar,
# and each says `comment` or `docstring` exactly once, so the comment rules' hits can be counted.
SAMPLES = {
    "swift": ("// a line comment\n/* a block comment */\nprotocol P {}\n"
              "enum Foo { case bar }\nlet x: Foo = Foo.bar\nfunc baz(_ a: Foo) { print(a.bar) }\n"),
    "kotlin": ("// a line comment\n/* a block comment */\nobject O\ntypealias T = Int\n"
               "class Foo { val bar = 1 }\nfun baz(a: Foo): Int = a.bar\n"),
    "python": ('# a leading comment\n"""A module docstring."""\n# a line comment\nclass Foo:\n    """A class docstring."""\n'
               "    bar = 1\ndef baz(a: Foo) -> int:\n    return a.bar\n"),
    "typescript": _TS,
    "tsx": _TS,
    "javascript": ("// a line comment\n/* a block comment */\nclass Foo { bar() {} }\nconst x = { bar: 1 };\n"
                   "function baz(a) { const { bar } = a; return { bar, y: a.bar } }\nconst q = () => 1\n"),
    "go": ("package m\n\n// a line comment\n/* a block comment */\ntype Foo struct{ bar int }\n"
           "func (f Foo) Get() int { return f.bar }\nfunc baz(a Foo) int { bar := a.bar; return bar }\n"),
    "ruby": ("# a line comment\nclass Foo\n  def bar; end\n  def self.make; end\nend\nmodule M; end\n"
             "def baz(a)\n  a.bar\nend\nFoo.make\n"),
}
NAMES = ("Foo", "bar")

# Kinds tried by --probe: every identifier kind the tree-sitter grammars above are known to use.
CANDIDATES = ("identifier", "simple_identifier", "type_identifier", "property_identifier",
              "shorthand_property_identifier", "shorthand_property_identifier_pattern",
              "field_identifier", "private_property_identifier", "constant", "package_identifier")


def language_of(path):
    """The ast-grep language for a file path, or None for a language the table lacks."""
    return BY_EXT.get(path.rsplit(".", 1)[-1].lower()) if "." in path.rsplit("/", 1)[-1] else None


def _spelling(spelling):
    if not re.fullmatch(r"\w+", spelling):
        raise ValueError(f"not an identifier: {spelling!r}")
    return spelling


def _doc(rule_id, lang, rule):
    """One inline rule; JSON is YAML's flow style, so the rule needs no YAML writer."""
    return f"id: {rule_id}\nlanguage: {lang}\nrule: {json.dumps(rule)}"


def name_rules(lang, spelling):
    """The inline-rules document finding `spelling` as a name in `lang`, one rule per kind,
    each id `<role>-<kind>`. A caller tells a type use by the `type-` prefix."""
    s = _spelling(spelling)
    return "\n---\n".join(_doc(f"{role}-{k}", lang, {"kind": k, "regex": f"^{s}$"})
                          for role, kinds in LANGUAGES[lang]["name"].items() for k in kinds)


def _definition(entry, regex):
    parts = [{"kind": entry["kind"]}, {"has": {**entry["name"], "regex": regex}}]
    return {"all": parts + ([entry["where"]] if "where" in entry else [])}


def definition_rules(lang, spelling=None):
    """The inline-rules document finding the definitions of `spelling` in `lang`, or of any
    name when it is None, each id `def-<n>` after the row's nth definition entry."""
    regex = f"^{_spelling(spelling)}$" if spelling is not None else r"^\w+$"
    return "\n---\n".join(_doc(f"def-{i}", lang, _definition(e, regex))
                          for i, e in enumerate(LANGUAGES[lang]["definition"]))


def comment_rules(lang):
    """The inline-rules document finding every comment and docstring in `lang`, each id
    `comment-<n>` after the row's nth comment rule."""
    return "\n---\n".join(_doc(f"comment-{i}", lang, r) for i, r in enumerate(LANGUAGES[lang]["comment"]))


def scan(rules, paths, cwd=None, timeout=60):
    """(hits, refused) for one ast-grep scan of `paths` with an inline-rules document. A hit
    is ast-grep's JSON match: `ruleId`, `file`, `text` and `range` (0-based `start` and `end`
    lines and columns, and `byteOffset`)."""
    r = subprocess.run(["ast-grep", "scan", "--inline-rules", rules, "--json=stream", *map(str, paths)],
                       cwd=cwd, capture_output=True, text=True, timeout=timeout)
    refused = "Cannot parse rule" in r.stderr or r.returncode not in (0, 1)
    # newlines only: a comment's text may hold a form feed or U+2028, which JSON leaves raw
    # and `str.splitlines` would split a match's line at
    return [json.loads(line) for line in r.stdout.split("\n") if line.strip()], refused


def _sample(tmp, lang, ext=None):
    path = Path(tmp) / f"sample.{ext or LANGUAGES[lang]['ext'][0]}"
    path.write_text(SAMPLES[lang])
    return path


def _check_row(lang, path):
    """The failures for one row against its sample."""
    bad = []
    matched = set()
    for n in NAMES:
        want = len(re.findall(rf"\b{n}\b", SAMPLES[lang]))
        hits, refused = scan(name_rules(lang, n), [path])
        if refused:
            return [f"{lang}: ast-grep refused a name rule; re-derive the row with --probe"]
        matched |= {h["ruleId"] for h in hits}
        if len(hits) != want:
            bad.append(f"{lang}: {len(hits)} name nodes spelled {n}, grep -w finds {want}")
    ids = {f"{role}-{k}" for role, kinds in LANGUAGES[lang]["name"].items() for k in kinds}
    bad += [f"{lang}: {d} matches nothing in the sample; extend the sample or drop the kind"
            for d in sorted(ids - matched)]
    for role, rules, count in (("definition", definition_rules(lang), len(LANGUAGES[lang]["definition"])),
                               ("comment", comment_rules(lang), len(LANGUAGES[lang]["comment"]))):
        hits, refused = scan(rules, [path])
        if refused:
            bad.append(f"{lang}: ast-grep refused a {role} rule")
            continue
        found = {h["ruleId"] for h in hits}
        prefix = "def" if role == "definition" else "comment"
        bad += [f"{lang}: {role} rule {i} ({LANGUAGES[lang][role][i].get('kind')}) matches nothing in the sample"
                for i in range(count) if f"{prefix}-{i}" not in found]
        if role == "comment" and any(re.search(r"\b(?:Foo|bar)\b", h["text"]) for h in hits):
            bad.append(f"{lang}: a sample comment says Foo or bar, which skews the name counts")
        if role == "comment":
            want = len(re.findall(r"\b(?:comment|docstring)\b", SAMPLES[lang]))
            if len(hits) != want:
                bad.append(f"{lang}: comment rules find {len(hits)} comments, the sample holds {want}")
    foo, refused = scan(definition_rules(lang, "Foo"), [path])
    if not refused and not foo:
        bad.append(f"{lang}: no definition of Foo found in the sample")
    return bad


def _selftest():
    bad = []
    src = Path(__file__).read_text()
    literal = [n.value for n in ast.parse(src).body if isinstance(n, ast.Assign)
               and any(getattr(t, "id", None) == "LANGUAGES" for t in n.targets)]
    try:
        if ast.literal_eval(literal[0]) != LANGUAGES:
            bad.append("LANGUAGES read as a literal differs from LANGUAGES run as code")
    except (IndexError, ValueError):
        bad.append("LANGUAGES is not a plain literal, so a reader cannot load it as data")
    for build in (lambda: name_rules("python", "a.b"), lambda: definition_rules("python", "a.b")):
        try:
            build()
            bad.append("a rule builder accepted a spelling that is not an identifier")
        except ValueError:
            pass
    if language_of("src/app.tsx") != "tsx" or language_of("Makefile") is not None or language_of("a.md") is not None:
        bad.append("language_of maps a path to the wrong language")
    if len(BY_EXT) != sum(len(row["ext"]) for row in LANGUAGES.values()):
        bad.append("an extension is listed under two languages, so BY_EXT keeps only the last")
    if set(SAMPLES) != set(LANGUAGES):
        bad.append(f"rows without a sample, or samples without a row: {sorted(set(SAMPLES) ^ set(LANGUAGES))}")
    with tempfile.TemporaryDirectory() as tmp:
        odd = Path(tmp) / "odd.py"
        odd.write_text("# a\u2028b\x0cc\nx = 1\n")
        try:
            if len(scan(comment_rules("python"), [odd])[0]) != 1:
                bad.append("scan miscounts a comment holding a line separator")
        except ValueError:
            bad.append("scan splits ast-grep's JSON at a line separator inside a comment")
        for lang in LANGUAGES:
            if lang in SAMPLES:
                bad += _check_row(lang, _sample(tmp, lang))
                # ast-grep picks the parser by extension, so every extension must reach this one.
                for ext in LANGUAGES[lang]["ext"][1:]:
                    hits, refused = scan(name_rules(lang, "Foo"), [_sample(tmp, lang, ext)])
                    if refused:
                        bad.append(f"{lang}: ast-grep refused a name rule on .{ext}")
                    elif not hits:
                        bad.append(f"{lang}: ast-grep does not parse .{ext} as {lang}; drop the extension")
        _, refused = scan('id: t\nlanguage: python\nrule: { kind: no_such_kind, regex: "^Foo$" }',
                          [_sample(tmp, "python")])
        if not refused:
            bad.append("a bogus kind was not reported as refused, so a renamed kind would pass unseen")
    for b in bad:
        print(b)
    print("languages: ok" if not bad else f"languages: {len(bad)} failing")
    return 1 if bad else 0


def _probe():
    with tempfile.TemporaryDirectory() as tmp:
        for lang in LANGUAGES:
            path = _sample(tmp, lang)
            matched, found = [], {n: 0 for n in NAMES}
            for k in CANDIDATES:
                for n in NAMES:
                    hits, refused = scan(f'id: t\nlanguage: {lang}\nrule: {{ kind: {k}, regex: "^{n}$" }}', [path])
                    if refused:
                        break
                    found[n] += len(hits)
                    if hits and k not in matched:
                        matched.append(k)
            want = {n: len(re.findall(rf"\b{n}\b", SAMPLES[lang])) for n in NAMES}
            print(f"{lang:10} kinds with hits: {matched}  found {found} of grep -w {want}")
    return 0


if __name__ == "__main__":
    if not shutil.which("ast-grep"):
        print("languages: ast-grep is not on PATH, so nothing was checked")
        sys.exit(2)
    sys.exit(_probe() if sys.argv[1:] == ["--probe"] else _selftest())
