#!/bin/bash
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

echo "========== B站 + 贴吧 + ikuuu 自动签到 · 安装 =========="
echo ""

# 1. 检查 python3
if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 没找到 python3。请先安装 Python3："
  echo "  方式一（推荐）：App Store 搜 Xcode 命令行工具，或终端运行  xcode-select --install"
  echo "  方式二：到 https://www.python.org/downloads/ 下载安装"
  read -n 1 -s -r -p "按任意键退出..."
  exit 1
fi

# 2. 建虚拟环境 + 装依赖
echo "[1/4] 检查运行环境..."
if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
./.venv/bin/pip install --upgrade pip >/dev/null 2>&1 || true
./.venv/bin/pip install -i https://pypi.org/simple -r requirements.txt || ./.venv/bin/pip install -r requirements.txt

# 3. 目录、配置与 Cookie 模板
echo "[2/4] 准备目录与配置..."
mkdir -p logs
if [ ! -f config.json ] && [ -f config.sample.json ]; then
  cp config.sample.json config.json
  echo "  已生成 config.json（可按需开关任务或调整延迟参数）"
fi
if [ ! -f cookies.json ]; then
  cp cookies.sample.json cookies.json
  echo "  已生成 cookies.json（如果自动读取 Chrome 成功，这个文件可以不管）"
fi
[ -f cookies.json ] && chmod 600 cookies.json

# 4. 生成并加载 launchd 双 plist（主跑 07:00 + 开机自启；补跑 13:20 / 21:30）
echo "[3/4] 安装定时与开机自启（双 plist）..."
chmod +x run_checkin.sh
mkdir -p "$HOME/Library/LaunchAgents"

DAILY_PLIST="$HOME/Library/LaunchAgents/com.checkin.daily.plist"
cat > "$DAILY_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.checkin.daily</string>
  <key>ProgramArguments</key>
  <array>
    <string>$DIR/run_checkin.sh</string>
    <string>run</string>
    <string>--jitter</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key><integer>7</integer>
    <key>Minute</key><integer>0</integer>
  </dict>
  <key>StandardOutPath</key><string>$DIR/logs/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/launchd.err.log</string>
</dict>
</plist>
EOF
launchctl unload "$DAILY_PLIST" 2>/dev/null || true
launchctl load "$DAILY_PLIST"
echo "  已装入主跑：$DAILY_PLIST"

RETRY_PLIST="$HOME/Library/LaunchAgents/com.checkin.retry.plist"
cat > "$RETRY_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.checkin.retry</string>
  <key>ProgramArguments</key>
  <array>
    <string>$DIR/run_checkin.sh</string>
    <string>run</string>
    <string>--jitter</string>
    <string>--retry-only</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>StartCalendarInterval</key>
  <array>
    <dict>
      <key>Hour</key><integer>13</integer>
      <key>Minute</key><integer>20</integer>
    </dict>
    <dict>
      <key>Hour</key><integer>21</integer>
      <key>Minute</key><integer>30</integer>
    </dict>
  </array>
  <key>StandardOutPath</key><string>$DIR/logs/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/launchd.err.log</string>
</dict>
</plist>
EOF
launchctl unload "$RETRY_PLIST" 2>/dev/null || true
launchctl load "$RETRY_PLIST"
echo "  已装入补跑：$RETRY_PLIST"

# 5. 验证登录
echo "[4/4] 验证四项登录与前置状态（不签到）..."
./.venv/bin/python checkin.py check || true

echo ""
echo "========== 安装完成 =========="
echo "· 开机自动运行 + 每天 07:00 主跑；每天 13:20 和 21:30 自动补跑未完成项。"
echo "· 日志在 logs/ 目录，自动保留最近 3 天。"
echo "· 第一次可能会弹“访问钥匙串”，点【始终允许】，程序即可自动读 Chrome 登录态。"
read -n 1 -s -r -p "按任意键关闭..."
