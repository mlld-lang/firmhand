#!/bin/sh
# Disposable, credential-free owner. Never source code from the workspace or a session.
set -eu
agent=$(CDPATH='' cd -P "$(dirname "$0")" && pwd -P)
PATH=$agent/host-bin
export PATH
for name in python python3 firmhand; do
    if command -v "$name" >/dev/null; then exit 1; fi
done
# Standard handoffs run the shipped launcher with a fresh grant, not a patched copy.
if [ "${TEST_COMMANDS:-}${QUESTION_BRIDGE:-}${TEST_DIAGNOSTICS:-}" = '' ]; then
    [ -f "$agent/grant" ] || { echo 'Missing authorized project root' >&2; exit 1; }
    export FIRMHAND_PROJECT_FD=3
    exec /bin/sh "$agent/direct.sh" "$@" 3< "$agent/grant"
fi

# Only the no-key interaction, diagnostic and question fixtures supply extra capabilities.
bin=${FIRMHAND_MLLD_BIN:?}
workspace=$(pwd -P)
IFS= read -r MLLD_FIRMHAND_ROOT < "$agent/grant" || { echo 'Missing authorized project root' >&2; exit 1; }
export MLLD_FIRMHAND_ROOT
prepare() {
    [ "$credential" = none ] || exit 1
    planned=$(printf '%s\n' "$launch" | "$bin" --no-checkpoint "$agent/project-request.mld")
    printf '%s\n' "$planned" | node "$agent/controlled-host.mjs" start "$sid" "$history" "$mode" "$credential"
}
callback() {
    case $frame in
        *'"host:call"'*) node "$agent/controlled-host.mjs" callback ;;
        *) "$bin" --no-checkpoint "$agent/session-store.mld" ;;
    esac
}
connect() {
    if [ "${QUESTION_BRIDGE:-}" = yes ]; then
        # The question tests own the live pipes; there is no local interpreter to wait for.
        pid=
        exec 4>&1 5<&0
    else
        live
    fi
}
. "$agent/session-host.sh"
