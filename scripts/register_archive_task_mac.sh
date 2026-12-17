#!/bin/sh
# Archives TSM's AppData.lua every 30 minutes on macOS using launchd.
# Run once from the repo folder:   sh scripts/register_archive_task_mac.sh
# Remove later:   launchctl unload ~/Library/LaunchAgents/com.tsmadvisor.archive.plist && rm ~/Library/LaunchAgents/com.tsmadvisor.archive.plist
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PYTHON:-$(command -v python3)}"
PLIST="$HOME/Library/LaunchAgents/com.tsmadvisor.archive.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$REPO/data"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.tsmadvisor.archive</string>
  <key>ProgramArguments</key><array>
    <string>$PY</string><string>-m</string><string>tsmadv</string><string>archive</string><string>--quiet</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>StartInterval</key><integer>1800</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key><string>$REPO/data/archive.log</string>
</dict></plist>
PL
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
echo "Scheduled: $PY -m tsmadv archive --quiet every 30 min (in $REPO)"
