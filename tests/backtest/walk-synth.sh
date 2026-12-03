#!/usr/bin/env bash
# Builds the synthetic repository for walk-equivalence.sh at $1 and writes $1.expected: one
# "word sha" line per word whose removal date is known. A reordered or chunked walk could get each wrong:
#   two_chunks   removed from old.py early and from new.py about 640 commits later: newest wins
#   cycle_word   added, removed, re-added, removed again: the second removal wins
#   data_key     config.yaml renamed to settings.yaml and the key dropped in one commit (needs -M)
#   merge_word   removed on a side branch merged with --no-ff: the branch commit, not the merge
#   never_word   never in code: must not be dated at all
# Usage: walk-synth.sh DIR   (DIR is deleted first; it must be a new or scratch directory)
set -euo pipefail
[[ -n ${1:-} && $1 != / && $1 != "$HOME" ]] || { echo "usage: walk-synth.sh DIR (a scratch directory)" >&2; exit 2; }
mkdir -p "$1"; R=$(cd "$1" && pwd)
rm -rf "$R" "$R.expected"; mkdir -p "$R/docs" "$R/src"; cd "$R"
git init -q -b main
git config commit.gpgsign false; git config core.hooksPath /dev/null
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
BASE=1704067200  # 2024-01-01; commit n is stamped BASE + n minutes, author and committer alike
n=0
stamp() { export GIT_AUTHOR_DATE="@$((BASE + n * 60)) +0000" GIT_COMMITTER_DATE="@$((BASE + n * 60)) +0000"; }
commit() { n=$((n + 1)); stamp; git add -A; git commit -q --no-verify -m "$1"; }
# Filler commits through one fast-import stream onto the current branch: a process per commit took
# about 3 minutes for the whole repository under load. The stream is written to a file, not piped,
# so n advances in this shell and timestamps stay monotonic.
filler() {
  local br i stream; br=$(git symbolic-ref --short HEAD); stream=$(mktemp)
  for i in $(seq "$1"); do
    n=$((n + 1)); local body="f$n" msg="filler $n"
    printf 'commit refs/heads/%s\nauthor t <t@t> %s +0000\ncommitter t <t@t> %s +0000\ndata %s\n%s\n' \
      "$br" "$((BASE + n * 60))" "$((BASE + n * 60))" "$(( ${#msg} + 1 ))" "$msg" >> "$stream"
    (( i == 1 )) && printf 'from %s\n' "$(git rev-parse HEAD)" >> "$stream"
    printf 'M 100644 inline src/filler.py\ndata %s\n%s\n' "$(( ${#body} + 1 ))" "$body" >> "$stream"
  done
  git fast-import --quiet < "$stream"; rm -f "$stream"
  git reset -q --hard "$br"
}
sha() { git rev-parse --short=9 HEAD; }
# Lines config.yaml and settings.yaml share, so the rename sits well above git's 50% similarity.
SHARED=$'retries: 3\ntimeout_seconds: 30\nlog_level: info\ncache_dir: /var/cache/app\nworkers: 4\n'

cat > docs/guide.md <<'EOF'
# Guide

Call `two_chunks` to start. Then `cycle_word` runs, `merge_word` reports,
and the `data_key` setting tunes it. The `never_word` helper is described here too.
EOF
printf 'def two_chunks():\n    pass\n' > src/old.py
printf 'def two_chunks():\n    pass\n' > src/new.py
printf 'def cycle_word():\n    pass\n' > src/cycle.py
printf 'def merge_word():\n    pass\n' > src/merge.py
printf '%sdata_key: 1\nother_key: 2\n' "$SHARED" > src/config.yaml
commit "initial"

filler 50
printf 'x = 1\n' > src/old.py; commit "drop two_chunks from old.py"        # older removal
filler 120
printf 'y = 1\n' > src/cycle.py; commit "drop cycle_word first time"        # first removal
filler 120
printf 'def cycle_word():\n    return 2\n' > src/cycle.py; commit "re-add cycle_word"
filler 120
git mv src/config.yaml src/settings.yaml; printf '%sother_key: 2\nnew_key: 3\n' "$SHARED" > src/settings.yaml
commit "rename config.yaml and drop data_key"; echo "data_key $(sha)" >> "$R.expected"
filler 120
git checkout -q -b side
printf 'z = 1\n' > src/merge.py; commit "drop merge_word on side"; echo "merge_word $(sha)" >> "$R.expected"
git checkout -q main
filler 30
n=$((n + 1)); stamp; git merge -q --no-ff --no-verify side -m "merge side"
filler 60
printf 'w = 1\n' > src/cycle.py; commit "drop cycle_word second time"; echo "cycle_word $(sha)" >> "$R.expected"
filler 60
printf 'v = 1\n' > src/new.py; commit "drop two_chunks from new.py"; echo "two_chunks $(sha)" >> "$R.expected"
filler 20
echo "synthetic: $(git rev-list --count HEAD) commits" >&2
