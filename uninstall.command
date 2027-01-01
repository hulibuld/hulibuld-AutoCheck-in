#!/bin/bash
DAILY_PLIST="$HOME/Library/LaunchAgents/com.checkin.daily.plist"
RETRY_PLIST="$HOME/Library/LaunchAgents/com.checkin.retry.plist"

launchctl unload "$DAILY_PLIST" 2>/dev/null || true
launchctl unload "$RETRY_PLIST" 2>/dev/null || true
rm -f "$DAILY_PLIST" "$RETRY_PLIST"

echo "已移除开机自启与定时补跑（com.checkin.daily / com.checkin.retry）。"
echo "程序文件还在当前文件夹，可自行删除。"
read -n 1 -s -r -p "按任意键关闭..."
