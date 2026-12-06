#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""data_quality — 净值数据质量闸门（双源互验 / 陈旧度 / 异常值）

为什么需要它
------------
止损与止盈只依赖两个数字：累计净值和净值日期。任何一路数据源出错
（接口异常、缓存陈旧、累计/单位口径混用），判定就会静默失真。
这里把「数据可信度」显式分三级，并接入 brief / check / daily 的 JSON：

    ok      两路来源一致，日期不陈旧，无异常值
    warn    可疑但可继续观察（如第二数据源尚未更新）
    freeze  明确矛盾或数值/日期本身失真 —— 该标的不允许下单，先人工核对

两路独立数据路径
----------------
  批量源  fundmobapi FundMNFInfo        ACCNAV / NAV / NAVCHGRT
  历史源  fund.eastmoney pingzhongdata  Data_ACWorthTrend / equityReturn

检查项与阈值（可在文件底部 THRESHOLDS 调整）
--------------------------------------------
  cross_source        同净值日两路 ACCNAV 相对偏差 ≤0.3% ok / ≤1.5% warn / >1.5% freeze
  cumulative_ge_unit  累计净值低于单位净值 → freeze（口径混用或数据损坏）
  daily_move          单日涨跌 |chg| >12% warn / >25% freeze
  staleness           净值日落后今天：普通 4/8 天，QDII 5/9 天
                      （阈值覆盖周末与长假；快照日只作上下文，不参与落后天数计算）
  move_consistency    同日两路日涨跌相差 >1.0pp → warn

取数失败的处理：第二数据源不可用只记 warn（并在 degraded 里留痕），
绝不 freeze。freeze 只用于「两路数据互相矛盾」或「数值/日期本身失真」，
避免把网络抖动升级成禁止交易。

CLI:
    python3 data_quality.py --codes 123401,123402 --json
    python3 data_quality.py --from-position --json       # 用持仓中的代码
"""

import argparse
import json
from datetime import date, datetime

from . import fund_source as fs

SCHEMA_VERSION = 1

# 严重度只升不降
SEVERITY = {"ok": 0, "warn": 1, "freeze": 2}

THRESHOLDS = {
    "cross_diff_pct": {"ok": 0.3, "warn": 1.5},   # 两路累计净值相对偏差
    "move_pct": {"warn": 12.0, "freeze": 25.0},   # 单日涨跌幅绝对值
    "move_gap_pp": 1.0,                            # 两路同日涨跌差
    # 以“今天”为参考。周末/长假会把普通基金推到 4~8 天，故 ok 放到 4、warn 放到 8；
    # 超过 8 天视为数据链路真的断了（而不是休市）。
    "lag_days": {"ok": 4, "warn": 8},              # 普通基金
    "lag_days_qdii": {"ok": 5, "warn": 9},         # QDII 公布晚 1~2 天
}


# ------------------------------------------------------------------ 小工具
def _worst(statuses):
    worst = "ok"
    for s in statuses:
        if SEVERITY.get(s, 0) > SEVERITY[worst]:
            worst = s
    return worst


def _check(status, reason=None, **extra):
    out = {"status": status}
    if reason:
        out["reason"] = reason
    out.update(extra)
    return out


def _parse_date(value):
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ 单项检查
def _staleness(nav_date, reference, is_qdii):
    lag = (reference - nav_date).days
    th = THRESHOLDS["lag_days_qdii" if is_qdii else "lag_days"]
    if lag < 0:
        return _check("warn", f"净值日 {nav_date} 晚于参考日 {reference}（时钟或数据异常）",
                      lag_days=lag)
    if lag <= th["ok"]:
        return _check("ok", None, lag_days=lag)
    if lag <= th["warn"]:
        return _check("warn", f"净值日落后 {lag} 天（参考 {reference}）", lag_days=lag)
    return _check("freeze", f"净值日落后 {lag} 天，超过 {th['warn']} 天阈值", lag_days=lag)


def _daily_move(chg):
    if chg is None:
        return None
    a = abs(float(chg))
    th = THRESHOLDS["move_pct"]
    if a > th["freeze"]:
        return _check("freeze", f"单日涨跌 {chg:+.2f}% 超过 ±{th['freeze']:.0f}%", chg_pct=chg)
    if a > th["warn"]:
        return _check("warn", f"单日涨跌 {chg:+.2f}% 超过 ±{th['warn']:.0f}%", chg_pct=chg)
    return _check("ok", None, chg_pct=chg)


def _cumulative_ge_unit(nav_acc, nav_unit):
    if nav_acc is None:
        return _check("freeze", "批量源缺少累计净值 ACCNAV")
    if nav_unit is not None and nav_acc + 1e-6 < nav_unit:
        return _check("freeze",
                      f"累计净值 {nav_acc} 低于单位净值 {nav_unit}（口径混用或数据损坏）",
                      nav_acc=nav_acc, nav_unit=nav_unit)
    return _check("ok", None, nav_acc=nav_acc, nav_unit=nav_unit)


def _cross_source(code, nav_date, nav_acc, batch_chg, hist_get, allow_refresh):
    """同一净值日两路 ACCNAV 互验；历史源落后时允许刷新一次再比。"""
    try:
        hist = hist_get(code)
    except Exception as e:
        return _check("warn", f"历史净值源不可用：{str(e)[:60]}"), None

    def latest(payload):
        ser = (payload or {}).get("series") or []
        return tuple(ser[-1]) if ser else None

    point = latest(hist)
    if point and allow_refresh and point[0] < nav_date:
        try:                                   # 缓存落后一天时刷新一次
            hist = hist_get(code, refresh=True)
            point = latest(hist)
        except Exception:
            pass
    if not point:
        return _check("warn", "历史净值源无可用数据"), None

    hd, hv = point
    if nav_acc is None:
        return _check("warn", "批量源缺累计净值，跳过互验"), hist
    if hd == nav_date:
        diff = abs(float(hv) - float(nav_acc)) / abs(float(nav_acc)) * 100
        th = THRESHOLDS["cross_diff_pct"]
        if diff <= th["ok"]:
            st = _check("ok", None, a=nav_acc, b=hv, diff_pct=round(diff, 4))
        elif diff <= th["warn"]:
            st = _check("warn", f"两路累计净值偏差 {diff:.2f}%（{nav_acc} vs {hv}）",
                        a=nav_acc, b=hv, diff_pct=round(diff, 4))
        else:
            st = _check("freeze", f"两路累计净值偏差 {diff:.2f}%，超过 {th['warn']}%",
                        a=nav_acc, b=hv, diff_pct=round(diff, 4))
        return st, hist
    if hd < nav_date:
        return _check("warn", f"历史源最新 {hd}，落后批量源 {nav_date}（可能尚未更新）",
                      b=hv, b_date=hd), hist
    return _check("warn", f"历史源日期 {hd} 超前批量源 {nav_date}", b=hv, b_date=hd), hist


def _move_consistency(hist, nav_date, batch_chg):
    if not hist or batch_chg is None:
        return None
    ch = (hist.get("chg") or {}).get(nav_date)
    if ch is None:
        return None
    gap = abs(float(ch) - float(batch_chg))
    if gap > THRESHOLDS["move_gap_pp"]:
        return _check("warn",
                      f"同日涨跌两路相差 {gap:.2f}pp（批量 {batch_chg:+.2f}% vs 历史 {ch:+.2f}%）",
                      batch_pct=batch_chg, history_pct=ch)
    return _check("ok", None)


# ------------------------------------------------------------------ 主评估
def assess(codes=None, positions=None, names=None, snapshot_date=None,
           reference_date=None, with_cross_source=True, batch=None, history=None):
    """对持仓（或给定代码）做数据质量评估，返回 schema_version=1 的字典。

    positions: position.run() 的持仓行（取 code/name/is_qdii）；
    snapshot_date: 持仓快照日，仅作上下文记录，不参与落后天数计算；
    reference_date: 陈旧度参考日，缺省为今天（净值是否更新看的是“现在”）；
    batch / history: 可注入的取数函数，供离线测试；缺省走 fund_source。
    """
    names = dict(names or {})
    qdii = {}
    if positions:
        codes = [p.get("code") for p in positions if p.get("code")]
        for p in positions:
            if p.get("code"):
                names.setdefault(p["code"], p.get("name"))
                qdii[p["code"]] = bool(p.get("is_qdii"))
    seen, ordered = set(), []
    for c in codes or []:
        if c and c not in seen:
            seen.add(c)
            ordered.append(c)

    ref = _parse_date(reference_date) or date.today()
    degraded = []
    batch_failed = False
    if batch is None:
        if ordered:
            try:
                batch = fs.fetch_batch_nav(ordered)
            except Exception as e:
                batch = {}
                batch_failed = True
                degraded.append(f"批量净值源不可用：{str(e)[:80]}")
        else:
            batch = {}

    hist_get = history or fs.fetch_history
    allow_refresh = history is None
    funds = []
    for code in ordered:
        row = (batch or {}).get(code) or {}
        nav_acc = row.get("nav_acc")
        nav_unit = row.get("nav_unit")
        nav_date_raw = row.get("date")
        chg = row.get("chg")
        checks = {}

        nd = _parse_date(nav_date_raw)
        if nav_date_raw is None or nd is None:
            reason = ("批量净值源不可用" if batch_failed
                      else f"批量源未返回该基金净值（或日期不可解析：{nav_date_raw}）")
            checks["batch"] = _check("freeze" if not batch_failed else "warn", reason)
            nav_date, lag_days = None, None
        else:
            nav_date = nd.isoformat()
            checks["staleness"] = _staleness(nd, ref, qdii.get(code, False))
            lag_days = checks["staleness"].get("lag_days")
            checks["cumulative_ge_unit"] = _cumulative_ge_unit(nav_acc, nav_unit)
            mv = _daily_move(chg)
            if mv:
                checks["daily_move"] = mv
            if with_cross_source:
                cross, hist = _cross_source(code, nav_date, nav_acc, chg,
                                            hist_get, allow_refresh)
                checks["cross_source"] = cross
                if cross["status"] != "ok" and "历史" in str(cross.get("reason", "")):
                    degraded.append(f"{code}: {cross['reason']}")
                mc = _move_consistency(hist, nav_date, chg)
                if mc:
                    checks["move_consistency"] = mc

        status = _worst(c["status"] for c in checks.values())
        funds.append({
            "code": code,
            "name": names.get(code) or "",
            "nav_date": nav_date,
            "nav_acc": nav_acc,
            "nav_unit": nav_unit,
            "chg_pct": chg,
            "lag_days": lag_days,
            "status": status,
            "checks": checks,
            "warn_reasons": [c.get("reason") for c in checks.values()
                             if c["status"] == "warn" and c.get("reason")],
            "freeze_reasons": [c.get("reason") for c in checks.values()
                               if c["status"] == "freeze" and c.get("reason")],
        })

    counts = {"ok": 0, "warn": 0, "freeze": 0}
    for f in funds:
        counts[f["status"]] += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "as_of": datetime.now().strftime("%Y-%m-%dT%H:%M"),
        "reference_date": ref.isoformat(),
        "snapshot_date": snapshot_date,
        "status": _worst([f["status"] for f in funds]),
        "summary": {
            "funds": len(funds),
            "ok": counts["ok"],
            "warn": counts["warn"],
            "freeze": counts["freeze"],
            "warn_codes": [f["code"] for f in funds if f["status"] == "warn"],
            "frozen_codes": [f["code"] for f in funds if f["status"] == "freeze"],
            "degraded": degraded,
        },
        "funds": funds,
        "thresholds": THRESHOLDS,
        "notes": [
            "两路来源：fundmobapi 批量净值 vs pingzhongdata 累计净值序列。",
            "freeze 表示两路矛盾或数值/日期失真，相关标的不允许下单。",
            "第二数据源不可用只记 warn，不升级为 freeze。",
        ],
    }


# ------------------------------------------------------------------ 文本渲染
def render(result):
    if not result.get("funds"):
        return "净值质量：无持仓代码可评估"
    s = result["summary"]
    lines = [f"净值质量 {result['status'].upper()}｜{s['funds']} 只："
             f"ok {s['ok']}｜warn {s['warn']}｜freeze {s['freeze']}"
             f"（参考日 {result['reference_date']}）"]
    for f in result["funds"]:
        if f["status"] == "ok":
            continue
        tag = "⚠" if f["status"] == "warn" else "✗"
        reasons = "；".join(f["freeze_reasons"] or f["warn_reasons"]) or "—"
        lines.append(f"  {tag} {f['code']} {f['name'][:14]:<14} 净值 {f['nav_date'] or '—'}"
                     f"｜{reasons[:100]}")
    for d in s.get("degraded") or []:
        lines.append(f"  · 降级：{d[:100]}")
    return "\n".join(lines)


# ------------------------------------------------------------------ CLI
def main():
    ap = argparse.ArgumentParser(description="data-quality 净值数据质量闸门")
    ap.add_argument("--codes", default="", help="基金代码，逗号分隔")
    ap.add_argument("--from-position", action="store_true", help="使用持仓中的代码")
    ap.add_argument("--date", default=None, help="参考日 YYYY-MM-DD（默认今天）")
    ap.add_argument("--no-cross", action="store_true", help="跳过第二数据源互验")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    positions = None
    if args.from_position:
        from . import position as ps
        daily = ps.run(snapshot_date=args.date)
        positions = [p for info in (daily.get("accounts") or {}).values()
                     for p in (info.get("positions") or [])]
        codes = None
    else:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]

    result = assess(codes=codes, positions=positions, snapshot_date=args.date,
                    with_cross_source=not args.no_cross)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(render(result))
    return 0 if result["status"] != "freeze" else 1


if __name__ == "__main__":
    raise SystemExit(main())
