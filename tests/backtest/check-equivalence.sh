#!/usr/bin/env bash
# `check` reads only the docs a change can make false. This gate proves the narrowing loses
# nothing: over real commits of each corpus, forwards (the commit) and backwards (undoing it,
# which removes what it added), the narrowed check must raise exactly the flags a check
# reading every doc raises (GAGE_CHECK_READ_ALL=1).
# Usage: check-equivalence.sh [gage command] [commits per corpus]
#   default: this checkout's source; e.g. check-equivalence.sh gage 40 tests the installed release
# Needs `jq`. No `set -e`: ((n++)) returns 1 when n is 0.
set -uo pipefail
source "$(dirname "$0")/corpora.sh"
GAGE=$(gage_cmd "${1:-}") || exit 2
N=${2:-40}
declare -A PIN=(
  [tempo]=c1eec901814da88c2d706d0b943450a658b517b9
  [vite]=7ef42b169dafe5a7cf776f4295c7cf3d430fd3e4
  [django]=5b0c26e7f6165433e212b27939e6e7940e0eb471
  [urllib3]=90afd7d87cb348c16094cc24493971324be928a0
)
command -v jq >/dev/null || { echo "check-equivalence needs jq" >&2; exit 2; }
# A run that printed no JSON (a crash: stderr is discarded) reads as BROKEN, never as no flags.
flags() { [[ -n $1 ]] && jq -S -c '[.flags[] | [.doc, .line, .text, .reason, .blocking]] | sort' <<<"$1" 2>/dev/null || echo BROKEN; }
same=0; differ=0; narrowed=0; read_narrow=0; read_all=0
for r in tempo vite django urllib3; do
  clone=$(corpus "$r" "${PIN[$r]}") || exit 2
  t0=$SECONDS
  for c in $(git -C "$clone" rev-list --no-merges -n "$N" "${PIN[$r]}"); do
    for range in "$c~1..$c" "$c..$c~1"; do
      a=$(cd "$clone" && GAGE_CHECK_READ_ALL=1 $GAGE check "$range" --json 2>/dev/null)
      b=$(cd "$clone" && $GAGE check "$range" --json 2>/dev/null)
      if [[ $(flags "$a") == "$(flags "$b")" && $(flags "$b") != BROKEN ]]; then ((same++)); else
        ((differ++)); echo "DIFFER $r $range"
        diff <(flags "$a") <(flags "$b") | sed 's/^/    /' | head -8
      fi
      [[ $(jq -r .narrowed <<<"$b" 2>/dev/null) == true ]] && ((narrowed++))
      ((read_narrow += $(jq -r '.docs // 0' <<<"$b" 2>/dev/null || echo 0),
        read_all += $(jq -r '.docs // 0' <<<"$a" 2>/dev/null || echo 0)))
    done
  done
  echo "$r: $((SECONDS - t0))s"
done
echo "$same same, $differ differ; $narrowed narrowed; docs read $read_narrow of $read_all"
(( differ == 0 )) && echo "GATE PASS" || { echo "GATE FAIL"; exit 1; }
