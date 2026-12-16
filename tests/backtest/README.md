# Backtest gates

Release gates that run Gage against real repositories at pinned commits. They need the network on first use and take minutes, so they stay out of the unit suite: nothing here matches `test*.py`, and `python3 -m unittest discover -s tests` never imports it. They need bash 4.3 or later, git and python3; on macOS that means Homebrew's bash ahead of `/bin/bash` on the PATH.

Each script clones its corpora into `${XDG_CACHE_HOME:-~/.cache}/gage-backtest`, or into `GAGE_BACKTEST_CACHE` when set, and checks every commit in a throwaway worktree. The clones are full, because the removal walk reads every patch in history.

With no argument, the four gates that take one Gage command test the source in this checkout. To test another build, give its command as one string: `gage` for the installed release. A relative script path in it is resolved against the directory you run from. Each gate prints the build it tests. `scripts/pre-release.sh` runs `rst-controls.sh` and `django-controls.sh` on the source during every release, after the pull and before the version stamp, and a failure in either stops the release. Paths holding spaces are not supported.

## rst-controls.sh `[gage command]`

Five commits in requests and urllib3. Four removed a name their reStructuredText docs still used, and must block at the expected doc lines; one must not block. One positive rebuilds its commit without the doc half, so the docs that commit fixed are stale again. The negative passes only on exit 0 with Gage's all-clear line, after reading at least one doc, so a crash cannot pass it. Run it before any change to rst or Sphinx reading.

## django-controls.sh `[gage command]`

Django's docs are `.txt`, read through `docs/conf.py`'s `source_suffix`.

- A code-only rebuild of the commit that removed `get_storage_class()` must block three lines of `storage.txt`. It must not block the removal note on line 41.
- An audit at a pinned revision must read at least 250 docs and date at least one finding. Otherwise the negatives below are not run and the gate fails.
- No finding may date to a docs-only commit.
- `sql.txt` defines `dictfetchall` itself, so its mentions of it are not drift.
- `deprecation.txt` is read as history.

## walk-equivalence.sh `"<gage A>" "<gage B>" [corpus ...]`

Passes only when both builds give byte-identical `audit --all --json --unknown` output, and build A dates at least one finding. The corpora are Tempo, Vite, Django, urllib3 and a synthetic repository unless you name some. Run it before any change to the removal walk.

`walk-synth.sh DIR` builds the synthetic repository fresh on every run. It holds the cases a reordered or chunked walk could date wrongly:

- a name removed in two far-apart commits;
- a name removed, re-added and removed again;
- a data file renamed and edited in one commit;
- a removal on a merged side branch;
- a name never in the code.

Build A must also match the recorded dates, so two builds wrong in the same way still fail.

`walk-equivalence.sh --selfcheck "python3 src/gage/gage.py"` proves the gate can fail. It runs the two deliberately broken builds in `mutants.py`, one dating every name to its oldest removal and one walking without rename detection. Each must be reported as differing or misdating; a mutant that merely crashes fails the self-check. A must also pass against itself.

To gate the removal cache, give B as `"env GAGE_CACHE=DIR python3 src/gage/gage.py"` with an empty `DIR` and run the gate twice: the first run builds the cache while it answers, the second answers from it alone. Both must pass. Run it before any change to `removalcache` or to how `history.by_commit` reads a diff, and bump `removalcache.VERSION` when that reading changes in code rather than in a pattern or list.

## check-equivalence.sh `[gage command] [commits per corpus]`

`check` reads only the docs a change can make false. Over the last N non-merge commits of Tempo, Vite, Django and urllib3, forwards (the commit) and backwards (undoing it, which removes what it added), the narrowed check must raise exactly the flags a check reading every doc raises (`GAGE_CHECK_READ_ALL=1`). A run that prints no JSON counts as differing. It needs `jq`. Run it before any change to `check`'s narrowing or to how presence, history or comments are read.

## label-equivalence.sh `[gage command] [commits per corpus]`

The same comparison over commits that change a string catalog in Weblate (reStructuredText, `:guilabel:`) and Zulip (MDX, bold), with the label declarations written to each clone's `.git/info/attributes` for the run. It prints every label flag the full read raises, for a person to judge. Run it before any change to `labels`.

## Adding a control

Pin a full 40-character commit hash, never a branch; `corpus` refuses anything else. State what the control proves in a comment beside it. Give every negative a precondition that fails when the run reads nothing.
