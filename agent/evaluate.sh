#!/bin/sh
# The trusted local owner selects a session, never a script, project root or grant from the caller.
set -eu
case $#:${2-} in
    1:) format=text ;;
    2:--json) format=json ;;
    *) echo 'Usage: evaluate.sh SESSION_ID [--json]' >&2; exit 2 ;;
esac
fail() { echo 'Session unavailable' >&2; exit 1; }
case $1 in -*|*[!0-9a-f-]*|'') fail ;; esac
agent=$(CDPATH='' cd -P "$(dirname "$0")" && pwd -P)
bin=${FIRMHAND_MLLD_BIN:-mlld}
sessions=${FIRMHAND_HOME:-"$HOME/.firmhand"}/sessions
dir=$sessions/$1
for path in "$sessions" "$dir" "$dir/.state"; do
    [ -d "$path" ] && [ -O "$path" ] && [ ! -L "$path" ] || fail
done
for path in "$dir/session.json" "$dir/.state/meta.json" "$dir/mlld-config.json"; do
    [ -f "$path" ] && [ -O "$path" ] && [ ! -L "$path" ] || fail
done
export MLLD_FIRMHAND_SESSION="$dir"
cd "$agent"
# Keep host diagnostics and the private SDK envelope out of the report, even on a malformed session.
request=$("$bin" --no-checkpoint "$agent/evaluate.mld" --session "$1" 2>/dev/null) || fail
reply=$(printf '%s\n' "$request" | "$bin" serve live --stdio 2>/dev/null | tail -n 1)
printf '%s\n' "$reply" | "$bin" --no-checkpoint "$agent/evaluate.mld" --render "$format" 2>/dev/null || fail
