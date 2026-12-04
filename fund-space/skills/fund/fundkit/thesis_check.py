#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
thesis_check — 判断台账（thesis-ledger.json）触发器自动判定

职责：读台账 → 拉当前指标 → 逐条比对触发器阈值 → 报告命中与最接近项。
**只判定，不做解读**（解读交给上层 Agent）。

为什么需要它：
台账里的触发器如果靠 Agent「感觉」到了才提醒，等于没有触发器。
把阈值比对放进脚本，命中才叫人，才不会漏，也不会天天喊。

用法：
    python3 thesis_check.py              # 人类可读摘要（无命中时静默友好）
    python3 thesis_check.py --json       # 完整 JSON
    python3 thesis_check.py --apply      # 命中项写回台账 status=fired
    python3 thesis_check.py --ledger <path>   # 指定台账路径

指标口径：
    sh_close            上证指数收盘
    cyb_close           创业板指收盘
    turnover_today      当日两市成交额（亿元）
    turnover_3d_max     近3日成交额最大值（亿元）
    turnover_5d_avg     近5日成交额均值（亿元）
    dividend_vs_ma250   中证红利相对 MA250 偏离（%）
    us10y               美债10年期收益率（%）
    brent               布伦特原油（美元）
    gold_price          纽约黄金（美元/盎司）
    gold_chg            纽约黄金当日涨跌（%）

运维提示：
- 任何指标取数失败 → 该触发器标记 skipped，不阻塞其他项，绝不估算。
- 「manual_*」类指标需人工输入，脚本只提示未覆盖，不臆造。
"""

import argparse
import datetime
import json
import os
import sys

from . import paths


DEFAULT_LEDGER = str(paths.ledger_path())

# 中证红利 secid（年线偏离用）
SECID_DIVIDEND = "1.000922"
SECID_SH = "1.000001"
SECID_CYB = "0.399006"


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _last_close(secid, n=5):
    from . import market_source as ms
    rows = ms._kline_tx(secid, n)
    if not rows:
        return None
    return rows[-1]["close"]


def _vs_ma(secid, window=250):
    from . import market_source as ms
    rows = ms._kline_tx(secid, window + 20)
    close = [r["close"] for r in rows if r.get("close")]
    if len(close) < window:
        return None
    ma = sum(close[-window:]) / window
    return round((close[-1] / ma - 1) * 100, 2)


def collect_metrics():
    """拉取全部自动指标。返回 (dict, dict_errors)。"""
    m, err = {}, {}

    def put(key, fn):
        v = _safe(fn)
        if v is None:
            err[key] = "取数失败或数据不足"
        else:
            m[key] = v

    put("sh_close", lambda: _last_close(SECID_SH))
    put("cyb_close", lambda: _last_close(SECID_CYB))
    put("dividend_vs_ma250", lambda: _vs_ma(SECID_DIVIDEND, 250))

    # 指数当日涨跌幅 —— 复合触发器（如「放量下跌」）必需，否则只能用单指标近似
    def _chg(secid):
        from . import market_source as ms
        rows = ms._kline_tx(secid, 3)
        if len(rows) < 2 or not rows[-1].get("close") or not rows[-2].get("close"):
            return None
        return round((rows[-1]["close"] / rows[-2]["close"] - 1) * 100, 2)

    put("sh_chg_pct", lambda: _chg(SECID_SH))
    put("cyb_chg_pct", lambda: _chg(SECID_CYB))

    def _turnover():
        from . import market_source as ms
        d = ms.fetch_turnover_yoy(days=8)
        rows = [r for r in d["daily"] if r.get("total_yi")]
        if not rows:
            return None
        return {
            "today": rows[-1]["total_yi"],
            "max3": max(r["total_yi"] for r in rows[-3:]),
            "avg5": round(sum(r["total_yi"] for r in rows[-5:]) / min(5, len(rows)), 1),
        }

    tv = _safe(_turnover)
    if tv:
        m["turnover_today"] = tv["today"]
        m["turnover_3d_max"] = tv["max3"]
        m["turnover_5d_avg"] = tv["avg5"]
    else:
        err["turnover"] = "成交额取数失败"

    def _us10y():
        from . import news_source as ns
        ty = ns.fetch_treasury_yield()
        return ty["latest"]["y10y"]

    put("us10y", _us10y)

    def _global():
        from . import market_source as ms
        g = ms.fetch_global()
        out = {}
        for a in g["assets"]:
            if a["code"] == "hf_OIL":
                out["brent"] = a["price"]
            if a["code"] == "hf_GC":
                out["gold_price"] = a["price"]
                out["gold_chg"] = a["chg_pct"]
        return out

    g = _safe(_global) or {}
    m.update(g)
    if "brent" not in m:
        err["brent"] = "原油取数失败"

    return m, err


def compare(value, op, target):
    if value is None:
        return None
    if op == "<=":
        return value <= target
    if op == ">=":
        return value >= target
    if op == "==":
        return value == target
    if op == "<":
        return value < target
    if op == ">":
        return value > target
    return None


def distance(value, op, target):
    """距离阈值的百分比差距（用于排序「最接近触发」）。"""
    if value is None or not target:
        return None
    if op in ("<=", "<"):
        return round((value - target) / abs(target) * 100, 1)
    if op in (">=", ">"):
        return round((target - value) / abs(target) * 100, 1)
    return None


def evaluate(ledger, metrics, apply=False):
    fired, near, skipped = [], [], []
    for th in ledger.get("theses", []):
        for tr in th.get("triggers", []):
            if tr.get("status") != "pending":
                continue
            met = tr.get("metric", "")
            if met.startswith("manual_"):
                skipped.append({"thesis": th["id"], "trigger": tr["id"],
                                "desc": tr["desc"], "reason": "需人工输入"})
                continue
            val = metrics.get(met)
            if val is None:
                skipped.append({"thesis": th["id"], "trigger": tr["id"],
                                "desc": tr["desc"], "reason": f"指标 {met} 缺失"})
                continue

            # 复合触发器：主指标 + all_of 全部成立才算命中。
            # 坑（2026-11-04）：T1-e 描述是「放量**且**指数下跌」，但只配了一个
            # turnover_today 指标，当天成交额 2.04 万亿（指数 +2.16% 大涨）就被判命中，
            # 自动塞进「禁止买入」—— 描述与实现的粒度不一致会产生假阳性。
            extras, missing = [], None
            for c in (tr.get("all_of") or []):
                cm = c.get("metric")
                cv = metrics.get(cm)
                if cv is None:
                    missing = cm
                    break
                extras.append({"metric": cm, "current": cv, "op": c.get("op"),
                               "target": c.get("value"),
                               "ok": bool(compare(cv, c.get("op"), c.get("value")))})
            if missing:
                skipped.append({"thesis": th["id"], "trigger": tr["id"],
                                "desc": tr["desc"], "reason": f"附加指标 {missing} 缺失"})
                continue

            ok = compare(val, tr.get("op"), tr.get("value")) and all(x["ok"] for x in extras)
            rec = {"thesis": th["id"], "topic": th.get("topic"), "trigger": tr["id"],
                   "desc": tr["desc"], "metric": met, "current": val,
                   "op": tr.get("op"), "target": tr.get("value"),
                   "action": tr.get("action")}
            if extras:
                rec["all_of"] = extras
            if ok:
                rec["dist_pct"] = 0.0
                fired.append(rec)
                if apply:
                    tr["status"] = "fired"
                    tr["fired_at"] = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M")
                    tr["fired_value"] = val
            else:
                if compare(val, tr.get("op"), tr.get("value")):
                    # 主指标已满足，距离由未满足的附加条件决定
                    bad = next((x for x in extras if not x["ok"]), None)
                    d = distance(bad["current"], bad["op"], bad["target"]) if bad \
                        else distance(val, tr.get("op"), tr.get("value"))
                else:
                    d = distance(val, tr.get("op"), tr.get("value"))
                rec["dist_pct"] = d
                near.append(rec)
    near.sort(key=lambda x: abs(x["dist_pct"]) if x["dist_pct"] is not None else 9e9)
    return fired, near, skipped


def fmt(ledger, metrics, err, fired, near, skipped):
    lines = []
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines.append(f"📋 判断台账检查 · {now}")

    def g(k, unit="", nd=2):
        v = metrics.get(k)
        return f"{v}{unit}" if v is not None else "—"

    lines.append(
        f"数据：上证 {g('sh_close')} | 创业板 {g('cyb_close')} | "
        f"成交额3日最高 {g('turnover_3d_max','亿')} | 红利vs年线 {g('dividend_vs_ma250','%')} | "
        f"10Y {g('us10y','%')} | 布伦特 {g('brent')} | 黄金 {g('gold_price')} ({g('gold_chg','%')})"
    )
    total = sum(len(t.get("triggers", [])) for t in ledger.get("theses", []))
    # 坑（2026-11-04）：原来 pending = total - len(skipped)，把所有触发器都当成待判，
    # 于是台账里 status=fired 的 T1-f / T4-b 和 status=void 的 T1-g 也被算进
    # 「全为 pending」，输出「14 个自动触发器全为 pending」——而 T4-b 当天上午刚命中过。
    # 现在按 status 真实分类，已命中/作废单独列出。
    cnt = {"pending": 0, "fired": 0, "void": 0, "other": 0}
    for t in ledger.get("theses", []):
        for tr in t.get("triggers", []):
            cnt[tr.get("status") if tr.get("status") in cnt else "other"] += 1
    manual = len(skipped)
    auto_pending = max(cnt["pending"] - manual, 0)
    parts = [f"{auto_pending} 待判"]
    if manual:
        parts.append(f"{manual} 需人工")
    if cnt["fired"]:
        parts.append(f"{cnt['fired']} 已命中")
    if cnt["void"]:
        parts.append(f"{cnt['void']} 作废")
    lines.append("")

    if fired:
        lines.append(f"🔴 今日新命中 {len(fired)} 项：")
        for f in fired:
            lines.append(f"  · [{f['trigger']}] {f['desc']}")
            lines.append(f"    → 当前 {f['current']} {f['op']} {f['target']}｜动作：{f['action']}")
    else:
        lines.append(f"✅ 今日无新命中（{len(ledger.get('theses', []))} 个论点 / "
                     f"{total} 个触发器：{'、'.join(parts)}）")

    if near:
        lines.append("")
        lines.append("⚠ 最接近触发（按差距排序）：")
        for n in near[:3]:
            if n["dist_pct"] is None:
                continue
            lines.append(f"  · [{n['trigger']}] {n['desc']}｜当前 {n['current']} vs 阈值 {n['target']}"
                         f"｜差 {abs(n['dist_pct']):.1f}%")

    if skipped:
        lines.append("")
        lines.append(f"⚪ 未覆盖 {len(skipped)} 项（需人工判断）：")
        for s in skipped[:5]:
            lines.append(f"  · [{s['trigger']}] {s['desc']}（{s['reason']}）")

    if err:
        lines.append("")
        lines.append(f"⚠ 取数异常：{', '.join(sorted(err.keys()))}（相关触发器已跳过，未估算）")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", default=DEFAULT_LEDGER)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--apply", action="store_true", help="把命中项写回台账 status=fired")
    args = ap.parse_args()

    if not os.path.exists(args.ledger):
        print(f"台账不存在：{args.ledger}")
        return 2

    with open(args.ledger, encoding="utf-8") as f:
        ledger = json.load(f)

    metrics, err = collect_metrics()
    fired, near, skipped = evaluate(ledger, metrics, apply=args.apply)

    if args.apply and fired:
        ledger["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M")
        with open(args.ledger, "w", encoding="utf-8") as f:
            json.dump(ledger, f, ensure_ascii=False, indent=2)

    if args.json:
        print(json.dumps({
            "as_of": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "metrics": metrics, "errors": err,
            "fired": fired, "near": near[:5], "skipped": skipped,
            "applied": bool(args.apply and fired),
        }, ensure_ascii=False, indent=1))
    else:
        print(fmt(ledger, metrics, err, fired, near, skipped))

    # 无命中且非 JSON → 退出码 0（供 cron 静默判断）
    return 0


if __name__ == "__main__":
    sys.exit(main())
