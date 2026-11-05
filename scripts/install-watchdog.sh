#!/bin/bash
# Install (or --uninstall) the Mac-side watchdog launchd user agent. Idempotent.
# --render <out> writes the plist to <out> and stops (no launchctl): used by the tests.
# The plist is rendered by scripts/launchd/render_plist.py (plistlib: exact paths, XML-escaped),
# with EnvironmentVariables PATH holding the directory of `command -v vastai` (launchd's own PATH
# has no ~/.local/bin). It is linted in a temp file BEFORE the running job is booted out.
set -euo pipefail
LABEL=dev.dailylime.vastai-watchdog
REPO="$(cd "$(dirname "$0")/.." && pwd)"
[ "$REPO" != "$HOME" ] || { echo "repo resolves to HOME, stopping" >&2; exit 1; }
[ "$(dirname "$REPO")" != "$HOME" ] || { echo "repo $REPO sits directly in HOME's top level, refusing" >&2; exit 1; }
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$DEST"; echo "uninstalled $LABEL"; exit 0
fi
PY="$REPO/mcp-server/.venv/bin/python"
[ -x "$PY" ] || { echo "missing $PY" >&2; exit 1; }
VASTAI="$(command -v vastai || true)"
[ -n "$VASTAI" ] && [ -x "$VASTAI" ] || { echo "vastai not found on PATH; install it first, refusing to install" >&2; exit 1; }
VDIR="$(cd "$(dirname "$VASTAI")" && pwd)"
case "$VDIR" in *:*) echo "vastai dir $VDIR contains ':', cannot go into PATH" >&2; exit 1;; esac
TMP="$(mktemp "${TMPDIR:-/tmp}/vastai-watchdog.XXXXXX")"
trap 'rm -f "${TMP:?}"' EXIT
"$PY" -B "$REPO/scripts/launchd/render_plist.py" "$REPO/scripts/launchd/$LABEL.plist" "$REPO" "$VDIR" "$TMP"
plutil -lint "$TMP" >/dev/null
if [ "${1:-}" = "--render" ]; then
  cp "$TMP" "${2:?--render needs an output path}"; echo "rendered $2"; exit 0
fi
mkdir -p "$HOME/Library/LaunchAgents" "$REPO/state"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
cp "$TMP" "$DEST"
launchctl bootstrap "$DOMAIN" "$DEST"
echo "installed $LABEL -> $DEST (every 600 s, PATH has $VDIR)"
