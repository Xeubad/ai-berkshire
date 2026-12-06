#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中静默巡检：仅在检测到异常时写 local/alerts/YYYY-MM-DD-HHmm.md。

异常口径（与每日简报一致）：止损破线 / 回撤守卫激活 / 净值冻结 / 行情过期。
默认只在工作日 09:30–15:00 有效（launchd 每 30 分钟触发，非交易时段直接退出）；
--force 跳过时间门，便于手动验证。不做任何网络推送，日志写 local/logs/patrol-*.log。
"""
import argparse
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import daily_brief as db  # noqa: E402

SESSION_START = (9, 30)
SESSION_END = (15, 0)


def in_trading_session(now):
    """工作日 09:30–15:00（含边界）。按本机时区判断。"""
    if now.weekday() >= 5:
        return False
    return SESSION_START <= (now.hour, now.minute) <= SESSION_END


def render_alert(report, anoms, now):
    b = report.get("brief") or {}
    lines = [f"# fund-space 异常提醒 {now.strftime('%Y-%m-%d %H:%M')}", "",
             f"> 巡检 {now.strftime('%Y-%m-%dT%H:%M')}｜异常 {len(anoms)} 项", ""]
    lines += [f"- {a['text']}" for a in anoms]
    lines += ["", f"一句话：{b.get('one_liner') or '—'}"]
    acts = b.get("actions") or []
    if acts:
        lines += ["", "## 建议动作", ""]
        for x in acts:
            lines.append(f"- [{x.get('acct')}] {x.get('action')} {x.get('target')}"
                         f"｜{db._money(x.get('amount'))}"
                         f"｜{x.get('status') or '待复核'}"
                         f"｜净值 {x.get('nav_date') or '—'}")
    lines += ["", "---",
              "本文件由 fund_patrol.py 自动生成；异常持续时每 30 分钟会产生一条新文件。"]
    return "\n".join(lines) + "\n"


def log_line(logf, msg):
    with open(logf, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now().strftime('%H:%M:%S')} {msg}\n")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fund_patrol.py",
                                 description="交易时段静默巡检，异常才写 local/alerts/")
    ap.add_argument("--home", default=None, help="私有基金工作区根目录")
    ap.add_argument("--force", action="store_true", help="跳过交易时段门（手动测试）")
    args = ap.parse_args(argv)

    now = datetime.now()
    log_dir = ROOT / "local/logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logf = log_dir / f"patrol-{now.strftime('%Y-%m-%d')}.log"

    if not args.force and not in_trading_session(now):
        log_line(logf, "skip：非交易时段")
        return 0

    try:
        report = db.build_report(snapshot_date=None, with_news=False, home=args.home)
    except Exception as e:
        log_line(logf, f"error：{str(e)[:120]}")
        traceback.print_exc()
        return 2

    anoms = db.collect_anomalies(report)
    if not anoms:
        log_line(logf, "ok：无异常")
        return 0

    adir = ROOT / "local/alerts"
    adir.mkdir(parents=True, exist_ok=True)
    p = adir / f"{now.strftime('%Y-%m-%d-%H%M')}.md"
    p.write_text(render_alert(report, anoms, now), encoding="utf-8")
    log_line(logf, f"alert：{len(anoms)} 项 -> {p.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
