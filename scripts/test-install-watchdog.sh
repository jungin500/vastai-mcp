#!/bin/bash
# Installer tests (v1.10.1). Only --render and refusal paths run: no launchctl (a fake one on PATH
# fails the test if called), no vastai run, no network. Run: scripts/test-install-watchdog.sh
set -uo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
T="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/wd-install-test.XXXXXX")" && pwd -P)"
trap 'rm -rf "${T:?}"' EXIT
fails=0
check() { if [ "$2" = 0 ]; then echo "PASS $1"; else echo "FAIL $1"; fails=$((fails+1)); fi; }
mkdir -p "$T/bin" "$T/guard"
printf '#!/bin/sh\necho fake\n' > "$T/bin/vastai"; chmod +x "$T/bin/vastai"
printf '#!/bin/sh\necho "launchctl CALLED" >> "%s/launchctl.called"; exit 1\n' "$T" > "$T/guard/launchctl"; chmod +x "$T/guard/launchctl"
WEIRD="$T/p/a&b#c<d e"
mkdir -p "$WEIRD/scripts/launchd" "$WEIRD/mcp-server/.venv/bin"
cp "$SRC/scripts/install-watchdog.sh" "$WEIRD/scripts/"
cp "$SRC/scripts/launchd/"* "$WEIRD/scripts/launchd/"
ln -s "$SRC/mcp-server/.venv/bin/python" "$WEIRD/mcp-server/.venv/bin/python"
G="$T/guard"
PY="$SRC/mcp-server/.venv/bin/python"
get() { "$PY" -c 'import plistlib,sys,json; p=plistlib.load(open(sys.argv[1],"rb")); print(eval(sys.argv[2]))' "$@"; }

# 1: renders with exact paths and PATH
PATH="$G:$T/bin:/usr/bin:/bin" bash "$WEIRD/scripts/install-watchdog.sh" --render "$T/out.plist" >/dev/null 2>&1
check "F7 render succeeds for a repo path with & # < and space" $?
plutil -lint "$T/out.plist" >/dev/null 2>&1; check "F7 rendered plist lints" $?
[ "$(get "$T/out.plist" 'p["ProgramArguments"][2]')" = "$WEIRD/mcp-server/watchdog.py" ]; check "F7 ProgramArguments path exact (not mangled)" $?
[ "$(get "$T/out.plist" 'p["WorkingDirectory"]')" = "$WEIRD" ]; check "F7 WorkingDirectory exact" $?
P="$(get "$T/out.plist" 'p["EnvironmentVariables"]["PATH"]')"
[ "$P" = "$T/bin:/usr/bin:/bin:/usr/sbin:/sbin" ]; check "F1 EnvironmentVariables PATH = vastai dir + system dirs" $?
env -i PATH="$P" /bin/sh -c 'command -v vastai' >/dev/null; check "F1 probe: env -i with the plist PATH finds vastai" $?
env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin /bin/sh -c 'command -v vastai' >/dev/null; [ $? != 0 ]; check "F1 control: launchd's bare PATH does not find it" $?
# 2: refuses without vastai
out="$(PATH="$G:/usr/bin:/bin" bash "$WEIRD/scripts/install-watchdog.sh" --render "$T/no.plist" 2>&1)"; rc=$?
[ $rc != 0 ] && [ ! -e "$T/no.plist" ] && grep -q "vastai not found" <<<"$out"; check "F1 refuses to install without vastai" $?
# 3: refuses a repo directly in HOME's top level
out="$(HOME="$T/p" PATH="$G:$T/bin:/usr/bin:/bin" bash "$WEIRD/scripts/install-watchdog.sh" --render "$T/h.plist" 2>&1)"; rc=$?
[ $rc != 0 ] && [ ! -e "$T/h.plist" ] && grep -q "HOME's top level" <<<"$out"; check "F7 refuses a repo directly under HOME" $?
# 4: a broken template fails the lint before any bootout
printf 'not a plist' > "$WEIRD/scripts/launchd/dev.dailylime.vastai-watchdog.plist"
HOME="$T/home" PATH="$G:$T/bin:/usr/bin:/bin" bash "$WEIRD/scripts/install-watchdog.sh" >/dev/null 2>&1; rc=$?
[ $rc != 0 ] && [ ! -e "$T/launchctl.called" ] && [ ! -e "$T/home/Library/LaunchAgents/dev.dailylime.vastai-watchdog.plist" ]
check "F7 bad template: fails before bootout, nothing installed" $?
[ ! -e "$T/launchctl.called" ]; check "launchctl never called" $?
echo; [ $fails = 0 ] && echo "ALL PASS" || echo "$fails FAILED"
exit $fails
