#!/usr/bin/env bash
# Interactive host recovery only. Keep device codes away from pipes and logs.
set -euo pipefail
umask 077
if (( $# != 0 )) || [[ ! -t 0 || ! -t 1 || ! -t 2 ]]; then
    echo "Run without arguments in a private interactive terminal." >&2
    exit 2
fi
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
binary="$root/target/release/alpha-lab"
if [[ ! -x "$binary" ]] || ! command -v codex >/dev/null; then
    echo "The release build and the official Codex CLI must both be installed." >&2
    exit 1
fi

# A fresh profile prevents device login from replacing the current CLI session.
unset OPENAI_API_KEY CODEX_API_KEY CODEX_ACCESS_TOKEN
CODEX_HOME="$(mktemp -d "${HOME:?}/.alphalab-codex.XXXXXXXX")"
export CODEX_HOME
cd -- "$CODEX_HOME"
codex login --device-auth
printf 'Reuse this profile in the AlphaLab terminal with: export CODEX_HOME=%q\n' "$CODEX_HOME" >&2
cd -- "$root"
exec "$binary" codex-usage
