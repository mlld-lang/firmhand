#!/bin/sh
# Only live execute can pin @mlld/run outside the installed agent's project root.
set -eu
# No provider credentials in helpers, discovery, replay, or the launcher interpreter.
unset openai anthropic key MLLD_FIRMHAND_ROOT
openai=${OPENAI_API_KEY-}
anthropic=${ANTHROPIC_API_KEY-}
unset OPENAI_API_KEY ANTHROPIC_API_KEY

# Private owner protocol. Never probe an unrelated inherited descriptor on an ordinary launch.
refuse() { echo 'Missing authorized project root. Use firmhand -p for a project policy session.' >&2; exit 1; }
if [ -n "${FIRMHAND_PROJECT_FD:-}" ]; then
    [ "$FIRMHAND_PROJECT_FD" = 3 ] || refuse
    IFS= read -r MLLD_FIRMHAND_ROOT <&3 || refuse
    exec 3<&-
    unset FIRMHAND_PROJECT_FD
    [ -n "$MLLD_FIRMHAND_ROOT" ] || refuse
fi
agent=$(CDPATH='' cd -P "$(dirname "$0")" && pwd -P)
bin=${FIRMHAND_MLLD_BIN:-mlld}
workspace=$(pwd -P)

# A nearer project (even a broken link) supersedes the enclosing one. A stale grant cannot
# downgrade to an ungoverned launch if the project disappears.
dir=$workspace
while [ "$dir" != / ] && [ ! -e "$dir/mlld-config.json" ] && [ ! -L "$dir/mlld-config.json" ]; do
    dir=$(dirname "$dir")
done
if [ -n "${MLLD_FIRMHAND_ROOT:-}" ]; then
    [ "$MLLD_FIRMHAND_ROOT" = "$dir" ] && [ -f "$dir/mlld-config.json" ] && [ ! -L "$dir/mlld-config.json" ] || refuse
    [ "${MLLD_BOX:-on}" = on ] || refuse
    command -v node >/dev/null 2>&1 || refuse
    export MLLD_FIRMHAND_ROOT FIRMHAND_MLLD_BIN="$bin"
    prepare() {
        planned=$(printf '%s\n' "$launch" | "$bin" --no-checkpoint "$agent/project-request.mld")
        printf '%s\n' "$planned" | node "$agent/project-host.mjs" start "$sid" "$history" "$mode" "$credential"
    }
    callback() {
        case $frame in
            *'"host:call"'*) node "$agent/project-host.mjs" callback ;;
            *) "$bin" --no-checkpoint "$agent/session-store.mld" ;;
        esac
    }
else
    [ "$dir" = / ] && [ ! -e /mlld-config.json ] && [ ! -L /mlld-config.json ] || refuse
    prepare() { plan; }
    callback() { "$bin" --no-checkpoint "$agent/session-store.mld"; }
fi
connect() { live; }
. "$agent/session-host.sh"
