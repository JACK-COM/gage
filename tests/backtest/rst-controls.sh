#!/usr/bin/env bash
# reStructuredText controls: real commits in requests and urllib3 that removed a name their .rst
# docs still used. Four must block at the expected doc lines; one must not block.
# Usage: rst-controls.sh [gage command]   (default: this checkout's source; "gage" tests the installed release)
# No `set -e`: ((pass++)) returns 1 when pass is 0.
set -uo pipefail
source "$(dirname "$0")/corpora.sh"
GAGE=$(gage_cmd "${1:-}") || exit 2
pass=0; fail=0

# run NAME CORPUS SHA MODE EXPECT [--not DOC:LINE ...] [DOC:LINE ...]
#   MODE direct    check the commit as it landed
#   MODE codeonly  rebuild the commit without its doc half, so the docs it fixed are stale again
#   EXPECT block   check exits 1 and its Blocking section lists every DOC:LINE given
#   EXPECT none    check exits 0 and reports "This change adds no drift."
#   --not          a DOC:LINE that must not appear anywhere in the output
run() {
  local name=$1 repo=$2 c=$3 mode=$4 expect=$5; shift 5
  local nots=() locs=()
  while (( $# )); do
    if [[ $1 == --not ]]; then nots+=("$2"); shift 2; else locs+=("$1"); shift; fi
  done
  case $mode in direct|codeonly) ;; *) echo "FAIL $name (mode $mode)"; ((fail++)); return ;; esac
  case $expect in block|none) ;; *) echo "FAIL $name (expect $expect)"; ((fail++)); return ;; esac
  local r wt
  r=$(corpus "$repo" "$c") || { echo "FAIL $name (corpus)"; ((fail++)); return; }
  if [[ $mode == direct ]]; then
    worktree wt "$r" "$c" || { echo "FAIL $name (worktree)"; ((fail++)); return; }
  else
    worktree wt "$r" "$c~1" || { echo "FAIL $name (worktree)"; ((fail++)); return; }
    codeonly "$r" "$c" "$wt" || { echo "FAIL $name (codeonly rebuild)"; ((fail++)); return; }
  fi
  local out rc ok=1 why="" loc
  out=$(cd "$wt" && $GAGE check HEAD~1..HEAD 2>&1); rc=$?
  # Proof the run read docs, so a crash or an empty run cannot pass a negative.
  grep -qE '^gage check: .*, [1-9][0-9]* docs$' <<<"$out" || { ok=0; why+=" no docs read"; }
  if [[ $expect == block ]]; then
    [[ $rc -eq 1 ]] || { ok=0; why+=" rc=$rc"; }
    local blk; blk=$(blocking "$out")
    for loc in "${locs[@]}"; do has_loc "$blk" "$loc" || { ok=0; why+=" not blocked: $loc"; }; done
  else
    [[ $rc -eq 0 ]] || { ok=0; why+=" rc=$rc"; }
    grep -qx 'This change adds no drift.' <<<"$out" || { ok=0; why+=" no all-clear line"; }
  fi
  for loc in "${nots[@]}"; do has_loc "$out" "$loc" && { ok=0; why+=" reported: $loc"; }; done
  if (( ok )); then echo "PASS $name"; ((pass++))
  else echo "FAIL $name:$why"; sed 's/^/    /' <<<"$out" | head -15; ((fail++)); fi
}

run P1 requests 6d6252aa9fc4bb38d7f68073b41092c31ddb146b direct block docs/api.rst:90
run P2 urllib3  d00d3052382de69382e21af8d10524e5aefadde8 direct block docs/index.rst:29 docs/index.rst:30
run P3 urllib3  6af53ac41757399607382bf10a92b288fdf4951d direct block docs/advanced-usage.rst:343 docs/advanced-usage.rst:346 \
  --not docs/advanced-usage.rst:350 --not docs/advanced-usage.rst:351
run P4 urllib3  111e609250bc7bf67b080b124298e0cf59efef9d codeonly block docs/advanced-usage.rst:218 \
  --not docs/advanced-usage.rst:215
run N1 requests 8e17600ef60de4faf632acb55d15cb3c178de9bb direct none
echo "$pass passed, $fail failed"
(( fail == 0 ))
