#!/bin/bash
# Install (or --uninstall) the Mac-side watchdog launchd user agent. Idempotent.
# The template's __REPO__ is replaced with this repo's absolute path.
set -euo pipefail
LABEL=dev.dailylime.vastai-watchdog
REPO="$(cd "$(dirname "$0")/.." && pwd)"
[ "$REPO" != "$HOME" ] || { echo "repo resolves to HOME, stopping" >&2; exit 1; }
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
if [ "${1:-}" = "--uninstall" ]; then
  rm -f "$DEST"; echo "uninstalled $LABEL"; exit 0
fi
[ -x "$REPO/mcp-server/.venv/bin/python" ] || { echo "missing $REPO/mcp-server/.venv/bin/python" >&2; exit 1; }
mkdir -p "$HOME/Library/LaunchAgents" "$REPO/state"
sed "s#__REPO__#$REPO#g" "$REPO/scripts/launchd/$LABEL.plist" > "$DEST"
plutil -lint "$DEST" >/dev/null
launchctl bootstrap "$DOMAIN" "$DEST"
echo "installed $LABEL -> $DEST (every 600 s)"
