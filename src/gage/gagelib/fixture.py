"""A small synthetic repository with planted drift: the positive control for `selftest`
and the tests. Its history has two commits. The first holds code the docs describe; the
second removes a name, renames a function and a file, and deletes a file, leaving the docs
behind. Every finding Gage must report is listed below, and anything else it reports is a
false positive. Nothing here is copied from a real project."""
from __future__ import annotations

import subprocess
from pathlib import Path

DOCS = {
    "README.md": (
        "# Fixture\n\n"
        "Call `RetryPolicy.backoff()` between attempts; it uses `os.path.join`.\n"
        "Accounts come from `connectAccount`, and settings from `app.json`.\n"
        "Run `npm install`, set `true`, export `GITHUB_TOKEN`, see `https://example.com/a.py`.\n"
        "Defaults live in `config/app.yml` and `config/missing.yml`; sources in `src/`.\n"
    ),
    "docs/guide.md": (
        "# Guide\n\n"
        "Set `RetryPolicy.max_retries` before restarting.\n"
        "The old uploader is `src/legacy_upload.py`; helpers are in `src/old_name.py`.\n"
        "The policy is in `../src/retry.py`; hosts fire `before_agent_start`; tools include `tool_run`.\n\n"
        "```python\n"
        "policy.example_only_name = 1  # `example_only_name` inside a fence is not judged\n"
        "```\n\n"
        "With --noisy, prose like retry_limit and staleHelper gets read too.\n"
    ),
    "i18n/fr/guide.md": "Utilisez `RetryPolicy.max_retries` avant de redemarrer.\n",
}

BEFORE = {
    "src/retry.py": "import os\n\nclass RetryPolicy:\n    max_retries = 5\n\n"
                    "    def backoff(self, attempt):\n        return os.path.join('logs', str(attempt))\n",
    "src/accounts.ts": "export function connectAccount() { return [] }\n",
    "src/legacy_upload.py": "def upload(path):\n    return path\n",
    "src/old_name.py": "def helper_one():\n    return 1\n\ndef helper_two():\n    return 2\n",
    "src/settings.py": "SETTINGS_FILE = 'app.json'\n",
    "src/tools.py": "tool_run = 1\n",
    "config/app.yml": "database:\n  pool_size: 5\n",
}

AFTER = {
    "src/retry.py": BEFORE["src/retry.py"].replace("max_retries", "retry_limit"),
    "src/accounts.ts": "export function connectedAccounts() { return [] }\n",
    "src/tools.py": "verb = 'run'\nname = f'tool_{verb}'\n",
}
DELETED = ("src/legacy_upload.py",)
RENAMED = {"src/old_name.py": "src/new_name.py"}

EXPECTED_DRIFT = {
    ("README.md", "connectAccount"),
    ("docs/guide.md", "RetryPolicy.max_retries"),
    ("docs/guide.md", "src/legacy_upload.py"),
    ("docs/guide.md", "src/old_name.py"),
    ("i18n/fr/guide.md", "RetryPolicy.max_retries"),
}
EXPECTED_UNKNOWN = {
    ("README.md", "config/missing.yml"),
    ("docs/guide.md", "before_agent_start"),
}
EXPECTED_GENERATED = {("docs/guide.md", "tool_run")}
EXPECTED_NOISY = {("docs/guide.md", "staleHelper")}


def _git(root: Path, *args: str) -> None:
    env = ["-c", "user.name=gage", "-c", "user.email=gage@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(root), *env, *args], check=True, capture_output=True)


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
    _write(root, AFTER)
    for rel in DELETED:
        _git(root, "rm", "-q", rel)
    for old, new in RENAMED.items():
        _git(root, "mv", old, new)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "after")
    return root
