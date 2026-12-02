# Gage

Docs that still match the code. Gage reads a git repository's Markdown, finds every code name and file path the docs mention, and reports the ones the code once had and no longer has, with the commit that removed them. `gage audit` shows the drift a repository already carries; `gage check` stops a commit or pull request from adding more.

```
$ gage audit docs/
gage audit: 46 docs, 212 mentions in /work/acme

Drifted: the code had it, the docs still say it: 2
  docs/retries.md:14  `RetryPolicy.max_retries`  max_retries left the code in 3f2a9c1e0 (2026-03-02)
  docs/upload.md:8  `src/legacy_upload.py`  deleted in 81bd04a77 (2026-02-11)

Never in this repository: another system's name, or a typo: 1
  docs/hosts.md:22  `before_job_start`  was never in this repository
```

Gage needs no annotations and keeps no index. It works from what git already records: the names the code holds today, and the commits that removed the rest.

## What it reports

- **Drifted.** A name or path the code once had and no longer has. Gage names the commit that removed the name, or deleted or renamed the file, so a reader sees when the doc went stale and what replaced it. These findings are decidable, and they are the only kind `gage check` blocks on.
- **Possibly built at runtime.** A name that left the code as a literal while its parts remain, such as `tool_run` when the code now builds `f"tool_{verb}"`. Check these by hand.
- **Never in this repository.** A name or path no commit ever held: another system's API, a user's config file, or a typo. Gage reports it and never blocks on it.

Gage judges only code-shaped text: a qualified name (`Policy.backoff`), snake_case, camelCase, PascalCase, a call (`backoff()`) or a file path with a known extension or a trailing slash. A plain word in backticks, an environment variable, a command, a URL, a host name and anything inside a fenced code block are left alone. `--noisy` also judges unmarked names in prose, in a section of its own.

Names match by segment: `RetryPolicy.max_retries` counts as present when both `RetryPolicy` and `max_retries` occur in the code, together or apart. That keeps Gage free of language parsers, and it means a name moved to another class reads as present.

## Usage

```
gage audit [paths ...] [--only GLOB] [--exclude GLOB] [--noisy] [--json] [--plan] [--all]
           [--fail-on-drift] [--root DIR]
gage check [--staged | BASE..HEAD | BASE...HEAD | BASE] [--only GLOB] [--exclude GLOB] [--json] [--root DIR]
gage selftest
```

With no paths, `gage audit` finds the repository root from the current directory, or from `--root`, and reads every tracked Markdown and MDX file. Without a terminal attached, a whole-repository run needs `--all` at any size; at a terminal it asks first when it would read more than 200 docs. `--plan` prints how many docs a run would read, then stops. `--exclude 'i18n/**'` leaves localized files out, and `--only 'i18n/**'` audits nothing else.

`audit` exits 0 whether or not it finds drift; `--fail-on-drift` makes drift exit 1. A usage or repository error exits 2, and declining the confirmation exits 3.

`gage selftest` builds a small repository with planted drift and fails if Gage misses any of it or reports anything else.

## Guarding commits and pull requests

`gage check` reads every doc in scope at the head of a change, since a code change can make an untouched doc false, and judges only the drift the change adds. It blocks, exiting 1, when the change removes a name or path a doc still cites, or when a doc line the change adds cites something already drifted. Drift that was there before the change never blocks; `gage audit` reports it. A removed name the code may still build at runtime, and a never-seen name on an added line (often a typo), are listed for a person to check and never block.

With no range it checks staged work against `HEAD`, which makes it a pre-commit hook. With lefthook:

```yaml
pre-commit:
  commands:
    gage:
      run: gage check --staged
```

In CI, compare the pull request with its target branch from their merge base. A shallow clone has no merge base, so fetch full history first (`fetch-depth: 0` on GitHub's checkout action):

```
gage check origin/main...HEAD
```

`check` exits 1 when anything blocks, 0 otherwise, and 2 on a usage or repository error, such as a range naming no commit. Inside a pre-commit hook it reads the index git hands the hook, so `git commit -a` is checked as committed.

Any hook runner works the same way: Gage is a command with an exit code.

## Requirements

Python 3.11 or later and git. Gage reads only tracked files, and never writes. `audit` reads the docs from the working tree, so uncommitted edits count; `check` reads the index or the commits it compares, so unstaged edits never decide a commit. Code is read through `git grep` and `git log`. Gage ignores the `GIT_*` variables it inherits except a hook's own index, so it is safe inside a git hook.

## Status

Early. `audit` and `check` work on Markdown and MDX in a repository of any language. Stale-sentence detection from `git blame`, which needs per-language definitions, comes next.

## License

MIT. Copyright Mr. Jackdaw Company LLC.
