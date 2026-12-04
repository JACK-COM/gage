<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/gage-dark.svg">
  <img src="docs/gage-light.svg" alt="Gage" width="112">
</picture>
</p>

# Gage

*Stand by what you wrote.* One piece of [the Panoply](https://github.com/JACK-COM/homebrew-panoply).

A gage was the glove a knight threw down as a pledge to stand by his word. Gage holds a repository's docs to theirs: it reports names and file paths present in docs after code dropped them, and interface labels docs still quote after the interface dropped them. As a pre-commit hook or a CI step, it stops a commit or pull request from increasing the divergence between code and docs. It works with your existing git repository.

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

Python 3.11 or later. Gage works with your git installation. Gage can also work with [ast-grep](https://ast-grep.github.io) to find the names, definitions and comments in your code. Gage reads only tracked files: it ignores inherited `GIT_*` variables, except a hook's own index, and is safe inside a git hook.
Gage reads Markdown, MDX and reStructuredText docs and, with ast-grep, the comments in Swift, Kotlin, Python, TypeScript, JavaScript, Go and Ruby code, including each docstring's parameter list; it works with any code beside them. Tested on macOS; on Windows, run it under WSL.

## Developing

`src/gage/gage.py` is the entry point, and `gagelib` holds one module per job:
- `scope` picks the docs
- `mentions` finds the code-shaped text in them
- `repo` holds the only git runner; `history`, the removal walk, runs git through it
- `removalcache` keeps the opt-in removal cache, one SQLite file per repository; `history` reads the diffs it stores
- `structure` is the only module that runs ast-grep, through `_languages`, panoply-lib's language table
- `suspects` lists the doc lines whose cited signature changed after them
- `params` finds docstrings naming a parameter the function beneath no longer takes
- `labels` checks the interface text docs mark against the string catalogs `.gitattributes` declares
- `locketroles` is the only module that runs `locket`, to learn a memory store's ledgers
- `resolve` sorts each mention into a finding
- `audit` and `check` are the two verbs
- `report` prints them
- `cli` parses the command line

`make test` type-checks the code as Python 3.11 reads it (mypy, strict), then runs `tests/` (stdlib `unittest`) and `gage selftest`, which builds a repository with every kind of finding planted and fails on any miss or extra.

## Releasing

`make version` (or `version-minor`, `version-major`) computes the next version from `__version__` and hands it to `scripts/release.sh X.Y.Z`. The script refuses a module past 800 lines and runs `make test` before it stamps the version, so a failed release leaves the tree clean. It then tags and pushes, moves the formula in [the tap](https://github.com/JACK-COM/homebrew-panoply) to the new tarball, and names any guide page the release has moved past.

To key a cache, call `attributes_fingerprint`. To start, call `never_a_gage_name_x`.
