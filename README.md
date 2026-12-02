# Gage

Docs that still match the code. Gage reads a git repository's Markdown, finds every code name and file path the docs mention, and reports the ones the code once had and no longer has, with the commit that removed them.

```
$ gage audit docs/
gage audit: 46 docs, 212 mentions in /work/acme

Drifted: the code had it, the docs still say it: 2
  docs/retries.md:14  `RetryPolicy.max_retries`  max_retries left the code in 3f2a9c1e0 (2026-03-02)
  docs/upload.md:8  `src/legacy_upload.py`  deleted in 81bd04a77 (2026-02-11)

Never in this repository: another system's name, or a typo: 1
  docs/hosts.md:22  `before_agent_start`  was never in this repository
```

Gage needs no annotations and keeps no index. It works from what git already records: the names the code holds today, and the commits that removed the rest.

## What it reports

- **Drifted.** A name or path the code once had and no longer has. Gage names the commit that removed the name, or deleted or renamed the file, so a reader sees when the doc went stale and what replaced it. These findings are decidable, and they are the only ones a future `gage check` will block on.
- **Possibly built at runtime.** A name that left the code as a literal while its parts remain, such as `tool_run` when the code now builds `f"tool_{verb}"`. Check these by hand.
- **Never in this repository.** A name or path no commit ever held: another system's API, a user's config file, or a typo. Gage reports it and never blocks on it.

Gage judges only code-shaped text: a qualified name (`Policy.backoff`), snake_case, camelCase, PascalCase, a call (`backoff()`) or a file path. A plain word in backticks, an environment variable, a command, a URL and anything inside a fenced code block are left alone. `--noisy` also judges unmarked names in prose, in a section of its own.

## Usage

```
gage audit [paths ...] [--only GLOB] [--exclude GLOB] [--noisy] [--json] [--plan] [--all]
gage selftest
```

With no paths, `gage audit` finds the repository root from the current directory and reads every tracked Markdown file. A whole-repository run asks before it starts when it would read more than 200 docs, and without a terminal attached it needs `--all`. `--plan` prints how many docs a run would read, then stops. `--exclude 'i18n/**'` leaves localized files out, and `--only 'i18n/**'` audits nothing else.

`gage selftest` builds a small repository with planted drift and fails if Gage misses any of it or reports anything else.

## Requirements

Python 3.11 or later and git. Gage reads tracked files only, through `git ls-files`, `git grep` and `git log`.

## Status

Early. `audit` works on Markdown and MDX in any language's repository. `check`, a guard for staged changes and pull requests that fails only on drift a change introduces, comes next, followed by stale-sentence detection from `git blame`.

## License

MIT. Copyright Mr. Jackdaw Company LLC.
