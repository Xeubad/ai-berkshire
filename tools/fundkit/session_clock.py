#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
session_clock — 时间门（每次对话的第一步，必跑）

为什么需要它：
用户每次对话的时间点不固定 —— 可能是周一清晨（A股未开盘）、盘中 10:30、
收盘后 16:00（净值未出）、深夜 23:00（美股盘中）、或周日（全线休市）。
同一个问题在不同时点，**能用什么数据、该拉什么、哪些可以复用缓存**完全不同。
靠 Agent 临场判断必然出错（本项目已犯过：把 T-1 净值当当日、把 QDII 滞后值当现价）。

本脚本只做一件事：把「当前时点 → 各市场状态 → 数据时效要求 → 取数策略」确定下来。
不猜、不估算，节假日无法自动判定时显式标注。

用法：
    python3 session_clock.py           # 人类可读
    python3 session_clock.py --json    # 机器可读

输出后可据此决定：
    force_refresh = true 的项必须重新拉，禁止复用缓存
"""

import argparse
import datetime
import json
import os
import sys


WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


# ---------------------------------------------------------------- 夏令时判定
def _nth_sunday(year, month, n):
    """某月第 n 个周日。"""
    d = datetime.date(year, month, 1)
    offset = (6 - d.weekday()) % 7          # 到第一个周日
    return d + datetime.timedelta(days=offset + 7 * (n - 1))


def us_dst_range(year):
    """美国夏令时：3 月第二个周日 02:00 起 → 11 月第一个周日 02:00 止（当地时间）。"""
    return _nth_sunday(year, 3, 2), _nth_sunday(year, 11, 1)


def is_us_dst(d):
    start, end = us_dst_range(d.year)
    return start <= d < end


# ---------------------------------------------------------------- 市场时段
def _hm(s):
    h, m = s.split(":")
    return int(h), int(m)


def _in_window(t, start, end):
    """t 为 datetime.time；支持跨零点（end < start）。"""
    a = datetime.time(*_hm(start))
    b = datetime.time(*_hm(end))
    if a <= b:
        return a <= t <= b
    return t >= a or t <= b


def to_et(now):
    """北京时间 → 美东时间。

    关键：美股的「交易日」必须用**美东日期**判定，不能用北京的星期。
    反例：北京周日 22:38 = 美东周日 09:38 → 美股休市；
          但北京周六 03:00 = 美东周五 14:00 → 美股正在盘中。
    只按北京时间窗判断会把这两种情况都判错。
    """
    dst = is_us_dst(now.date())
    offset = -4 if dst else -5
    return now + datetime.timedelta(hours=offset - 8), dst   # 北京 UTC+8 → ET


def market_state(now):
    wd = now.weekday()
    is_weekend = wd >= 5
    t = now.time()

    # ---- A股：周一至周五 09:30-11:30 / 13:00-15:00（法定节假日无法自动判定）
    if is_weekend:
        a_state = "休市（周末）"
    elif _in_window(t, "09:15", "09:30"):
        a_state = "集合竞价"
    elif _in_window(t, "09:30", "11:30") or _in_window(t, "13:00", "15:00"):
        a_state = "盘中"
    elif _in_window(t, "11:30", "13:00"):
        a_state = "午间休市"
    elif t < datetime.time(9, 15):
        a_state = "盘前"
    else:
        a_state = "已收盘"

    # ---- 港股：09:30-12:00 / 13:00-16:08
    if is_weekend:
        hk_state = "休市（周末）"
    elif _in_window(t, "09:30", "12:00") or _in_window(t, "13:00", "16:08"):
        hk_state = "盘中"
    elif _in_window(t, "12:00", "13:00"):
        hk_state = "午间休市"
    elif t < datetime.time(9, 30):
        hk_state = "盘前"
    else:
        hk_state = "已收盘"

    # ---- 美股：按美东日期 + 美东时间 09:30-16:00 判定
    et, dst = to_et(now)
    et_t = et.time()
    if et.weekday() >= 5:
        us_state = "休市（周末）"
    elif et_t < datetime.time(9, 30):
        us_state = "盘前"
    elif et_t <= datetime.time(16, 0):
        us_state = "盘中"
    elif et_t <= datetime.time(20, 0):
        us_state = "盘后"
    else:
        us_state = "已收盘"

    us_bj = ("21:30", "04:00") if dst else ("22:30", "05:00")
    return {
        "A股": a_state,
        "港股": hk_state,
        "美股": us_state,
    }, dst, us_bj, et


def last_trading_day_calendar(d):
    """按日历推最近交易日（不含法定节假日校验）。"""
    cur = d
    for _ in range(10):
        if cur.weekday() < 5:
            return cur
        cur -= datetime.timedelta(days=1)
    return cur


def last_close_from_data():
    """从真实 K 线取 A 股最近交易日（比日历可靠，含节假日）。失败返回 None。"""
    try:
        from . import market_source as ms
        rows = ms._kline_tx("1.000001", 3)
        if rows:
            return rows[-1]["date"]
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- 时效策略
def build_policy(now, states, dst, us_bj):
    wd = now.weekday()
    is_weekend = wd >= 5
    t = now.time()

    a_intraday = states["A股"] in ("盘中", "集合竞价")
    after_close = (not is_weekend) and t >= datetime.time(15, 0)
    # 基金净值发布：A股基金通常 20:00~23:00 陆续更新
    nav_ready_today = (not is_weekend) and t >= datetime.time(20, 30)
    us_live = states["美股"] in ("盘中", "盘后", "盘前")

    rows = []

    def add(item, force, why):
        rows.append({"item": item, "force_refresh": force, "why": why})

    add("指数 / 板块 / 成交额 / 宽度",
        a_intraday or after_close,
        "盘中需实时快照" if a_intraday else
        ("已收盘，需拉当日收盘并覆盖盘中缓存" if after_close else
         "休市或盘前，复用最近交易日收盘即可"))

    add("全球资产（原油/黄金/美元/A50）",
        True,
        "外盘近乎连续交易，缓存极易过期——一律强制刷新")

    add("美股 / 港股指数",
        us_live or (not is_weekend),
        "外盘盘中或交易日，隔夜有变动，需刷新" if (us_live or not is_weekend)
        else "周末休市，复用上周五收盘")

    add("基金净值",
        a_intraday or nav_ready_today,
        "盘中取不到当日净值，只能用 T-1 并标注" if a_intraday else
        ("当日净值已陆续发布，需刷新" if nav_ready_today else
         ("周末无新净值，用最近交易日" if is_weekend
          else "当日净值未发布（通常 20:30 后），只能取 T-1 并标注")))

    add("美债收益率曲线",
        True,
        "财政部日更，需确认是否已有更晚数据")

    add("新闻 / 政策 / 地缘",
        True,
        "窗口随当前时间滚动，必须重拉")

    add("判断台账触发器（thesis_check）",
        True,
        "触发器随行情变化，每次对话都需重算")

    return rows


def news_window(now):
    """新闻回看窗口：覆盖「上一次 A 股收盘 → 现在」。

    周末按周五 15:00 起算，不用固定 48h —— 周六早上只需 19h，周日深夜才需要 55h。
    """
    wd = now.weekday()
    t = now.time()
    if wd >= 5:
        back = wd - 4                     # 周六=1, 周日=2（相对上周五）
        hours = 24 * back + (t.hour - 15) + t.minute / 60
        return max(24, int(round(hours))), "覆盖周五收盘后的周末事件"
    if t >= datetime.time(15, 0):
        hours = (t.hour - 15) + t.minute / 60 + 24
        return max(24, int(round(hours))), "覆盖昨夜外盘 + 今日盘中"
    return 36, "覆盖隔夜美股 + 前一交易日尾盘"


def build_clock(now=None):
    """组装完整时间门对象（供 fund.py brief 复用，避免复制 main 的逻辑）。"""
    now = now or datetime.datetime.now()
    states, dst, us_bj, et = market_state(now)
    ltd_data = last_close_from_data()
    ltd_cal = last_trading_day_calendar(now.date()).strftime("%Y-%m-%d")
    policy = build_policy(now, states, dst, us_bj)
    nw_hours, nw_why = news_window(now)

    if now.weekday() >= 5:
        days_to_mon = 7 - now.weekday()
        next_a = (now.date() + datetime.timedelta(days=days_to_mon)).strftime("%Y-%m-%d") + " 09:30"
    elif now.time() < datetime.time(9, 30):
        next_a = now.date().strftime("%Y-%m-%d") + " 09:30"
    elif now.time() < datetime.time(13, 0):
        next_a = now.date().strftime("%Y-%m-%d") + " 13:00"
    elif now.time() < datetime.time(15, 0):
        next_a = now.date().strftime("%Y-%m-%d") + " 15:00（收盘）"
    else:
        next_a = (now.date() + datetime.timedelta(days=1)).strftime("%Y-%m-%d") + " 09:30"

    return {
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "weekday_cn": WEEKDAY_CN[now.weekday()],
        "timezone": "Asia/Shanghai (UTC+8)",
        "us_now": et.strftime("%Y-%m-%d %H:%M") + f"（{'EDT' if dst else 'EST'}）",
        "markets": states,
        "us_dst": dst,
        "us_session_bj": f"{us_bj[0]} ~ 次日 {us_bj[1]}",
        "last_trading_day_data": ltd_data,
        "last_trading_day_calendar": ltd_cal,
        "calendar_note": "按周一至周五推算，未校验法定节假日；以 last_trading_day_data 为准",
        "news_window_hours": nw_hours,
        "news_window_why": nw_why,
        "policy": policy,
        "next_data_change": next_a,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    now = datetime.datetime.now()
    out = build_clock(now)
    states = out["markets"]
    dst = out["us_dst"]
    ltd_data = out["last_trading_day_data"]
    policy = out["policy"]
    next_a = out["next_data_change"]

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    lines = []
    lines.append(f"🕐 时间门 · {out['now']}（{out['weekday_cn']}）北京时间")
    lines.append("")
    lines.append("市场状态")
    lines.append(f"  A股    {states['A股']}")
    lines.append(f"  港股   {states['港股']}")
    lines.append(f"  美股   {states['美股']}｜{'夏令时' if dst else '冬令时'}，北京 {out['us_session_bj']}")
    lines.append(f"         （美东现为 {out['us_now']}，美股交易日按美东日期判定）")
    lines.append("")
    lines.append(f"最近交易日  数据实测 {ltd_data or '取数失败'}｜日历推算 {out['last_trading_day_calendar']}")
    lines.append(f"新闻窗口    {out['news_window_hours']}h（{out['news_window_why']}）")
    lines.append(f"下次变化    {next_a}")
    lines.append("")
    lines.append("取数策略")
    for r in policy:
        mark = "🔴 强制刷新" if r["force_refresh"] else "⚪ 可复用缓存"
        lines.append(f"  {mark}  {r['item']}")
        lines.append(f"            {r['why']}")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
