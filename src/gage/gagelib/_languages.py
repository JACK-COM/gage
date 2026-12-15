# GENERATED from panoply-lib/languages.py (839a8c9) by sync.sh: edit the source and rerun sync.sh, never this copy.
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

A user adds a language, or replaces a row, in the top-level `languages` section of the
Panoply settings, in the same shape plus an optional `sample`; every piece that takes this
file reads those rows, laid over LANGUAGES at import into ROWS and BY_EXT, and FINDINGS
names each row left out and each extension a user row took. LANGUAGES stays the built-in
table. `check_row` tests a row with or without a sample; `probe` lists the candidate kinds
a sample file holds.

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
        # a function's return type also carries the grammar's `name` field, so the kind names it
        "definition": [{"kind": "function_declaration", "name": {"kind": "simple_identifier"}},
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

try:                    # a panoply-lib copy, imported as a package member, flat, or from panoply-lib itself
    from . import _settings as _settings
    from . import _manifest_schema as _schema
except ImportError:
    try:
        import _settings
        import _manifest_schema as _schema
    except ImportError:
        try:
            import settings as _settings
            import manifest_schema as _schema
        except ImportError:     # no settings beside this copy: the built-in table only
            _settings = _schema = None

_LANG = re.compile(r"[a-z][a-z0-9_-]*")
_WORD = re.compile(r"\w+")


def user_rows(data=None):
    """(rows, findings): the valid rows of the top-level `languages` section of the Panoply
    settings, each completed with empty `definition`, `comment` and `name.type` lists. A row
    with a problem is left out and named in a finding, so one bad row costs only itself."""
    if _settings is None:
        return {}, []
    if data is None:
        data, found = _settings.load(check=False)
        if _settings.unreadable(found):
            return {}, [f"{found[0]}, so no language you added is read"]
    rows, findings = {}, [f"{p}.languages: languages are read only at the top level of the settings; ignored"
                          for p in _settings.PIECES if isinstance(data.get(p), dict) and "languages" in data[p]]
    section = data.get("languages")
    if section is None:
        return {}, findings
    if not isinstance(section, dict):
        return {}, findings + [f"languages: expected an object, got {type(section).__name__}"]
    for lang, row in section.items():
        bad = _schema.check_value(row, _settings.LANGUAGE_ROW, f"languages.{lang}")
        if not bad:
            if not _LANG.fullmatch(lang):
                bad.append(f"languages.{lang}: not an ast-grep language name")
            kinds = [k for ks in row["name"].values() for k in ks]
            if not row["ext"] or not kinds:
                bad.append(f"languages.{lang}: needs at least one extension and one name kind")
            bad += [f"languages.{lang}: {w!r} is not a single word" for w in (*row["ext"], *kinds)
                    if not _WORD.fullmatch(w)]
            bad += [f"languages.{lang}: definition {i} needs a `kind` and a `name`"
                    for i, d in enumerate(row.get("definition", []))
                    if not isinstance(d.get("kind"), str) or not isinstance(d.get("name"), dict)]
        if bad:
            findings += [f"{b}; the row is ignored" for b in bad]
            continue
        rows[lang] = {"ext": [e.lower() for e in row["ext"]],
                      "name": {"value": row["name"].get("value", []), "type": row["name"].get("type", [])},
                      "definition": row.get("definition", []), "comment": row.get("comment", []),
                      **({"sample": row["sample"]} if row.get("sample", "").strip() else {})}
    return rows, findings


def merge(user):
    """(rows, extension map, findings): the built-in rows with `user`'s laid over them. A
    user row replaces a built-in row of its name whole, and takes any extension it lists
    from the row that had it."""
    rows = {lang: dict(row) for lang, row in LANGUAGES.items()}
    findings = []
    for lang, row in user.items():
        for other, r in rows.items():
            taken = [e for e in r["ext"] if e in row["ext"]]
            if other != lang and taken:
                rows[other] = {**r, "ext": [e for e in r["ext"] if e not in taken]}
                findings.append(f"languages.{lang}: takes .{', .'.join(taken)} from {other}")
        rows[lang] = row
    return rows, {e: lang for lang, row in rows.items() for e in row["ext"]}, findings


# The table every caller reads: the built-in rows with the user's laid over them, read once
# at import. USER names the languages whose row is the user's; FINDINGS says what was left
# out or moved, for a piece to report.
def _load():
    """The table at import, which must never raise: a settings file no check foresaw costs
    the user's rows and a finding, never the piece."""
    try:
        user, left_out = user_rows()
        rows, by_ext, moved = merge(user)
        return rows, by_ext, frozenset(user), left_out + moved
    except Exception as e:  # noqa: BLE001  import-time code degrades rather than raises
        rows, by_ext, _ = merge({})
        return rows, by_ext, frozenset(), [f"languages: could not read your rows ({type(e).__name__}: {e})"]


ROWS, BY_EXT, USER, FINDINGS = _load()

_TS = ("// a line comment\n/* a block comment */\n/** a doc comment */\n"
       "interface Foo { bar: number }\nconst x = { bar: 1 }; let bar = 2;\n"
       "function baz(a: Foo) { const { bar } = a; return { bar, y: a.bar } }\n"
       "class C { m() {} }\ntype T = 1\nenum E { A }\nconst q = () => 1\n")
# One sample per row, each naming `Foo` and `bar` in every position the row's name kinds cover,
# and holding every definition and comment the row's rules find; its comments never say Foo or bar,
# and each says `comment` or `docstring` exactly once, so the comment rules' hits can be counted.
SAMPLES = {
    "swift": ("// a line comment\n/* a block comment */\nprotocol P {}\n"
              "enum Foo { case bar }\nlet x: Foo = Foo.bar\nfunc baz(_ a: Foo) { print(a.bar) }\n"
              "func make() -> Foo { .bar }\nfunc == (a: Foo, b: Foo) -> Bool { true }\n"),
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
COMMENT_CANDIDATES = ("comment", "line_comment", "block_comment", "multiline_comment", "doc_comment")


def language_of(path):
    """The ast-grep language for a file path, or None for a language the table lacks."""
    return BY_EXT.get(path.rsplit(".", 1)[-1].lower()) if "." in path.rsplit("/", 1)[-1] else None


def _spelling(spelling):
    if not re.fullmatch(r"\w+", spelling):
        raise ValueError(f"not an identifier: {spelling!r}")
    return spelling


def _doc(rule_id, lang, rule):
    """One inline rule; JSON is YAML's flow style, so the rule needs no YAML writer, and the
    quoted language name cannot add a key or read as a YAML boolean (`yes`, `on`)."""
    if not _LANG.fullmatch(lang):
        raise ValueError(f"not an ast-grep language name: {lang!r}")
    return f"id: {rule_id}\nlanguage: {json.dumps(lang)}\nrule: {json.dumps(rule)}"


def name_rules(lang, spelling, row=None):
    """The inline-rules document finding `spelling` as a name in `lang`, one rule per kind,
    each id `<role>-<kind>`. A caller tells a type use by the `type-` prefix. `row` stands in
    for the table's row, for a row not yet in it."""
    s = _spelling(spelling)
    return "\n---\n".join(_doc(f"{role}-{k}", lang, {"kind": k, "regex": f"^{s}$"})
                          for role, kinds in (row if row is not None else ROWS[lang])["name"].items() for k in kinds)


def _definition(entry, regex):
    parts = [{"kind": entry["kind"]}, {"has": {**entry["name"], "regex": regex}}]
    return {"all": parts + ([entry["where"]] if "where" in entry else [])}


def definition_rules(lang, spelling=None, row=None):
    """The inline-rules document finding the definitions of `spelling` in `lang`, or of any
    name when it is None, each id `def-<n>` after the row's nth definition entry."""
    regex = f"^{_spelling(spelling)}$" if spelling is not None else r"^\w+$"
    return "\n---\n".join(_doc(f"def-{i}", lang, _definition(e, regex))
                          for i, e in enumerate((row if row is not None else ROWS[lang])["definition"]))


def defined_name_rules(lang, row=None):
    """The inline-rules document finding the name node each definition entry names, as a
    direct child of the defining node, each id `name-<n>` after the row's nth entry. A caller
    pairs a `name-<n>` hit with the `def-<n>` hit enclosing it, so the defined name comes from
    the tree rather than from a language's keywords."""
    row = row if row is not None else ROWS[lang]
    kinds = [{"kind": k} for ks in row["name"].values() for k in ks]
    docs = []
    for i, e in enumerate(row["definition"]):
        sel = e["name"]
        rule = ({"kind": sel["kind"], "inside": {"kind": e["kind"]}} if "kind" in sel
                else {"any": kinds, "inside": {"kind": e["kind"], **sel}})
        docs.append(_doc(f"name-{i}", lang, rule))
    return "\n---\n".join(docs)


def comment_rules(lang, row=None):
    """The inline-rules document finding every comment and docstring in `lang`, each id
    `comment-<n>` after the row's nth comment rule."""
    return "\n---\n".join(_doc(f"comment-{i}", lang, r)
                          for i, r in enumerate((row if row is not None else ROWS[lang])["comment"]))


def scan(rules, paths, cwd=None, timeout=60):
    """(hits, refused) for one ast-grep scan of `paths` with an inline-rules document. A hit
    is ast-grep's JSON match: `ruleId`, `file`, `text` and `range` (0-based `start` and `end`
    lines and columns, and `byteOffset`)."""
    r = subprocess.run(["ast-grep", "scan", "--inline-rules", rules, "--json=stream", *map(str, paths)],
                       cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    refused = "Cannot parse rule" in r.stderr or r.returncode not in (0, 1)
    # newlines only: a comment's text may hold a form feed or U+2028, which JSON leaves raw
    # and `str.splitlines` would split a match's line at
    return [json.loads(line) for line in r.stdout.split("\n") if line.strip()], refused


def _write(tmp, ext, text):
    path = Path(tmp) / f"sample.{ext}"
    path.write_text(text)
    return path


def _check_sample(lang, row, sample, path):
    """The failures for one row against a sample naming Foo and bar, written at `path`."""
    bad = []
    matched = set()
    for n in NAMES:
        want = len(re.findall(rf"\b{n}\b", sample))
        hits, refused = scan(name_rules(lang, n, row), [path])
        if refused:
            return [f"{lang}: ast-grep refused a name rule; re-derive the row with --probe"]
        matched |= {h["ruleId"] for h in hits}
        if len(hits) != want:
            bad.append(f"{lang}: {len(hits)} name nodes spelled {n}, grep -w finds {want}")
    ids = {f"{role}-{k}" for role, kinds in row["name"].items() for k in kinds}
    bad += [f"{lang}: {d} matches nothing in the sample; extend the sample or drop the kind"
            for d in sorted(ids - matched)]
    for role, rules, count in (("definition", definition_rules(lang, row=row), len(row["definition"])),
                               ("comment", comment_rules(lang, row), len(row["comment"]))):
        if not count:
            continue
        hits, refused = scan(rules, [path])
        if refused:
            bad.append(f"{lang}: ast-grep refused a {role} rule")
            continue
        found = {h["ruleId"] for h in hits}
        prefix = "def" if role == "definition" else "comment"
        bad += [f"{lang}: {role} rule {i} ({row[role][i].get('kind')}) matches nothing in the sample"
                for i in range(count) if f"{prefix}-{i}" not in found]
        if role == "comment" and any(re.search(r"\b(?:Foo|bar)\b", h["text"]) for h in hits):
            bad.append(f"{lang}: a sample comment says Foo or bar, which skews the name counts")
        if role == "comment":
            want = len(re.findall(r"\b(?:comment|docstring)\b", sample))
            if len(hits) != want:
                bad.append(f"{lang}: comment rules find {len(hits)} comments, the sample holds {want}")
    if row["definition"]:
        foo, refused = scan(definition_rules(lang, "Foo", row), [path])
        if not refused and not foo:
            bad.append(f"{lang}: no definition of Foo found in the sample")
        names, refused = scan(defined_name_rules(lang, row), [path])
        if refused:
            bad.append(f"{lang}: ast-grep refused a definition's name rule")
        elif "Foo" not in {h["text"] for h in names}:
            bad.append(f"{lang}: no definition entry's `name` finds Foo in the sample")
    return bad


def check_row(lang, row, sample=None):
    """The failures for one row; needs ast-grep on PATH. With a sample (code naming `Foo`
    and `bar`, whose comments never do and each say `comment` or `docstring` once), every
    rule must be accepted and find what the sample holds, and every extension must parse
    as `lang`. Without one, only that ast-grep knows `lang` and accepts every rule, which
    proves the kinds exist and nothing about what they find."""
    with tempfile.TemporaryDirectory() as tmp:
        if sample is None:
            path = _write(tmp, row["ext"][0], "")
            return [f"{lang}: ast-grep refused a {role} rule, or does not know {lang}"
                    for role, rules in (("name", name_rules(lang, "Foo", row)),
                                        ("definition", definition_rules(lang, row=row)),
                                        ("comment", comment_rules(lang, row)))
                    if rules and scan(rules, [path])[1]]
        bad = _check_sample(lang, row, sample, _write(tmp, row["ext"][0], sample))
        # ast-grep picks the parser by extension, so every extension must reach this one.
        for ext in row["ext"][1:]:
            hits, refused = scan(name_rules(lang, "Foo", row), [_write(tmp, ext, sample)])
            if refused:
                bad.append(f"{lang}: ast-grep refused a name rule on .{ext}")
            elif not hits:
                bad.append(f"{lang}: ast-grep does not parse .{ext} as {lang}; drop the extension")
        return bad


def probe(lang, path):
    """[(kind, hits)] for every candidate name and comment kind that matches in the file at
    `path` read as `lang`, or None when ast-grep refuses every candidate, as it does for a
    language it does not know. Raises ValueError for a name that is not a language name."""
    out, known = [], False
    for k in CANDIDATES + COMMENT_CANDIDATES:
        hits, refused = scan(_doc("t", lang, {"kind": k}), [path])
        known |= not refused
        if hits and not refused:
            out.append((k, len(hits)))
    return out if known else None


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
    builtin_rows, builtin_ext, _ = merge({})
    if builtin_ext.get("tsx") != "tsx" or "md" in builtin_ext:
        bad.append("the built-in extension map is wrong")
    if len(builtin_ext) != sum(len(row["ext"]) for row in LANGUAGES.values()):
        bad.append("an extension is listed under two languages, so BY_EXT keeps only the last")
    if set(SAMPLES) != set(LANGUAGES):
        bad.append(f"rows without a sample, or samples without a row: {sorted(set(SAMPLES) ^ set(LANGUAGES))}")
    bad += _selftest_merge()
    with tempfile.TemporaryDirectory() as tmp:
        odd = Path(tmp) / "odd.py"
        odd.write_text("# a\u2028b\x0cc\nx = 1\n")
        try:
            if len(scan(comment_rules("python", LANGUAGES["python"]), [odd])[0]) != 1:
                bad.append("scan miscounts a comment holding a line separator")
        except ValueError:
            bad.append("scan splits ast-grep's JSON at a line separator inside a comment")
        _, refused = scan('id: t\nlanguage: python\nrule: { kind: no_such_kind, regex: "^Foo$" }',
                          [_write(tmp, "py", SAMPLES["python"])])
        if not refused:
            bad.append("a bogus kind was not reported as refused, so a renamed kind would pass unseen")
        if probe("python", _write(tmp, "py", SAMPLES["python"])) is None or probe("nosuchlang", odd) is not None:
            bad.append("probe does not tell a known language from an unknown one")
    for lang in LANGUAGES:
        bad += check_row(lang, LANGUAGES[lang], SAMPLES[lang])
        with tempfile.TemporaryDirectory() as tmp:      # each sample defines Foo once and uses it elsewhere
            hits, _ = scan(definition_rules(lang, "Foo", LANGUAGES[lang]),
                           [_write(tmp, LANGUAGES[lang]["ext"][0], SAMPLES[lang])])
        if len(hits) != 1:
            bad.append(f"{lang}: {len(hits)} definitions of Foo, the sample holds 1: {[h['text'][:40] for h in hits]}")
    unchecked = {**LANGUAGES["python"], "name": {"value": ["no_such_kind"], "type": []}}
    if not check_row("python", unchecked):
        bad.append("check_row without a sample passed a kind ast-grep refuses")
    if check_row("python", LANGUAGES["python"]):
        bad.append("check_row without a sample failed a good row")
    for b in bad:
        print(b)
    print("languages: ok" if not bad else f"languages: {len(bad)} failing")
    return 1 if bad else 0


def _selftest_merge():
    """Offline: reading user rows and laying them over the built-in table."""
    bad = []
    good = {"ext": ["Zig"], "name": {"value": ["identifier"]}}
    data = {"languages": {"zig": good, "Bad Name": good, "dots": {"ext": ["a.b"], "name": {"value": ["x"]}},
                          "nameless": {"ext": ["q"]}, "nokinds": {"ext": ["q"], "name": {}},
                          "baddef": {"ext": ["q"], "name": {"value": ["x"]}, "definition": [{"kind": "k"}]}}}
    rows, found = user_rows(data)
    want = ["languages.Bad Name: not an ast-grep language name", "languages.dots: 'a.b' is not a single word",
            "languages.nameless: missing required key 'name'", "languages.nokinds: needs at least one extension",
            "languages.baddef: definition 0 needs a `kind` and a `name`"]
    if set(rows) != {"zig"} or len(found) != len(want) or not all(any(w in f for f in found) for w in want):
        bad.append(f"user_rows kept {sorted(rows)} with findings {found}")
    if user_rows({"gage": {"languages": {}}})[1] != [
            "gage.languages: languages are read only at the top level of the settings; ignored"]:
        bad.append("a piece-level languages section went unreported")
    if "sample" in user_rows({"languages": {"zig": {**good, "sample": " "}}})[0]["zig"]:
        bad.append("a blank sample was kept, so it would be checked as a sample")
    try:
        _doc("t", "python\nrule: {}", {})
        bad.append("_doc accepted a language name that adds a YAML key")
    except ValueError:
        pass
    if "zig" in rows and rows["zig"] != {"ext": ["zig"], "name": {"value": ["identifier"], "type": []}, "definition": [], "comment": []}:
        bad.append(f"user_rows did not complete a row: {rows['zig']}")
    if user_rows({}) != ({}, []) or user_rows({"languages": []})[1] == []:
        bad.append("user_rows misreads a missing or malformed section")
    star = {"ext": ["py", "star"], "name": {"value": ["identifier"], "type": []}, "definition": [], "comment": []}
    merged, ext, found = merge({"starlark": star})
    if ext.get("py") != "starlark" or "py" in merged["python"]["ext"] or len(found) != 1:
        bad.append("a user row did not take its extension from the built-in row")
    if merged["python"]["ext"] != ["pyi"] or LANGUAGES["python"]["ext"] != ["py", "pyi"]:
        bad.append("merge changed the built-in table instead of a copy")
    merged, ext, found = merge({"python": star})
    if merged["python"] is not star or found:
        bad.append("a user row did not replace the built-in row of its name")
    return bad


def _probe():
    with tempfile.TemporaryDirectory() as tmp:
        for lang in LANGUAGES:
            path = _write(tmp, LANGUAGES[lang]["ext"][0], SAMPLES[lang])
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
