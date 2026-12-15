#!/usr/bin/env bash
# Django controls: .txt docs read through docs/conf.py's source_suffix, at pinned commits.
# Usage: django-controls.sh [gage command]   (default: this checkout's source; "gage" tests the installed release)
# No `set -e`: ((pass++)) returns 1 when pass is 0.
set -uo pipefail
source "$(dirname "$0")/corpora.sh"
GAGE=$(gage_cmd "${1:-}") || exit 2
POS=f72f420f17c1bf6aea4022ecdb9b5f53a46597cc   # "Removed DEFAULT_FILE_STORAGE and STATICFILES_STORAGE settings"
REV=5b0c26e7f6165433e212b27939e6e7940e0eb471   # the audited revision for (b)-(d)
# Docs-only commits that once dated names wrongly: match keys for (b), not checkout pins.
TRAPS=(f81e6e3a53ee36e3f730a71aa55a5744982dd016 c075d4c2c8cef3c9b28180c749d421c63544a9dd)
R=$(corpus django "$POS" "$REV" "${TRAPS[@]}") || exit 2
pass=0; fail=0
ok()  { echo "PASS $1"; ((pass++)); }
bad() { echo "FAIL $1: $2"; ((fail++)); }

# (a) POSITIVE. A code-only rebuild of $POS, which deleted get_storage_class() and fixed its docs in
# the same commit. Without the doc half, docs/ref/files/storage.txt still documents it: the
# .. function:: directive (28) and two ``get_storage_class`` literals (32, 34) must block; line 41
# sits in a .. deprecated:: body (a removal note) and must not block; deprecation.txt is history and
# must not appear.
worktree wt "$R" "$POS~1" || exit 2
codeonly "$R" "$POS" "$wt" || exit 2
out=$(cd "$wt" && $GAGE check HEAD~1..HEAD 2>&1); rc=$?
blk=$(blocking "$out")
miss=""
for l in 28 32 34; do has_loc "$blk" "docs/ref/files/storage.txt:$l" || miss+=" storage.txt:$l"; done
has_loc "$blk" docs/ref/files/storage.txt:41 && miss+=" (41 blocked: removal note)"
grep -q 'deprecation\.txt' <<<"$out" && miss+=" (deprecation.txt reported)"
if [[ $rc -eq 1 && -z $miss ]]; then ok "a positive get_storage_class"
else bad "a positive get_storage_class" "rc=$rc$miss"; sed 's/^/    /' <<<"$out" | head -12; fi

# One audit at $REV feeds (b), (c) and (d). Precondition: the .txt docs are read and some finding
# is dated, or every negative below passes vacuously; when it fails, (b)-(d) are not run.
worktree wt "$R" "$REV" || exit 2
audit=$(cd "$wt" && $GAGE audit --all 2>&1)
ndocs=$(sed -nE '1s/^gage audit: ([0-9]+) docs.*/\1/p' <<<"$audit")
dated=$(grep -cE 'left the code (as a literal )?in [0-9a-f]{7,}' <<<"$audit")
drifted=$(sed -n '/^Drifted/,/^$/p' <<<"$audit")
if (( ${ndocs:-0} >= 250 && dated > 0 )) && [[ -n $drifted ]]; then
  ok "precondition ($ndocs docs read, $dated dated findings)"

  # (b) HISTORY TRAP, negative: names that only ever lived in .txt docs must never read as having
  # left the code in a docs-only commit.
  trap_hits=0
  for t in "${TRAPS[@]}"; do (( trap_hits += $(grep -cE "left the code (as a literal )?in ${t:0:7}" <<<"$audit") )); done
  docs_only=0
  for sha in $(grep -oE 'left the code (as a literal )?in [0-9a-f]{7,}' <<<"$audit" | awk '{print $NF}' | sort -u); do
    [[ -z $(git -C "$R" show --format= --name-only "$sha" -- . ':!docs') ]] && ((docs_only++))
  done
  if (( trap_hits == 0 && docs_only == 0 )); then ok "b history trap"
  else bad "b history trap" "known-trap lines: $trap_hits; findings dated to docs-only commits: $docs_only"; fi

  # (c) DOC-LOCAL: sql.txt defines dictfetchall in its own code block, so its mentions are not drift.
  # `gage scope PATH` prints "<state>  <path>  <reason>"; the state must be read.
  sqlread=$(cd "$wt" && $GAGE scope docs/topics/db/sql.txt 2>&1)
  if grep -qE '^read +docs/topics/db/sql\.txt ' <<<"$sqlread" && ! grep -q 'dictfetchall' <<<"$drifted"; then ok "c doc-local dictfetchall"
  else bad "c doc-local dictfetchall" "scope: $(tail -1 <<<"$sqlread" | cut -c1-80); in Drifted: $(grep -c dictfetchall <<<"$drifted")"; fi

  # (d) HISTORY DOC: deprecation.txt is a timeline that cites removed APIs on purpose. A
  # whole-repository run leaves it out as a changelog.
  dep=$(cd "$wt" && $GAGE scope docs/internals/deprecation.txt 2>&1)
  if grep -q 'a whole-repository run leaves it out: built-in: a changelog' <<<"$dep" && ! grep -q 'deprecation\.txt' <<<"$audit"; then ok "d deprecation.txt as history"
  else bad "d deprecation.txt as history" "scope: $(tail -1 <<<"$dep" | cut -c1-100); audit lines: $(grep -c 'deprecation\.txt' <<<"$audit")"; fi
else
  bad "precondition" "${ndocs:-0} docs read, $dated dated findings, Drifted section $([[ -n $drifted ]] && echo present || echo missing); (b)-(d) not run"
fi
echo "$pass passed, $fail failed"
(( fail == 0 ))
