#!/usr/bin/env bash
# Two Gage builds must give byte-identical `audit --all --json --unknown` output, every dated sha
# included. Guards any change to the removal walk (chunking, ordering, rename handling).
# Usage: walk-equivalence.sh "<gage A>" "<gage B>" [corpus ...]
#   corpora default to: synthetic tempo vite django urllib3, at the pins below.
#   "synthetic" is rebuilt by walk-synth.sh on every run and must also match its known dates.
# Also: walk-equivalence.sh --selfcheck "python3 <src>/gage/gage.py"
#   runs the synthetic repo against the two mutants in mutants.py; each must be reported as
#   differing or misdating (never merely crashing), and A must pass against itself.
# No `set -e`: helpers return 1 to mean a failed comparison.
set -uo pipefail
D=$(cd "$(dirname "$0")" && pwd)
usage() { sed -n '2,9p' "$0" >&2; exit 2; }
[[ ${1:-} == --selfcheck && $# -eq 2 ]] || [[ ${1:-} != --selfcheck && $# -ge 2 ]] || usage
source "$D/corpora.sh"
declare -A PIN=(
  [tempo]=c1eec901814da88c2d706d0b943450a658b517b9
  [vite]=7ef42b169dafe5a7cf776f4295c7cf3d430fd3e4
  [django]=5b0c26e7f6165433e212b27939e6e7940e0eb471
  [urllib3]=90afd7d87cb348c16094cc24493971324be928a0
)
OUT=$(mktemp -d "${TMPDIR:-/tmp}/gage-walk-equivalence-XXXX")

audit() {  # audit <cmd> <dir> <outfile>; prints wall seconds, returns gage's exit code
  local s rc; s=$EPOCHREALTIME
  (cd "$2" && eval "$1" audit --all --json --unknown) > "$3" 2> "$3.err"; rc=$?
  LC_NUMERIC=C awk -v a="$s" -v b="$EPOCHREALTIME" 'BEGIN { printf "%.1f", b - a }'
  return $rc
}

# one <A> <B> <corpus>: returns 0 on a pass. Sets KIND to pass, setup, crash, differs, misdates or
# nodates, so the self-check can tell a mutant caught from a mutant that merely crashed.
KIND=""
one() {
  local A=$1 Bc=$2 r=$3 dir clone
  if [[ $r == synthetic ]]; then
    dir="$OUT/synthetic"
    "$D/walk-synth.sh" "$dir" 2>/dev/null || { KIND=setup; echo "FAIL $r: walk-synth.sh failed"; return 1; }
    [[ $(grep -c . "$dir.expected" 2>/dev/null) -eq 4 ]] || { KIND=setup; echo "FAIL $r: expected dates missing"; return 1; }
  else
    clone=$(corpus "$r" "${PIN[$r]}") || { KIND=setup; echo "FAIL $r (corpus)"; return 1; }
    worktree dir "$clone" "${PIN[$r]}" || { KIND=setup; echo "FAIL $r (worktree)"; return 1; }
  fi
  local ta tb ra rb why=""
  ta=$(audit "$A" "$dir" "$OUT/$r.a.json"); ra=$?
  tb=$(audit "$Bc" "$dir" "$OUT/$r.b.json"); rb=$?
  KIND=pass
  if (( ra != 0 || rb != 0 )); then
    KIND=crash
    (( ra != 0 )) && why+=" A exit $ra: $(tail -1 "$OUT/$r.a.json.err")"
    (( rb != 0 )) && why+=" B exit $rb: $(tail -1 "$OUT/$r.b.json.err")"
  elif ! cmp -s "$OUT/$r.a.json" "$OUT/$r.b.json"; then
    KIND=differs
    why=" output differs: $(diff <(python3 -m json.tool "$OUT/$r.a.json") <(python3 -m json.tool "$OUT/$r.b.json") | grep -c '^[<>]') lines"
  fi
  # A must date something, or two builds that both lost the walk would agree. On the synthetic repo,
  # A must also match the known dates, so two builds wrong the same way fail too.
  if [[ $KIND == pass ]]; then
    local check
    check=$(python3 - "$OUT/$r.a.json" "$r" "$dir.expected" <<'EOF'
import json, sys
f = json.load(open(sys.argv[1]))["findings"]
dated = sum(1 for x in f if x.get("commit"))
if sys.argv[2] == "synthetic":
    by = {x["text"]: x for x in f}
    bad = [w for w, s in (l.split() for l in open(sys.argv[3])) if not (by.get(w, {}).get("commit") or "").startswith(s)]
    nv = by.get("never_word", {})
    if nv.get("commit") or nv.get("kind") != "unknown-name":
        bad.append("never_word")
    if bad:
        print("misdates", " ".join(bad)); sys.exit()
print("dated", dated)
EOF
) || check="crash expected-date check failed"
    case $check in
      "dated 0") KIND=nodates; why=" A dated no finding" ;;
      dated*) why=" ($check)" ;;
      misdates*) KIND=misdates; why=" A ${check}" ;;
      *) KIND=crash; why=" $check" ;;
    esac
  fi
  printf '%-4s %-10s A %6ss  B %6ss %s\n' "$([[ $KIND == pass ]] && echo PASS || echo FAIL)" "$r" "$ta" "$tb" "$why"
  if [[ $KIND == differs && $r != synthetic ]]; then
    diff <(python3 -m json.tool "$OUT/$r.a.json") <(python3 -m json.tool "$OUT/$r.b.json") | head -8 | sed 's/^/     /'
  fi
  [[ $KIND == pass ]]
}

if [[ $1 == --selfcheck ]]; then
  A=$(gage_cmd "$2") || exit 2; src=""
  for w in $A; do [[ $w == */gage.py ]] && src=${w%/gage.py}; done
  [[ -f $src/gage.py ]] || { echo "selfcheck needs A as 'python3 <src>/gage/gage.py'" >&2; exit 2; }
  bad=0
  one "$A" "$A" synthetic >/dev/null || { echo "SELFCHECK FAIL: A against itself: $KIND"; bad=1; }
  for m in oldest norenames; do
    one "$A" "python3 $(printf %q "$D/mutants.py") $m $(printf %q "$src")" synthetic >/dev/null
    case $KIND in
      differs|misdates) echo "selfcheck ok: mutant '$m' caught ($KIND)" ;;
      pass) echo "SELFCHECK FAIL: mutant '$m' passed the gate"; bad=1 ;;
      *) echo "SELFCHECK FAIL: mutant '$m' did not run cleanly ($KIND)"; bad=1 ;;
    esac
  done
  (( bad == 0 )) && echo "SELFCHECK PASS" || echo "SELFCHECK FAIL"
  rm -rf "$OUT"; exit $bad
fi

A=$(gage_cmd "$1") || exit 2; Bc=$(gage_cmd "$2") || exit 2; shift 2
corpora=("$@"); (( ${#corpora[@]} )) || corpora=(synthetic tempo vite django urllib3)
for r in "${corpora[@]}"; do
  [[ $r == synthetic || -n ${PIN[$r]:-} ]] || { echo "unknown corpus $r; known: synthetic ${!PIN[*]}" >&2; exit 2; }
done
fail=0
echo "A runs first, so its timing includes any cold-cache cost."
for r in "${corpora[@]}"; do one "$A" "$Bc" "$r" || fail=1; done
echo "outputs kept in $OUT"
(( fail == 0 )) && echo "GATE PASS" || echo "GATE FAIL"
exit $fail
