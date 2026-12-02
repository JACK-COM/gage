<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/gage-dark.svg">
  <img src="docs/gage-light.svg" alt="Gage" width="112">
</picture>
</p>

# Gage

*Stand by what you wrote.* One piece of [the Panoply](https://github.com/JACK-COM/homebrew-panoply).

A gage was the glove a knight threw down as a pledge to stand by his word. Gage holds a repository's docs to theirs: it reports the names and file paths the docs still mention after the code dropped them, with the commit that dropped each. As a pre-commit hook or a CI step, it stops a commit or pull request from adding more. It works from what git already records, and needs no extra annotations.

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

Python 3.11 or later and git, and nothing else. Gage reads only tracked files and never writes. It ignores the `GIT_*` variables it inherits, except a hook's own index, so it is safe inside a git hook. It reads Markdown and MDX docs, and the code beside them may be in any language. Tested on macOS; on Windows, run it under WSL.

## Developing

`src/gage/gage.py` is the entry point, and `gagelib` holds one module per job:
- `scope` picks the docs
- `mentions` finds the code-shaped text in them
- `repo` is the only module that runs git
- `resolve` sorts each mention into a finding
- `audit` and `check` are the two verbs
- `report` prints them
- `cli` parses the command line

`make test` type-checks the code as Python 3.11 reads it (mypy, strict), then runs `tests/` (stdlib `unittest`) and `gage selftest`, which builds a repository with every kind of finding planted and fails on any miss or extra.

## Releasing

`make version` (or `version-minor`, `version-major`) computes the next version from `__version__` and hands it to `scripts/release.sh X.Y.Z`. The script refuses a module past 800 lines and runs `make test` before it stamps the version, so a failed release leaves the tree clean. It then tags and pushes, moves the formula in [the tap](https://github.com/JACK-COM/homebrew-panoply) to the new tarball, and names any guide page the release has moved past.
