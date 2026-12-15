# Sourced by the backtest gates. Keeps full clones of the public corpora in one cache and hands out
# throwaway worktrees at pinned commits; nothing is ever written to a clone's branches.
#   GAGE_BACKTEST_CACHE  where the clones live (default: ${XDG_CACHE_HOME:-~/.cache}/gage-backtest)
# Clones are full, never shallow or blobless: the removal walk reads every patch in history, and a
# blobless clone would fetch each blob on demand.
# Sets the EXIT trap; a sourcing script that needs its own must call _cleanup from it.

(( BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 403 )) || { echo "the backtest gates need bash 4.3 or later" >&2; exit 2; }

BACKTEST_CACHE=${GAGE_BACKTEST_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/gage-backtest}
declare -A CORPUS_URL=(
  [requests]=https://github.com/psf/requests.git
  [urllib3]=https://github.com/urllib3/urllib3.git
  [django]=https://github.com/django/django.git
  [tempo]=https://github.com/grafana/tempo.git
  [vite]=https://github.com/vitejs/vite.git
  [weblate]=https://github.com/WeblateOrg/weblate.git
  [zulip]=https://github.com/zulip/zulip.git
)
_WORKTREES=()

# corpus NAME SHA...: prints the clone's path, cloning it on first use and fetching when a pinned
# commit is missing. Every SHA must be a full 40-hex hash, so a branch name cannot pass as a pin.
corpus() {
  local name=$1; shift
  local dir="$BACKTEST_CACHE/$name" url=${CORPUS_URL[$name]:-} sha
  [[ -n $url ]] || { echo "unknown corpus: $name" >&2; return 2; }
  for sha in "$@"; do
    [[ $sha =~ ^[0-9a-f]{40}$ ]] || { echo "$name: pin $sha is not a full commit hash" >&2; return 2; }
  done
  if [[ ! -d $dir/.git ]]; then
    mkdir -p "$BACKTEST_CACHE" && git clone -q "$url" "$dir" >&2 || return 2
  fi
  git -C "$dir" worktree prune  # entries left by a killed run
  for sha in "$@"; do
    git -C "$dir" cat-file -e "$sha^{commit}" 2>/dev/null && continue
    git -C "$dir" fetch -q origin >&2
    git -C "$dir" cat-file -e "$sha^{commit}" 2>/dev/null || { echo "$name: commit $sha not found upstream" >&2; return 2; }
  done
  echo "$dir"
}

# worktree VAR CLONE REV: sets VAR to a detached worktree at REV, removed when the script exits.
# Sets a variable instead of printing, because a $(...) subshell would lose the cleanup record.
worktree() {
  local -n _out=$1
  _out=$(mktemp -d "${TMPDIR:-/tmp}/gage-backtest-XXXX")
  _WORKTREES+=("$2|$_out")
  git -C "$2" worktree add -q --detach "$_out" "$3" >&2 || { echo "worktree at $3 failed" >&2; return 2; }
}

# codeonly CLONE SHA WT: commits SHA's change in WT (a worktree at SHA~1) without its doc half, so
# the docs SHA fixed are stale again. Fails when nothing outside the docs changed, since
# HEAD~1..HEAD would then name some other commit.
codeonly() {
  local patch
  patch=$(git -C "$1" diff --binary "$2~1" "$2" -- . ':!docs' ':!README*' ':!CHANGELOG*' ':!HISTORY*')
  [[ -n $patch ]] || { echo "codeonly: $2 changes nothing outside the docs" >&2; return 2; }
  git -C "$3" apply --index <<<"$patch" || return 2
  git -C "$3" -c user.name=backtest -c user.email=backtest@localhost -c commit.gpgsign=false \
    -c core.hooksPath=/dev/null commit -q --no-verify -m codeonly || return 2
}

# gage_cmd [CMD]: CMD with every word that names an existing relative file made absolute, because the
# gates run it from inside a corpus worktree; with no CMD, this checkout's source, so a gate never
# passes on the installed release by default. Says on stderr which build it is. Paths holding spaces
# are not supported.
gage_cmd() {
  local w out=() version src
  src="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/src/gage/gage.py"
  for w in ${1:-python3 $src}; do
    if [[ $w != /* && $w != -* && -e $w ]]; then w="$(cd "$(dirname "$w")" && pwd)/$(basename "$w")"; fi
    out+=("$w")
  done
  version=$("${out[@]}" --version 2>&1) || { echo "cannot run ${out[*]}: $version" >&2; return 2; }
  echo "testing $version: ${out[*]}" >&2
  echo "${out[*]}"
}

# blocking OUTPUT: the Blocking section of `gage check` text output.
blocking() { sed -n '/^Blocking/,/^$/p' <<<"$1"; }

# has_loc TEXT DOC:LINE: whether TEXT lists DOC:LINE as a finding. Gage prints findings as
# "  doc:line  `name`  reason", so the location is bounded by a space on each side.
has_loc() { grep -qE "(^| )${2//./\\.} " <<<"$1"; }

_cleanup() {
  local e
  for e in "${_WORKTREES[@]}"; do
    git -C "${e%%|*}" worktree remove --force "${e#*|}" 2>/dev/null || rm -rf "${e#*|}"
  done
}
trap _cleanup EXIT
trap 'exit 130' INT TERM
