#!/usr/bin/env bash
# UI labels in `check`: over real commits that change a string catalog, forwards (the commit)
# and backwards (undoing it, which removes what it added), the narrowed check must raise
# exactly the flags a check reading every doc raises (GAGE_CHECK_READ_ALL=1), and it prints
# every label flag for a person to judge. The declarations go in the clone's
# .git/info/attributes, which a pinned tree's .gitattributes cannot override or carry.
# Usage: label-equivalence.sh [gage command] [commits per corpus]
#   default: this checkout's source; e.g. label-equivalence.sh gage 15 tests the installed release
# Needs `jq`. No `set -e`: ((n++)) returns 1 when n is 0.
set -uo pipefail
source "$(dirname "$0")/corpora.sh"
GAGE=$(gage_cmd "${1:-}") || exit 2
N=${2:-15}
declare -A PIN=(
  [weblate]=54be77c9a47a62bd1fb3fab26a5d8a042ed7b679
  [zulip]=4ea5f6378072e375fe1d4a5e20bcb37ae0f061d8
)
declare -A CATALOG=(
  [weblate]=weblate/locale/django.pot
  [zulip]=locale/en_GB/translations.json
)
declare -A ATTRS=(
  [weblate]=$'weblate/locale/django.pot gage-catalog\nweblate/locale/djangojs.pot gage-catalog\ndocs/** gage-label=guilabel'
  [zulip]=$'locale/en_GB/translations.json gage-catalog\nlocale/en_GB/LC_MESSAGES/django.po gage-catalog\nstarlight_help/** gage-label=bold'
)
command -v jq >/dev/null || { echo "label-equivalence needs jq" >&2; exit 2; }
# A run that printed no JSON (a crash: stderr is discarded) reads as BROKEN, never as no flags.
flags() { [[ -n $1 ]] && jq -S -c '[.flags[] | [.doc, .line, .text, .reason, .blocking]] | sort' <<<"$1" 2>/dev/null || echo BROKEN; }
same=0; differ=0; labeled=0
for r in weblate zulip; do
  clone=$(corpus "$r" "${PIN[$r]}") || exit 2
  # absolute: a plain clone answers `.git`, which the shell would read against its own cwd
  info=$(git -C "$clone" rev-parse --path-format=absolute --git-common-dir)/info
  mkdir -p "$info" && printf '%s\n' "${ATTRS[$r]}" > "$info/attributes"
  t0=$SECONDS
  for c in $(git -C "$clone" rev-list --no-merges -n "$N" "${PIN[$r]}" -- "${CATALOG[$r]}"); do
    for range in "$c~1..$c" "$c..$c~1"; do
      a=$(cd "$clone" && GAGE_CHECK_READ_ALL=1 $GAGE check "$range" --json 2>/dev/null)
      b=$(cd "$clone" && $GAGE check "$range" --json 2>/dev/null)
      if [[ $(flags "$a") == "$(flags "$b")" && $(flags "$b") != BROKEN ]]; then ((same++)); else
        ((differ++)); echo "DIFFER $r $range"
        diff <(flags "$a") <(flags "$b") | sed 's/^/    /' | head -8
      fi
      (( $(jq -r '.labels.labels // 0' <<<"$a" 2>/dev/null || echo 0) > 0 )) && ((labeled++))
      jq -r --arg r "$r" --arg range "$range" '.flags[] | select(.kind | test("label")) |
        "  \($r) \($range[0:10]) \(.reason) \(.doc):\(.line) \(.text)"' <<<"$a" 2>/dev/null
    done
  done
  rm -f "$info/attributes"
  echo "$r: $((SECONDS - t0))s"
done
echo "$same same, $differ differ; $labeled runs read labels"
# A run that read no label (declarations written where git never looks) would pass vacuously.
(( labeled == 0 )) && { echo "GATE FAIL: no run read a label"; exit 1; }
(( differ == 0 )) && echo "GATE PASS" || { echo "GATE FAIL"; exit 1; }
