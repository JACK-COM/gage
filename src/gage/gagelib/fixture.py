"""A small synthetic repository with planted drift: the positive control for `selftest`
and the tests. Its history has two commits. The first holds code the docs describe; the
second removes a name, renames a function and a file, deletes a file and a directory, and
leaves the docs behind. Every finding Gage must report is listed below, and anything else
it reports is a false positive. Nothing here is copied from a real project.

This module runs git itself, as test support, through the same scrubbed environment as
`repo`, with hooks and user config off, so it never touches a repository it runs inside."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .repo import clean_env

DOCS = {
    "docs/tuning.md": "# Tuning\n\nTune `RetryPolicy.backoff()` per queue.\n",
    "README.md": (
        "# Fixture\n\n"
        "Call `RetryPolicy.backoff()` between attempts; it uses `os.path.join`.\n"
        "Accounts come from `connectAccount`, and settings from `app.json`.\n"
        "Run `npm install`, set `true`, export `GITHUB_TOKEN`, see `https://example.com/a.py`.\n"
        "Defaults live in `config/app.yml` and `config/missing.yml`; sources in `src/`.\n"
        "Tasks were in `tasks.toml`; chart settings go in `values.yaml`.\n"
    ),
    # reStructuredText: a role with `~`, an autodoc target, another project's API by an
    # intersphinx prefix, and a code block naming the removed function, which is skipped.
    "docs/api.rst": (
        "API\n===\n\n"
        ".. autofunction:: get_user\n\n"
        "Tune :attr:`~RetryPolicy.max_retries`; connect with :class:`python:http.client.HTTPConnection`.\n\n"
        ".. code-block:: python\n\n"
        "    get_user(1)\n"
    ),
    "docs/guide.md": (
        "# Guide\n\n"
        "Set `RetryPolicy.max_retries` before restarting.\n"
        "The old uploader is `src/legacy_upload.py`; helpers are in `src/old_name.py`.\n"
        "The policy is in `../src/retry.py`; jobs fire `before_job_start`; tools include `tool_run`.\n"
        "Watch the `app_requests_total` metric; another team keeps `elsewhere/ops.yml`.\n"
        "Users load through `get_user`; reports lived in `reports/`.\n"
        "Compression read `zlib_level`, capped by `ZLIB_MAX`, and reads `zlib_window`; the schema held `gen_field`.\n\n"
        "````markdown\n"
        "```python\n"
        "`example_only_name` inside a fence is not judged\n"
        "```\n"
        "````\n\n"
        "With --noisy, prose like retry_limit and staleHelper gets read too.\n"
    ),
    "i18n/fr/guide.md": "Utilisez `RetryPolicy.max_retries` avant de redemarrer.\n",
    # History documents cite removed code on purpose; read only with --history.
    "CHANGELOG.md": "# Changelog\n\n- Speeds up `connectAccount`.\n",
    "docs/release-notes/v2.md": "# v2\n\nFaster `get_user`.\n",
    # A removal note cites the removed name on purpose, so its drift is only checked by
    # hand; the successor it points to is judged as usual (`retry_cap` was never in the
    # code), and so is the next line.
    # A heading with a removal word makes its section a removal note, up to the next
    # heading at its level; `get_user` under the next heading is judged as usual.
    "docs/upgrade.md": (
        "`RetryPolicy.max_retries` is removed in favor of `RetryPolicy.retry_cap`.\n"
        "Accounts still come from `connectAccount`.\n\n"
        "## Removed modules\n\n- `src/legacy_upload.py`\n\n### Details\n\n- `reports/`\n\n"
        "## Users\n\nUsers load through `get_user`.\n"
    ),
    # A blog announces releases, so it is history by default.
    "docs/blog/launch.md": "Launch day: `connectAccount` is fast.\n",
    # Attributes override the built-in rules (see .gitattributes below): `notes/` becomes
    # history, `site/blog/` is read after all, and `examples/` is never read.
    "notes/draft.md": "Draft: `get_user` is fast.\n",
    "site/blog/howto.md": "How to: start from `src/legacy_upload.py`.\n",
    "examples/demo.md": "Demo: `get_user` and `connectAccount`.\n",
    # UI labels, which docs/ui.md marks in bold as .gitattributes declares: `Export` left the
    # catalog, `Save draft` stays, and `really` never was a catalog string.
    "docs/ui.md": "Select **Files > Save draft**, then **Export**. This is **really** it.\n",
}

BEFORE = {
    "src/retry.py": "import os\n\nclass RetryPolicy:\n    max_retries = 5\n\n"
                    "    def backoff(self, attempt):\n        return os.path.join('logs', str(attempt))\n",
    "src/accounts.ts": "export function connectAccount() { return [] }\n",
    "src/legacy_upload.py": "def upload(path):\n    return path\n",
    "src/old_name.py": "def helper_one():\n    return 1\n\ndef helper_two():\n    return 2\n",
    "src/settings.py": "SETTINGS_FILE = 'app.json'\n",
    "src/tools.py": "tool_run = 1\n",
    "src/users.py": "def get_user(uid):\n    return uid\n",
    "reports/weekly.py": "def weekly():\n    return []\n",
    "config/app.yml": "database:\n  pool_size: 5\n",
    # Not the repository's own code: a vendored library and a file .gitattributes marks
    # generated. Both leave, and the names they held must not read as drift.
    "third_party/zlib/deflate.go": "zlib_level = 1\n",
    "gen/schema.go": "gen_field = 1\n",
    ".gitattributes": ("gen/** linguist-generated=true\nnotes/** gage-history\n"
                       "site/blog/** -gage-history\nexamples/** gage-ignore\n"
                       "locale/*.po gage-catalog\ndocs/ui.md gage-label=bold\n"),
    "locale/en.po": ('msgid "Menu|Files"\nmsgstr ""\n\nmsgid "Save draft"\nmsgstr ""\n\n'
                     'msgid "Export"\nmsgstr ""\n'),
    # `zlib_window` leaves the own code but the vendored library still ships it, so it
    # stays live: presence counts bundled code even though history does not.
    "src/compress.py": "zlib_window = 15\nZLIB_MAX = 9\n",
    # A bare file name: `tasks.toml` sat at the root, where the README's words place it,
    # so it drifted; `values.yaml` only ever sat deep in the tree, so a person decides.
    "tasks.toml": "nightly = true\n",
    "deploy/chart/values.yaml": "replicas: 1\n",
    "third_party/zlib/inflate.go": "zlib_window = 15\n",
}

AFTER = {
    "src/retry.py": BEFORE["src/retry.py"].replace("max_retries", "retry_limit"),
    "src/accounts.ts": "export function connectedAccounts() { return [] }\n",
    "src/tools.py": "verb = 'run'\nname = f'tool_{verb}'\n",
    # `app_requests_total` is never a literal, but the code builds it from parts that
    # remain: probably live, so it is told apart from a name that was never here.
    "src/metrics.py": "kind = 'requests_total'\nname = f'app_{kind}'\n",
    # `get_` and `user` both remain, but never as a string or template prefix, so
    # `get_user` must stay certain drift: the negative control for the runtime test. Its
    # docstring still names `uid`, a parameter it no longer takes.
    "src/users.py": 'def get_name(user):\n    """Load a name.\n\n    :param user: who\n    :param uid: an id\n    """\n'
                    "    return user\n",
    "locale/en.po": 'msgid "Menu|Files"\nmsgstr ""\n\nmsgid "Save draft"\nmsgstr ""\n',
}
DELETED = ("src/legacy_upload.py", "reports/weekly.py", "third_party/zlib/deflate.go", "gen/schema.go",
           "src/compress.py", "tasks.toml", "deploy/chart/values.yaml")
RENAMED = {"src/old_name.py": "src/new_name.py"}

EXPECTED_DRIFT = {
    ("docs/api.rst", "get_user"),
    ("docs/api.rst", "RetryPolicy.max_retries"),
    ("README.md", "connectAccount"),
    ("docs/guide.md", "RetryPolicy.max_retries"),
    ("docs/guide.md", "src/legacy_upload.py"),
    ("docs/guide.md", "src/old_name.py"),
    ("docs/guide.md", "get_user"),
    ("docs/guide.md", "reports/"),
    ("i18n/fr/guide.md", "RetryPolicy.max_retries"),
    ("README.md", "tasks.toml"),
    ("docs/upgrade.md", "connectAccount"),
    ("docs/upgrade.md", "get_user"),
    ("site/blog/howto.md", "src/legacy_upload.py"),
}
EXPECTED_UNKNOWN = {
    ("docs/guide.md", "elsewhere/ops.yml"),
    ("docs/guide.md", "before_job_start"),
    ("docs/guide.md", "zlib_level"),
    ("docs/guide.md", "gen_field"),
    ("docs/upgrade.md", "RetryPolicy.retry_cap"),
}
EXPECTED_AMBIGUOUS = {("README.md", "values.yaml")}
EXPECTED_NOTED = {("docs/upgrade.md", "RetryPolicy.max_retries"), ("docs/upgrade.md", "src/legacy_upload.py"),
                  ("docs/upgrade.md", "reports/")}
EXPECTED_HISTORY_DRIFT = {
    ("CHANGELOG.md", "connectAccount"),
    ("docs/release-notes/v2.md", "get_user"),
    ("docs/blog/launch.md", "connectAccount"),
    ("notes/draft.md", "get_user"),
}
EXPECTED_GENERATED = {("docs/guide.md", "tool_run")}
EXPECTED_ASSEMBLED = {("docs/guide.md", "app_requests_total")}
# Never in history, but `config/` is: a broken in-repository link, shown by default.
EXPECTED_IN_TREE = {("README.md", "config/missing.yml")}
EXPECTED_NOISY = {("docs/guide.md", "staleHelper")}
# Read only with ast-grep, as every code comment is.
EXPECTED_STALE = {("src/users.py", "uid")}
EXPECTED_LABEL = {("docs/ui.md", "Export")}
EXPECTED_LABEL_UNKNOWN = {("docs/ui.md", "really")}


STAGED_BEFORE = {"src/jobs.py": "job_send = 1\n", "docs/jobs.md": "Jobs run through `job_send`.\n",
                 "ci/jobs.yml": "SYNC_TIMEOUT: 30\n",
                 "docs/env.md": "Set `SYNC_TIMEOUT` and `OTHER_SYSTEM_KEY`.\n",
                 "ci/build.yml": "MOVED_KEY: 1\nKEPT_KEY: 1\n", "ci/lint.yml": "KEPT_KEY: 1\n",
                 "docs/keys.md": "Set `MOVED_KEY` and `KEPT_KEY`.\n"}


# A change staged on top of the fixture for `check`. It removes `backoff`, which the
# README cites, adds a doc line citing `connectAccount` (drifted before this change), and
# adds one naming `brand_new_typo`, which never existed. The older drift must stay quiet.
STAGED = {
    "src/retry.py": AFTER["src/retry.py"].replace("backoff", "wait_for"),
    "docs/new.md": "# New\n\nConnect with `connectAccount`, then call `brand_new_typo`.\n",
    # `job_send` leaves the code as a literal while `"job_` and `send` remain, so the
    # check may not block on it: the staged twin of the audit's runtime case.
    "src/jobs.py": "verb = 'send'\nname = f\"job_{verb}\"\n",
    # A vendor bump drops `zlib_window`, which a doc cites; only own code makes drift,
    # so it must not block.
    "third_party/zlib/inflate.go": "\n",
    # A changelog line citing the removed name must not block it: history docs are out of
    # scope. It avoids a removal word so that scope, not the removal-note rule, is tested.
    "CHANGELOG.md": DOCS["CHANGELOG.md"] + "- Speeds up `RetryPolicy.backoff()`.\n",
    # A doc line the change rewrites yet still cites the removed name on: a person kept it,
    # so it only warns. The README's untouched line still blocks.
    "docs/tuning.md": "# Tuning\n\nTune `RetryPolicy.backoff()` for each queue.\n",
    # Nor may the removal note an ordinary doc gains alongside it; it only warns.
    "docs/upgrade.md": DOCS["docs/upgrade.md"] + "`RetryPolicy.backoff()` is removed; use `wait_for()`.\n",
    # Renaming `user` leaves the docstring naming it, which blocks; `uid`, stale before the
    # change, stays quiet.
    "src/users.py": AFTER["src/users.py"].replace("(user)", "(person)").replace("return user", "return person"),
    # The change renames an environment variable a doc cites, which warns; one the code never
    # held, in the same line, stays quiet.
    "ci/jobs.yml": "SYNC_LIMIT: 30\n",
    "docs/env.md": STAGED_BEFORE["docs/env.md"] + "\nAlso set `NEVER_HELD_KEY`.\n",
    # A constant one file drops while another still holds it, and one the change moves to
    # another file, both stay quiet: the code still has them.
    "ci/build.yml": "\n",
    "ci/lint.yml": "KEPT_KEY: 1\nMOVED_KEY: 1\n",
    # The catalog loses `Save draft`, which docs/ui.md marks as a label: it blocks.
    "locale/en.po": 'msgid "Menu|Files"\nmsgstr ""\n',
}
EXPECTED_CHECK = {
    ("README.md", "RetryPolicy.backoff()", "removed-here"),
    ("docs/new.md", "connectAccount", "cites-drift"),
    ("docs/new.md", "brand_new_typo", "added-unknown"),
    ("docs/jobs.md", "job_send", "removed-maybe-built"),
    ("docs/upgrade.md", "RetryPolicy.backoff()", "removed-noted"),
    ("docs/tuning.md", "RetryPolicy.backoff()", "removed-edited"),
    ("docs/ui.md", "Save draft", "label-gone"),
    ("docs/env.md", "SYNC_TIMEOUT", "removed-constant"),
}
EXPECTED_CHECK_STALE = {("src/users.py", "user", "param-gone")}


def stage(root: Path) -> Path:
    """Stage STAGED on a built fixture, uncommitted; returns `root`."""
    _write(root, STAGED)
    _git(root, "add", "-A")
    return root


def _git(root: Path, *args: str) -> None:
    env = {**clean_env(), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    conf = ["-c", "user.name=gage", "-c", "user.email=gage@example.invalid",
            "-c", "commit.gpgsign=false", "-c", f"core.hooksPath={os.devnull}"]
    subprocess.run(["git", "-C", str(root), *conf, *args], check=True, capture_output=True, env=env)


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, body in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")


def build(root: Path) -> Path:
    """Write the fixture's two commits under `root`; returns `root`."""
    _git(root, "init", "-q", "-b", "main")
    _write(root, {**DOCS, **BEFORE})
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "before")
    _write(root, {**AFTER, **STAGED_BEFORE})
    for rel in DELETED:
        _git(root, "rm", "-q", rel)
    for old, new in RENAMED.items():
        _git(root, "mv", old, new)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "after")
    return root
