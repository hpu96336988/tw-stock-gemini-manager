#!/usr/bin/env bash
# macOS launchd 排程設定腳本（含 16:30 定時 + 登入補跑）
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PYTHON_BIN="${PROJECT_DIR}/.venv/bin/python"
if [ ! -x "$PYTHON_BIN" ]; then
  PYTHON_BIN="$(command -v python3)"
fi

LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
mkdir -p "$LAUNCH_AGENTS_DIR" "${PROJECT_DIR}/logs"

DAILY_PLIST="${LAUNCH_AGENTS_DIR}/com.twstock.gemini.daily.plist"
cat > "$DAILY_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.twstock.gemini.daily</string>
  <key>WorkingDirectory</key><string>${PROJECT_DIR}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${PROJECT_DIR}/run_daily.py</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>16</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>16</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>16</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>16</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>16</integer><key>Minute</key><integer>30</integer></dict>
  </array>
  <key>StandardOutPath</key><string>${PROJECT_DIR}/logs/launchd_daily.out.log</string>
  <key>StandardErrorPath</key><string>${PROJECT_DIR}/logs/launchd_daily.err.log</string>
</dict>
</plist>
EOF

WEEKLY_PLIST="${LAUNCH_AGENTS_DIR}/com.twstock.gemini.weekly.plist"
cat > "$WEEKLY_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.twstock.gemini.weekly</string>
  <key>WorkingDirectory</key><string>${PROJECT_DIR}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${PROJECT_DIR}/run_weekly.py</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict><key>Weekday</key><integer>6</integer><key>Hour</key><integer>10</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>${PROJECT_DIR}/logs/launchd_weekly.out.log</string>
  <key>StandardErrorPath</key><string>${PROJECT_DIR}/logs/launchd_weekly.err.log</string>
</dict>
</plist>
EOF

launchctl unload "$DAILY_PLIST" 2>/dev/null || true
launchctl load "$DAILY_PLIST"
launchctl unload "$WEEKLY_PLIST" 2>/dev/null || true
launchctl load "$WEEKLY_PLIST"
echo "macOS launchd 排程已安裝完成。"
