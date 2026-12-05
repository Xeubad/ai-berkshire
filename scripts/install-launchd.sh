#!/bin/bash
# 安装/卸载用户级 LaunchAgent（macOS）：
#   com.fundspace.daily   每天 21:00 生成当日简报 -> local/briefings/
#   com.fundspace.patrol  每 30 分钟触发；脚本内判断工作日 09:30–15:00，
#                         仅异常时写 local/alerts/，无异常不留文件
#
# 用法：
#   bash scripts/install-launchd.sh              # 安装并加载
#   bash scripts/install-launchd.sh --uninstall  # 卸载
#   bash scripts/install-launchd.sh --print      # 只打印将写入的 plist
#
# 注意：launchd 环境精简，plist 使用安装时的 python3 绝对路径；
# Python 升级/迁移后重新执行本脚本即可。不做任何网络推送。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UID_NUM="$(id -u)"
AGENT_DIR="$HOME/Library/LaunchAgents"
PYTHON="$(command -v python3 || true)"
MODE="install"

case "${1:-}" in
  --uninstall) MODE="uninstall" ;;
  --print)     MODE="print" ;;
  "" )         MODE="install" ;;
  -h|--help)   sed -n '2,14p' "$0"; exit 0 ;;
  *) echo "未知参数：$1（支持 --uninstall / --print / -h）" >&2; exit 2 ;;
esac

if [ "$MODE" != "uninstall" ]; then
  [ -n "$PYTHON" ] || { echo "未找到 python3，请先安装/配置 PATH" >&2; exit 2; }
  PYTHON="$(cd "$(dirname "$PYTHON")" && pwd)/$(basename "$PYTHON")"
  mkdir -p "$REPO/local/logs" "$REPO/local/briefings" "$REPO/local/alerts" "$AGENT_DIR"
fi

DAILY_PLIST="$AGENT_DIR/com.fundspace.daily.plist"
PATROL_PLIST="$AGENT_DIR/com.fundspace.patrol.plist"

write_daily() {
  cat > "$1" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.fundspace.daily</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON</string>
    <string>$REPO/scripts/daily_brief.py</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key><integer>21</integer>
    <key>Minute</key><integer>0</integer>
  </dict>
  <key>StandardOutPath</key><string>$REPO/local/logs/daily.log</string>
  <key>StandardErrorPath</key><string>$REPO/local/logs/daily.log</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONUNBUFFERED</key><string>1</string>
    <key>PYTHONDONTWRITEBYTECODE</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><false/>
</dict>
</plist>
EOF
}

write_patrol() {
  cat > "$1" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.fundspace.patrol</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON</string>
    <string>$REPO/scripts/fund_patrol.py</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>StartInterval</key><integer>1800</integer>
  <key>StandardOutPath</key><string>$REPO/local/logs/patrol.log</string>
  <key>StandardErrorPath</key><string>$REPO/local/logs/patrol.log</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONUNBUFFERED</key><string>1</string>
    <key>PYTHONDONTWRITEBYTECODE</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><false/>
</dict>
</plist>
EOF
}

unload_one() {
  launchctl bootout "gui/$UID_NUM/$1" 2>/dev/null || true
}

load_one() {
  launchctl bootstrap "gui/$UID_NUM" "$1"
}

if [ "$MODE" = "uninstall" ]; then
  unload_one com.fundspace.daily
  unload_one com.fundspace.patrol
  rm -f "$DAILY_PLIST" "$PATROL_PLIST"
  echo "已卸载 com.fundspace.daily / com.fundspace.patrol"
  exit 0
fi

write_daily "$DAILY_PLIST"
write_patrol "$PATROL_PLIST"

if [ "$MODE" = "print" ]; then
  echo "== $DAILY_PLIST =="; cat "$DAILY_PLIST"
  echo "== $PATROL_PLIST =="; cat "$PATROL_PLIST"
  exit 0
fi

unload_one com.fundspace.daily
unload_one com.fundspace.patrol
load_one "$DAILY_PLIST"
load_one "$PATROL_PLIST"

echo "已安装并加载："
launchctl list | grep com.fundspace || true
echo "python3: $PYTHON"
echo "日志目录: $REPO/local/logs/"

case "$REPO" in
  "$HOME/Desktop"/*|"$HOME/Documents"/*|"$HOME/Downloads"/*)
    echo ""
    echo "提示：仓库位于 macOS 隐私保护目录。若日志出现"
    echo "  'can't open file ... Operation not permitted'，"
    echo "  需在 系统设置 → 隐私与安全性 → 完全磁盘访问权限 中添加："
    echo "  $PYTHON"
    ;;
esac
