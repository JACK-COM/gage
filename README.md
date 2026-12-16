<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/gage-dark.svg">
  <img src="docs/gage-light.svg" alt="Gage" width="112">
</picture>
</p>

# Gage

*Stand by what you wrote.* One piece of [the Panoply](https://github.com/JACK-COM/homebrew-panoply).

A gage was the glove a knight threw down as a pledge to stand by his word. Gage holds your repository's docs to theirs: it reports names, labels, and file paths that the docs still cite after the code dropped them. It works with your existing git repository, reading only the files git tracks, and runs as a pre-commit hook, a CI check, or a step in an agent's code review.

**[Read the Gage guide](https://github.com/JACK-COM/homebrew-panoply/blob/main/docs/gage/README.md)**: when to use it, the first five minutes, what each finding means, guarding commits and pull requests, and troubleshooting.

## Install

```sh
brew tap jack-com/panoply
brew trust --formula jack-com/panoply/gage
brew install jack-com/panoply/gage
```

Or with [uv](https://docs.astral.sh/uv/): `uv tool install git+https://github.com/JACK-COM/gage`.

Then run `gage selftest`, and add `gage check --staged` to your pre-commit hook. The guide shows the hook and the CI step.

## Requirements

- Python 3.11 or later
- git
- macOS or Linux; on Windows, run it under WSL

Optional:

- [ast-grep](https://ast-grep.github.io), to read the comments and docstrings in your preferred languages. Gage reads Swift, Kotlin, Python, TypeScript, JavaScript, Go, and Ruby out of the box, and `gage languages add` adds any other language ast-grep parses ([Customize your installation](https://github.com/JACK-COM/homebrew-panoply/blob/main/docs/gage/make-it-yours.md#add-a-language)). Without ast-grep, Gage reads code as text, so `check` passes a change that leaves a removed name only in a comment.
- [Locket](https://github.com/JACK-COM/homebrew-panoply/blob/main/docs/locket/README.md) 0.16 or later, to check a Locket store's notes and skip its logs.

## Developing

`src/gage/gage.py` is the entry point, and `gagelib` holds one module per job:
- `scope` picks the docs
- `mentions` finds the code-shaped text in them
- `repo` holds the only git runner; `history`, the removal walk, runs git through it
- `removalcache` keeps the opt-in removal cache, one SQLite file per repository; `history` reads the diffs it stores
- `structure` is the only module that runs ast-grep, through `_languages`, panoply-lib's language table. The table lays the rows a user added in the Panoply settings (`_settings`) over its own
- `languagescmd` lists, adds, removes, checks, and probes those rows
- `suspects` lists the doc lines whose cited signature changed after them
- `params` finds docstrings naming a parameter the function beneath no longer takes
- `labels` checks the interface text that docs mark against the string catalogs that `.gitattributes` declares
- `locketroles` is the only module that runs `locket`, to learn a memory store's ledgers
- `resolve` sorts each mention into a finding
- `audit` and `check` are the two verbs
- `report` prints them
- `cli` parses the command line

`make test` type-checks the code as Python 3.11 reads it (mypy, strict), then runs `tests/` (stdlib `unittest`) and `gage selftest`. The selftest builds a repository with every kind of finding planted and fails on any miss or extra.

## Releasing

`make version` (or `version-minor`, `version-major`) computes the next version from `__version__` and hands it to `scripts/release.sh X.Y.Z`. The script refuses a module past 800 lines and runs `make test` and the [backtest controls](tests/backtest/README.md) before it stamps the version, so a failed release leaves the tree clean. It then tags and pushes, moves the formula in [the tap](https://github.com/JACK-COM/homebrew-panoply) to the new tarball, and names any guide page the release has moved past.
