#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "$(uname -s)" != Darwin ]]; then printf 'launchd requires macOS.\n' >&2; exit 1; fi
shorts_agent="local.shorts-autopilot"
shorts_plist="$HOME/Library/LaunchAgents/$shorts_agent.plist"
case "${1:-print}" in
install)
  mkdir -p "$(dirname "$shorts_plist")"
  "$PWD/.venv/bin/python" - "$shorts_plist" "$PWD" "$shorts_agent" <<'PY'
import os
import plistlib
import sys
from pathlib import Path
plist, root, agent = sys.argv[1:]
logs = Path(root) / "storage"
logs.mkdir(exist_ok=True)
configuration = {
    "Label": agent,
    "ProgramArguments": [str(Path(root) / "scripts/start.sh")],
    "WorkingDirectory": root,
    "EnvironmentVariables": {"PATH": os.environ["PATH"]},
    "RunAtLoad": True,
    "StandardOutPath": str(logs / "launchd.log"),
    "StandardErrorPath": str(logs / "launchd-error.log"),
}
with open(plist, "wb") as output:
    plistlib.dump(configuration, output)
PY
  launchctl bootstrap "gui/$(id -u)" "$shorts_plist"
  ;;
remove) launchctl bootout "gui/$(id -u)/$shorts_agent"; rm -f "$shorts_plist" ;;
print) launchctl print "gui/$(id -u)/$shorts_agent" ;;
*) printf 'Usage: %s install|remove|print\n' "$0" >&2; exit 1 ;;
esac
