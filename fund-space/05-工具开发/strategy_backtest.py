#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""strategy_backtest — 策略变体的指数代理回测（可复跑）

用途：回答「怎么改策略才能让收益曲线更稳」，用同一段行情、同一组指数代理，
     横向比较 4 个策略变体的 年化 / 波动 / 最大回撤 / Calmar / 最长水下天数。

重要口径限制（读结论前必看）：
  1. 用**指数**代理基金，不含基金费率、跟踪误差、申赎时滞 → 结果偏乐观；
  2. 不含 QDII 的 T-2 净值滞后，因此海外部分用沪深300近似，会低估分散效果；
  3. 债券腿用固定 2.2%/年合成序列（拿不到中证全债日线），仅用于表达「现金/债券不是零收益」；
  4. 这是**方法比较**，不是收益预测。绝对值无意义，只看变体之间的相对差异。

四个变体：
  S0 静态 70/30 买入持有        —— 近似用户 2026 年的实际状态：高成长始终满仓、从不减
  S1 静态 70/30 + 季度再平衡     —— 只加「回到目标权重」这一个动作
  S2 趋势仓位过滤               —— 沪深300 在 MA200 上/下，权益总仓位 100%/60%/40%
  S3 趋势过滤 + 风险预算权重      —— 股票内部按 1/σ60 分配，高波动赛道自动降权

用法：
  python3 05-工具开发/strategy_backtest.py            # 默认近 500 个交易日
  python3 05-工具开发/strategy_backtest.py --days 750
"""
import argparse
import datetime
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "skills", "fund"))

from fundkit import market_source as ms  # noqa: E402

IDX = {
    "hs300": ("1.000300", "沪深300"),
    "cyb": ("0.399006", "创业板指"),
    "div": ("1.000922", "中证红利"),
    "sh": ("1.000001", "上证指数"),
}
BOND_ANNUAL = 0.022          # 债券腿合成年化
TRADING_DAYS = 244


# ---------------------------------------------------------------- 取数
def load_series(days):
    out, meta = {}, {}
    for k, (secid, name) in IDX.items():
        rows = ms.fetch_kline(secid, days + 260)   # 多取 260 根给 MA200 预热
        if not rows:
            raise RuntimeError(f"{name} K线取数失败")
        out[k] = {r["date"]: r["close"] for r in rows}
        meta[k] = {"name": name, "n": len(rows),
                   "from": rows[0]["date"], "to": rows[-1]["date"]}
    common = sorted(set.intersection(*[set(v) for v in out.values()]))
    common = common[-days:]
    price = {k: [out[k][d] for d in common] for k in out}
    return common, price, meta


def ma(vals, i, n):
    if i + 1 < n:
        return None
    return sum(vals[i + 1 - n:i + 1]) / n


def sigma(vals, i, n):
    """年化波动率（近 n 日收益率标准差）"""
    if i < n:
        return None
    rs = [vals[j] / vals[j - 1] - 1 for j in range(i + 1 - n, i + 1) if vals[j - 1]]
    if len(rs) < 2:
        return None
    m = sum(rs) / len(rs)
    var = sum((x - m) ** 2 for x in rs) / (len(rs) - 1)
    return math.sqrt(var) * math.sqrt(TRADING_DAYS)


# ---------------------------------------------------------------- 回测内核
def backtest(dates, price, rule, rebalance="Q"):
    """rule(i) -> dict[str, weight]，权重和 <= 1，差额为债券/现金。

    i 为当日索引。信号只用 i 及之前的数据，避免未来函数。

    坑（2026-11-05 首次实现踩过）：最初把每日收益写成 `nav *= Σ w_i·r_i`，
    这等于**每天把仓位悄悄调回目标**（连续再平衡），于是「买入持有」与
    「季度再平衡」跑出完全一样的曲线，S0/S1 差异消失。
    现在改为持有**市值**：每个资产的值随自身涨跌漂移，只在调仓日才归位到目标权重。
    """
    n = len(dates)
    bond_d = (1 + BOND_ANNUAL) ** (1 / TRADING_DAYS) - 1
    navs = []
    vals, cash = None, 0.0
    last_rebal_month = None

    for i in range(n):
        if vals is None:                      # 首日建仓
            w = rule(0) or {}
            s = sum(w.values())
            cash = max(0.0, 1.0 - s)
            vals = {k: v for k, v in w.items()}
        else:
            for k in list(vals):
                vals[k] *= (1 + bond_d) if k == "bond" else (price[k][i] / price[k][i - 1])
            cash *= (1 + bond_d)
        nav = sum(vals.values()) + cash
        navs.append(nav)

        # 调仓判定
        m = int(dates[i][5:7])
        do_rebal = (rebalance == "Q" and last_rebal_month != m and m in (1, 4, 7, 10)) \
            or (rebalance == "M" and last_rebal_month != m)
        if do_rebal:
            w = rule(i)
            if w:
                vals = {k: nav * ww for k, ww in w.items()}
                cash = max(0.0, nav * (1.0 - sum(w.values())))
            last_rebal_month = m
    return navs


# ---------------------------------------------------------------- 规则
def rule_static(i, w=None):
    w = w or {"cyb": 0.7, "hs300": 0.3}
    return dict(w)


def trend_exposure(i, price, hi=1.00, mid=0.60, lo=0.40):
    """沪深300 对 MA200 的位置决定权益总仓位"""
    hs = price["hs300"]
    m200 = ma(hs, i, 200)
    if m200 is None:
        return mid
    m200_prev = ma(hs, max(0, i - 20), 200) or m200
    if hs[i] > m200:
        return hi
    return mid if m200 >= m200_prev else lo     # 年线下行 → 更防守


def rule_trend(i, price):
    e = trend_exposure(i, price)
    return {"cyb": e * 0.7, "hs300": e * 0.3, "bond": 1 - e}


def rule_trend_riskbudget(i, price):
    """趋势定总仓位，股票内部按 1/σ60 分配（风险预算）"""
    e = trend_exposure(i, price)
    keys = ["cyb", "hs300", "div"]
    inv = {}
    for k in keys:
        s = sigma(price[k], i, 60)
        inv[k] = 1.0 / s if s else 0.0
    tot = sum(inv.values()) or 1.0
    w = {k: e * inv[k] / tot for k in keys}
    w["bond"] = 1 - e
    return w


def sleeve_vol(price, i, n=60, w=None):
    """70/30 成长组合的近 n 日年化波动（作为「该账户真实风险」的度量）"""
    w = w or {"cyb": 0.7, "hs300": 0.3}
    if i < n + 1:
        return None
    rs = []
    for j in range(i + 1 - n, i + 1):
        r = 0.0
        for k, ww in w.items():
            r += ww * (price[k][j] / price[k][j - 1] - 1)
        rs.append(r)
    m = sum(rs) / len(rs)
    var = sum((x - m) ** 2 for x in rs) / (len(rs) - 1)
    return math.sqrt(var) * math.sqrt(TRADING_DAYS)


def vol_target_exposure(price, i, target=0.12, floor=0.25, cap=1.0):
    """目标波动率：账户波动超过 target 就按比例降仓。

    与趋势过滤的区别：趋势过滤看**方向**（跌破年线才减），
    目标波动率看**风险**（波动起来就先减，不等破位）。
    后者对「稳定曲线」更直接——回撤是波动累积出来的，不是方向单独造成的。
    """
    s = sleeve_vol(price, i)
    if not s:
        return floor
    return max(floor, min(cap, target / s))


def rule_voltarget(i, price, target=0.12, floor=0.25):
    e = vol_target_exposure(price, i, target, floor)
    return {"cyb": e * 0.7, "hs300": e * 0.3, "bond": 1 - e}


def rule_voltarget_rb(i, price, target=0.12, floor=0.25):
    """目标波动率定总仓位 + 风险预算定内部权重"""
    e = vol_target_exposure(price, i, target, floor)
    keys = ["cyb", "hs300", "div"]
    inv = {}
    for k in keys:
        s = sigma(price[k], i, 60)
        inv[k] = 1.0 / s if s else 0.0
    tot = sum(inv.values()) or 1.0
    w = {k: e * inv[k] / tot for k in keys}
    w["bond"] = 1 - e
    return w


def rule_trend_voltarget(i, price, target=0.12, floor=0.25):
    """双闸门：目标波动率定仓位上限，趋势过滤再打一次折（取两者较小值）"""
    e_vol = vol_target_exposure(price, i, target, floor)
    e_trd = trend_exposure(i, price) / 1.0        # 1.0 / 0.6 / 0.4
    e = min(e_vol, e_trd)
    return {"cyb": e * 0.7, "hs300": e * 0.3, "bond": 1 - e}


# ---------------------------------------------------------------- 指标
def metrics(navs, dates):
    n = len(navs)
    if n < 2:
        return {}
    yrs = n / TRADING_DAYS
    total = navs[-1] - 1
    ann = (navs[-1]) ** (1 / yrs) - 1 if yrs > 0 else 0
    rs = [navs[i] / navs[i - 1] - 1 for i in range(1, n)]
    m = sum(rs) / len(rs)
    var = sum((x - m) ** 2 for x in rs) / (len(rs) - 1)
    vol = math.sqrt(var) * math.sqrt(TRADING_DAYS)
    peak, mdd, mdd_at = navs[0], 0.0, dates[0]
    for i, v in enumerate(navs):
        peak = max(peak, v)
        dd = v / peak - 1
        if dd < mdd:
            mdd, mdd_at = dd, dates[i]
    # 最长水下天数
    longest, cur, peak_v = 0, 0, navs[0]
    for v in navs:
        if v >= peak_v:
            peak_v, cur = v, 0
        else:
            cur += 1
            longest = max(longest, cur)
    # 月度胜率
    mon = {}
    for i, d in enumerate(dates):
        mon[d[:7]] = navs[i] / navs[i - 1] if i else 1.0
    mv = list(mon.values())[1:] if len(mon) > 1 else []
    winrate = sum(1 for x in mv if x > 1) / len(mv) * 100 if mv else 0
    return {
        "total_pct": round(total * 100, 2),
        "annual_pct": round(ann * 100, 2),
        "vol_pct": round(vol * 100, 2),
        "mdd_pct": round(mdd * 100, 2),
        "mdd_at": mdd_at,
        "calmar": round(ann / abs(mdd), 2) if mdd else None,
        "sharpe": round((ann - 0.015) / vol, 2) if vol else None,
        "longest_underwater": int(longest),
        "month_winrate_pct": round(winrate, 1),
        "months": len(mv) + 1,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=500)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    dates, price, meta = load_series(args.days)

    variants = [
        ("S0 静态70/30 买入持有", lambda i: rule_static(i), "N"),
        ("S1 +季度再平衡", lambda i: rule_static(i), "Q"),
        ("S2 趋势过滤(MA200)", lambda i: rule_trend(i, price), "Q"),
        ("S3 趋势+风险预算", lambda i: rule_trend_riskbudget(i, price), "Q"),
        ("S4 目标波动12%", lambda i: rule_voltarget(i, price, 0.12), "Q"),
        ("S5 目标波动12%+风险预算★", lambda i: rule_voltarget_rb(i, price, 0.12), "Q"),
        ("S6 目标波动15%+风险预算", lambda i: rule_voltarget_rb(i, price, 0.15), "Q"),
        ("S7 波动12%+趋势双闸门", lambda i: rule_trend_voltarget(i, price), "Q"),
        ("S8 目标波动10%", lambda i: rule_voltarget(i, price, 0.10), "Q"),
    ]
    res = {}
    for name, rule, reb in variants:
        navs = backtest(dates, price, rule, reb)
        res[name] = metrics(navs, dates)
        res[name]["_navs"] = navs

    out = {"window": {"from": dates[0], "to": dates[-1], "days": len(dates)},
           "meta": meta, "results": {k: {kk: vv for kk, vv in v.items() if kk != "_navs"}
                                     for k, v in res.items()},
           "nav_series": {k: [round(x, 5) for x in v["_navs"]] for k, v in res.items()},
           "dates": dates}

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return

    print(f"回测区间 {dates[0]} → {dates[-1]}（{len(dates)} 个交易日，"
          f"{len(dates)/TRADING_DAYS:.1f} 年）")
    print(f"代理指数：{'、'.join(v['name'] + ' ' + v['from'] + '起' for v in meta.values())}")
    print(f"债券腿：合成 {BOND_ANNUAL*100:.1f}%/年（口径限制见文件头）\n")
    hdr = ("变体", "累计%", "年化%", "年化波动%", "最大回撤%", "Calmar", "夏普",
           "最长水下(交易日)", "月胜率%")
    print("{:<24}{:>9}{:>8}{:>11}{:>11}{:>8}{:>7}{:>17}{:>9}".format(*hdr))
    print("-" * 104)
    for name, _r, _reb in variants:
        m = res[name]
        print("{:<24}{:>9}{:>8}{:>11}{:>11}{:>8}{:>7}{:>17}{:>9}".format(
            name, m["total_pct"], m["annual_pct"], m["vol_pct"], m["mdd_pct"],
            m["calmar"], m["sharpe"], m["longest_underwater"], m["month_winrate_pct"]))
    print("\n最大回撤发生日：", "｜".join(f"{n.split()[0]} {res[n]['mdd_at']}" for n, _r, _b in variants))


def run_buy_hold(dates, price, w):
    """真正的买入持有：只在第一天建仓，永不调仓"""
    bond_d = (1 + BOND_ANNUAL) ** (1 / TRADING_DAYS) - 1
    navs, nav = [], 1.0
    for i in range(len(dates)):
        if i == 0:
            navs.append(nav)
            continue
        r = bond_d * (1 - sum(w.values()))
        for k, ww in w.items():
            r += ww * (price[k][i] / price[k][i - 1] - 1)
        nav *= (1 + r)
        navs.append(nav)
    return navs


if __name__ == "__main__":
    main()
