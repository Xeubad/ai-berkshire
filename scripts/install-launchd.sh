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
#   bash scripts/install-launchd.sh --verify     # 检查已装任务是否仍然可用
#
# 注意：launchd 环境精简（PATH 只有 /usr/bin:/bin:/usr/sbin:/sbin），因此：
#   - plist 里写死安装时的 python3 绝对路径；
#   - 同时把该解释器所在目录写进 EnvironmentVariables.PATH，脚本里再调
#     python3 时不会落到另一个解释器上；
#   - 日志目录在安装前 mkdir -p，避免 launchd 无法创建 StandardOutPath。
# Python 升级/迁移、仓库搬家后重新执行本脚本即可。不做任何网络推送。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UID_NUM="$(id -u)"
AGENT_DIR="$HOME/Library/LaunchAgents"
PYTHON="$(command -v python3 || true)"
MODE="install"

case "${1:-}" in
  --uninstall) MODE="uninstall" ;;
  --print)     MODE="print" ;;
  --verify)    MODE="verify" ;;
  "" )         MODE="install" ;;
  -h|--help)   sed -n '2,14p' "$0"; exit 0 ;;
  *) echo "未知参数：$1（支持 --uninstall / --print / --verify / -h）" >&2; exit 2 ;;
esac

if [ "$MODE" != "uninstall" ] && [ "$MODE" != "verify" ]; then
  [ -n "$PYTHON" ] || { echo "未找到 python3，请先安装/配置 PATH" >&2; exit 2; }
  PYTHON="$(cd "$(dirname "$PYTHON")" && pwd)/$(basename "$PYTHON")"
  for script in "$REPO/scripts/daily_brief.py" "$REPO/scripts/fund_patrol.py"; do
    [ -f "$script" ] || { echo "缺少任务脚本：$script" >&2; exit 2; }
  done
  PY_DIR="$(dirname "$PYTHON")"
  # 去重：解释器本身在 /usr/bin 时不要重复出现
  PY_PATH=$(printf "%s:%s" "$PY_DIR" "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin" \
    | tr ":" "\n" | awk "!seen[\$0]++" | paste -sd: -)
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
    <key>PATH</key><string>${PY_PATH}</string>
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
    <key>PATH</key><string>${PY_PATH}</string>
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

verify_one() {  # verify_one <plist> <label> <script>
  local plist=$1 label=$2 script=$3
  local ok=0
  echo "== $label"
  if [ ! -f "$plist" ]; then
    echo "  [FAIL] plist 不存在：$plist"
    return 1
  fi
  local prog
  prog=$(plutil -extract ProgramArguments.0 raw -o - "$plist" 2>/dev/null || true)
  if [ -n "$prog" ] && [ -x "$prog" ]; then
    echo "  [ok] 解释器可执行：$prog"
  else
    echo "  [FAIL] 解释器不可执行：${prog:-<读取失败>}（Python 被移动/删除后必须重跑本脚本）"
    ok=1
  fi
  if [ -f "$script" ]; then
    echo "  [ok] 任务脚本存在：$script"
  else
    echo "  [FAIL] 任务脚本缺失：$script"
    ok=1
  fi
  local logdir
  logdir=$(plutil -extract StandardOutPath raw -o - "$plist" 2>/dev/null || true)
  if [ -n "$logdir" ] && [ -d "$(dirname "$logdir")" ]; then
    echo "  [ok] 日志目录存在：$(dirname "$logdir")"
  else
    echo "  [FAIL] 日志目录不存在：$(dirname "${logdir:-<读取失败>}")（launchd 无法创建，日志会丢）"
    ok=1
  fi
  if launchctl print "gui/$UID_NUM/$label" >/dev/null 2>&1; then
    echo "  [ok] 已加载到 launchd"
  else
    echo "  [FAIL] 未加载：launchctl bootstrap gui/$UID_NUM $plist"
    ok=1
  fi
  return $ok
}

if [ "$MODE" = "verify" ]; then
  bad=0
  verify_one "$DAILY_PLIST" com.fundspace.daily "$REPO/scripts/daily_brief.py" || bad=1
  verify_one "$PATROL_PLIST" com.fundspace.patrol "$REPO/scripts/fund_patrol.py" || bad=1
  echo
  if [ "$bad" -eq 0 ]; then
    echo "两个 LaunchAgent 均健康"
    exit 0
  fi
  echo "存在异常项，请重新执行：bash scripts/install-launchd.sh"
  exit 1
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
