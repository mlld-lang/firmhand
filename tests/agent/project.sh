#!/bin/sh
# Disposable, credential-free owner. Never source code from the workspace or a session.
set -eu
agent=$(CDPATH='' cd -P "$(dirname "$0")" && pwd -P)
PATH=$agent/host-bin
export PATH
for name in python python3 firmhand; do
    if command -v "$name" >/dev/null; then exit 1; fi
done
bin=${FIRMHAND_MLLD_BIN:?}
workspace=$(pwd -P)
IFS= read -r MLLD_FIRMHAND_ROOT < "$agent/grant" || { echo 'Missing authorized project root' >&2; exit 1; }
export MLLD_FIRMHAND_ROOT
root=$workspace
while [ "$root" != / ] && [ ! -e "$root/mlld-config.json" ] && [ ! -L "$root/mlld-config.json" ]; do
    root=$(dirname "$root")
done
if [ "$root" != "$MLLD_FIRMHAND_ROOT" ] || [ ! -f "$root/mlld-config.json" ] || [ -L "$root/mlld-config.json" ]; then
    echo 'Missing authorized project root' >&2; exit 1
fi
prepare() {
    [ "$credential" = none ] || exit 1
    planned=$(printf '%s\n' "$launch" | "$bin" --no-checkpoint "$agent/project-request.mld")
    printf '%s\n' "$planned" | node "$agent/project-host.mjs" start "$sid" "$history" "$mode"
}
callback() {
    case $frame in
        *'"host:call"'*) node "$agent/project-host.mjs" callback ;;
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
