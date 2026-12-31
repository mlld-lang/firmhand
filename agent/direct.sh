#!/bin/sh
# Only live execute can pin @mlld/run outside the installed agent's project root.
set -eu
# No provider credentials in helpers, discovery, replay, or the launcher interpreter.
unset openai anthropic key
openai=${OPENAI_API_KEY-}
anthropic=${ANTHROPIC_API_KEY-}
unset OPENAI_API_KEY ANTHROPIC_API_KEY
agent=$(CDPATH='' cd -P "$(dirname "$0")" && pwd -P)
bin=${FIRMHAND_MLLD_BIN:-mlld}
workspace=$(pwd -P)

# A workspace binding does not perform Firmhand's project session preflight check.
dir=$workspace
while :; do
    if [ -e "$dir/mlld-config.json" ] || [ -L "$dir/mlld-config.json" ]; then
        echo 'Use firmhand -p for workspaces with an mlld project policy session.' >&2
        exit 1
    fi
    [ "$dir" != / ] || break
    dir=$(dirname "$dir")
done

prepare() { plan; }
callback() { "$bin" --no-checkpoint "$agent/session-store.mld"; }
connect() { live; }
. "$agent/session-host.sh"
