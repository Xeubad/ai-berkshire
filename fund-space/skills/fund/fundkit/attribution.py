#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""attribution — 月度归因：各基金贡献 / 拖累榜

口径
----
台账只有快照（市值 + 该持仓的累计收益率），没有申赎流水，因此用「成本反推」：
    成本 = 市值 / (1 + 收益率/100)
    区间贡献 ≈ (期末市值−期末成本) − (期初市值−期初成本)
即两次快照之间「未实现盈亏」的变化。它能抵消买入/卖出导致的市值突变，
比直接拿 Δ市值 当贡献更接近真实收益贡献。

局限（输出里会写明）：
- 申赎会改变成本，卖出后的已实现收益不体现在贡献榜；
- 同期新增 / 清仓的基金缺少一侧成本，只单列，不参与排名；
- 区间是两次相邻快照，未必正好是自然月（以 start_date/end_date 为准）。

输出
----
JSON（schema_version=1）含：区间、汇总、每只基金（含分账户明细）、
贡献榜 top、拖累榜 top、不可估算清单、口径说明。
默认渲染 Markdown；--json 输出机器可读；--save 写
03-分析与复盘/auto/attribution-<期间>.{md,json}。

CLI:
    python3 -m fundkit.attribution --month 2026-11
    python3 -m fundkit.attribution --month 2026-11 --json
    python3 -m fundkit.attribution --start 2026-10-26 --end 2026-11-01
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

SCHEMA_VERSION = 1
TOP_N = 5

CAVEATS = [
    "贡献为估算：成本由 市值/(1+收益率) 反推，再取两次快照间未实现盈亏的变化。",
    "申赎会改变成本；卖出后的已实现收益不体现在贡献榜，仅清仓基金单列期初市值。",
    "新增/清仓基金缺少一侧成本，不参与贡献/拖累排名。",
    "区间为两次相邻快照（见 start_date → end_date），未必正好是自然月。",
]


# ------------------------------------------------------------------ 数据整形
def _to_date(s):
    try:
        return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _row_cost(row):
    """由 市值/(1+收益率) 反推成本；收益缺失或 ≤-100% 时返回 None。"""
    mv = row.get("mv")
    ret = row.get("ret")
    if mv is None:
        return 0.0
    if ret is None:
        return None
    factor = 1.0 + float(ret) / 100.0
    if factor <= 1e-6:
        return None
    return float(mv) / factor


def _index_snapshot(rows):
    """按 (账户, 代码) 聚合一行快照；同键重复行累加市值与成本。"""
    agg = {}
    for r in rows:
        code = (r.get("code") or "").strip()
        if not code:
            continue
        acct = (r.get("acct") or "").strip()
        key = (acct, code)
        item = agg.setdefault(key, {
            "acct": acct, "code": code,
            "name": r.get("name") or "", "sector": r.get("sector") or "",
            "mv": 0.0, "cost": 0.0, "cost_ok": True,
        })
        item["mv"] += float(r.get("mv") or 0.0)
        c = _row_cost(r)
        if c is None:
            item["cost_ok"] = False
        else:
            item["cost"] += c
        item["name"] = r.get("name") or item["name"]
        item["sector"] = r.get("sector") or item["sector"]
    return agg


def _period_from_month(month, snapshots):
    """自然月 → (start, end) 快照锚点：期初取月前最近一次，期末取月内最近一次。"""
    try:
        y, m = (int(x) for x in str(month).split("-")[:2])
        month_start = date(y, m, 1)
        month_end = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
    except (TypeError, ValueError):
        raise RuntimeError(f"月份格式应为 YYYY-MM：{month}")
    dated = [(d, _to_date(d)) for d in snapshots]
    before = [d for d, dd in dated if dd and dd < month_start]
    within = [d for d, dd in dated if dd and month_start <= dd <= month_end]
    if not within:
        raise RuntimeError(f"{month} 没有快照，可用快照：{', '.join(sorted(snapshots)[-6:])}")
    if not before:
        raise RuntimeError(f"{month} 之前没有更早快照作期初锚点，"
                           f"可用快照：{', '.join(sorted(snapshots)[-6:])}")
    return max(before), max(within)


# ------------------------------------------------------------------ 主构建
def build(month=None, start=None, end=None, accounts=None, top=TOP_N,
          strategy=None, ledger=None):
    """构建月度归因，返回 schema_version=1 的字典。

    ledger: 可注入 {date_str: [持仓行]}（离线测试）；缺省读私有记录本。
    start/end: 显式指定快照日（需同时给出）；month: YYYY-MM，缺省用最新快照所在月。
    """
    if (start is None) != (end is None):
        raise RuntimeError("--start 与 --end 需要同时给出")
    if ledger is None:
        from . import paths, position as ps
        strategy = strategy or ps.load_strategy()
        ledger = ps.read_ledger(str(paths.resolve(strategy["paths"]["ledger"])))
    snapshots = sorted(ledger)
    if not snapshots:
        raise RuntimeError("记录本中没有任何快照")

    if start and end:
        if start not in ledger or end not in ledger:
            raise RuntimeError(f"快照不存在，可用：{', '.join(snapshots[-6:])}")
        if start >= end:
            raise RuntimeError(f"期初 {start} 必须早于期末 {end}")
        period_month = None
    else:
        if month is None:
            month = max(snapshots)[:7]
        start, end = _period_from_month(month, snapshots)
        period_month = month

    rows0 = _index_snapshot(ledger[start])
    rows1 = _index_snapshot(ledger[end])
    if accounts:
        accts = set(accounts)
        rows0 = {k: v for k, v in rows0.items() if k[0] in accts}
        rows1 = {k: v for k, v in rows1.items() if k[0] in accts}

    keys0, keys1 = set(rows0), set(rows1)
    funds = {}
    unestimated = []

    def ensure(code):
        return funds.setdefault(code, {
            "code": code,
            "name": "", "sector": "",
            "mv0": 0.0, "mv1": 0.0, "delta_mv": 0.0,
            "contribution": None, "pct_of_abs": None, "period_return_pct": None,
            "status": "continuing", "accounts": {},
        })

    for key in keys0 | keys1:
        acct, code = key
        a, b = rows0.get(key), rows1.get(key)
        f = ensure(code)
        f["name"] = (b or a)["name"] or f["name"]
        f["sector"] = (b or a)["sector"] or f["sector"]
        mv0 = (a or {}).get("mv", 0.0)
        mv1 = (b or {}).get("mv", 0.0)
        delta = mv1 - mv0
        f["mv0"] += mv0
        f["mv1"] += mv1
        f["delta_mv"] += delta
        acc = f["accounts"].setdefault(acct, {"mv0": 0.0, "mv1": 0.0,
                                              "contribution": None})
        acc["mv0"] += mv0
        acc["mv1"] += mv1

        if a and b:
            if a["cost_ok"] and b["cost_ok"]:
                contrib = (mv1 - b["cost"]) - (mv0 - a["cost"])
                acc["contribution"] = (acc["contribution"] or 0.0) + contrib
            else:
                f["status"] = "unestimated"
                unestimated.append({"code": code, "acct": acct,
                                    "reason": "收益率缺失或 ≤ -100%，无法反推成本"})
        elif b and not a:
            f["status"] = "new"
        elif a and not b:
            f["status"] = "closed"

    # 汇总贡献（只统计两侧都在、且成本可反推的行）
    for f in funds.values():
        if f["status"] == "continuing":
            total = 0.0
            ok = True
            for v in f["accounts"].values():
                if v["contribution"] is None:
                    ok = False
                else:
                    total += v["contribution"]
            if ok:
                f["contribution"] = total
        elif f["status"] == "unestimated":
            # 部分账户可估算时仍给出可用部分
            got = [v["contribution"] for v in f["accounts"].values()
                   if v["contribution"] is not None]
            f["contribution"] = sum(got) if got else None

    ranked = [f for f in funds.values() if f["contribution"] is not None]
    gross = sum(abs(f["contribution"]) for f in ranked) or 0.0
    for f in ranked:
        f["pct_of_abs"] = round(f["contribution"] / gross * 100, 2) if gross else None
        if f["mv0"] > 0:
            f["period_return_pct"] = round(f["contribution"] / f["mv0"] * 100, 2)

    for f in funds.values():
        f["mv0"] = round(f["mv0"], 2)
        f["mv1"] = round(f["mv1"], 2)
        f["delta_mv"] = round(f["delta_mv"], 2)
        if f["contribution"] is not None:
            f["contribution"] = round(f["contribution"], 2)
        for v in f["accounts"].values():
            v["mv0"] = round(v["mv0"], 2)
            v["mv1"] = round(v["mv1"], 2)
            if v["contribution"] is not None:
                v["contribution"] = round(v["contribution"], 2)

    ordered = sorted(funds.values(), key=lambda f: (f["contribution"] is None,
                                                    -(f["contribution"] or 0.0)))
    contributors = [f for f in ranked if f["contribution"] > 0]
    contributors.sort(key=lambda f: -f["contribution"])
    drags = [f for f in ranked if f["contribution"] < 0]
    drags.sort(key=lambda f: f["contribution"])

    acct_totals = {}
    for f in funds.values():
        for acct, v in f["accounts"].items():
            t = acct_totals.setdefault(acct, {"mv0": 0.0, "mv1": 0.0,
                                              "contribution": 0.0})
            t["mv0"] += v["mv0"]
            t["mv1"] += v["mv1"]
            if v["contribution"] is not None:
                t["contribution"] += v["contribution"]
    for t in acct_totals.values():
        t["mv0"] = round(t["mv0"], 2)
        t["mv1"] = round(t["mv1"], 2)
        t["contribution"] = round(t["contribution"], 2)

    ranked_total = round(sum(f["contribution"] for f in ranked), 2)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M"),
        "month": period_month,
        "start_date": start,
        "end_date": end,
        "summary": {
            "funds": len(funds),
            "ranked": len(ranked),
            "contributors": len(contributors),
            "drags": len(drags),
            "new": sorted(f["code"] for f in funds.values() if f["status"] == "new"),
            "closed": sorted(f["code"] for f in funds.values() if f["status"] == "closed"),
            "unestimated": unestimated,
            "total_contribution": ranked_total,
            "total_delta_mv": round(sum(f["delta_mv"] for f in funds.values()), 2),
            "total_mv0": round(sum(f["mv0"] for f in funds.values()), 2),
            "total_mv1": round(sum(f["mv1"] for f in funds.values()), 2),
        },
        "account_totals": acct_totals,
        "funds": ordered,
        "top_contributors": _brief(contributors[:max(0, top)]),
        "top_drags": _brief(drags[:max(0, top)]),
        "caveats": list(CAVEATS),
    }


def _brief(items):
    return [{"code": f["code"], "name": f["name"],
             "contribution": f["contribution"], "pct_of_abs": f["pct_of_abs"],
             "period_return_pct": f["period_return_pct"], "mv1": f["mv1"],
             "accounts": sorted(f["accounts"])}
            for f in items]


# ------------------------------------------------------------------ 渲染
def _money(v, signed=True):
    if not isinstance(v, (int, float)):
        return "—"
    return f"{v:+,.2f}" if signed else f"{v:,.2f}"


def _acct_label(accts):
    return "+".join(sorted(accts)) or "—"


def render(result):
    s = result.get("summary") or {}
    head = result.get("month") or f"{result.get('start_date')} ~ {result.get('end_date')}"
    lines = [f"# fund-space 月度归因 {head}", "",
             f"- 区间：{result.get('start_date')} → {result.get('end_date')}"
             f"（相邻快照，未必正好整月）",
             f"- 估算贡献合计 **{_money(s.get('total_contribution'))} 元**｜"
             f"市值变化 {_money(s.get('total_delta_mv'))}｜"
             f"期初市值 {_money(s.get('total_mv0'), signed=False)} → "
             f"期末 {_money(s.get('total_mv1'), signed=False)}",
             f"- 覆盖：参与排名 {s.get('ranked', 0)} 只"
             f"（贡献 {s.get('contributors', 0)} / 拖累 {s.get('drags', 0)}）"
             f"｜新增 {len(s.get('new') or [])}｜清仓 {len(s.get('closed') or [])}"
             f"｜无法估算 {len(s.get('unestimated') or [])}"]
    for acct, t in sorted((result.get("account_totals") or {}).items()):
        lines.append(f"- 账户 {acct}：贡献 {_money(t.get('contribution'))}"
                     f"｜市值 {_money(t.get('mv0'), signed=False)} → "
                     f"{_money(t.get('mv1'), signed=False)}")

    def table(title, items):
        lines.extend(["", f"## {title}", ""])
        if not items:
            lines.append("- 无")
            return
        lines.append("| # | 基金 | 代码 | 估算贡献 | 区间收益≈ | 期末市值 | 账户 |")
        lines.append("|---|------|------|---------:|---------:|---------:|------|")
        for i, f in enumerate(items, 1):
            ret = f.get("period_return_pct")
            lines.append(
                f"| {i} | {str(f.get('name') or '')[:22]} | {f['code']} | "
                f"{_money(f.get('contribution'))} | "
                f"{f'{ret:+.2f}%' if isinstance(ret, (int, float)) else '—'} | "
                f"{_money(f.get('mv1'), signed=False)} | {_acct_label(f.get('accounts') or {})} |")

    table("贡献榜", result.get("top_contributors") or [])
    table("拖累榜", result.get("top_drags") or [])

    funds = result.get("funds") or []
    new = [f for f in funds if f.get("status") == "new"]
    closed = [f for f in funds if f.get("status") == "closed"]
    unest = [f for f in funds if f.get("status") == "unestimated"]
    if new or closed:
        lines.extend(["", "## 新增 / 清仓（不参与排名）", ""])
        for f in new:
            lines.append(f"- 新增 {f['code']} {str(f.get('name') or '')[:22]}"
                         f"｜期末市值 {_money(f.get('mv1'), signed=False)}")
        for f in closed:
            lines.append(f"- 清仓 {f['code']} {str(f.get('name') or '')[:22]}"
                         f"｜期初市值 {_money(f.get('mv0'), signed=False)}")
    if unest:
        lines.extend(["", "## 无法估算", ""])
        for f in unest:
            lines.append(f"- {f['code']} {str(f.get('name') or '')[:22]}（收益率缺失或 ≤ -100%）")

    lines.extend(["", "---", "口径说明："])
    lines.extend(f"- {c}" for c in result.get("caveats") or CAVEATS)
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ 落盘 / CLI
def save(result, out_dir=None):
    from . import paths
    out = Path(out_dir) if out_dir else paths.auto_output_dir()
    out.mkdir(parents=True, exist_ok=True)
    label = result.get("month") or f"{result.get('start_date')}_{result.get('end_date')}"
    md = out / f"attribution-{label}.md"
    js = out / f"attribution-{label}.json"
    md.write_text(render(result), encoding="utf-8")
    js.write_text(json.dumps(result, ensure_ascii=False, indent=1, default=str),
                  encoding="utf-8")
    return [str(md), str(js)]


def emit(result, json_flag=False, md_path=None, save_flag=False):
    lines = []
    if md_path:
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(render(result))
        lines.append(f"已写入 {md_path}")
    if save_flag:
        lines.extend(f"已写入 {p}" for p in save(result))
    for msg in lines:
        print(msg, file=sys.stderr)
    if json_flag:
        print(json.dumps(result, ensure_ascii=False, indent=1, default=str))
    else:
        print(render(result))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="attribution.py",
        description="月度归因：各基金贡献/拖累榜（快照口径，估算）")
    ap.add_argument("--month", default=None, help="YYYY-MM，默认最新快照所在月")
    ap.add_argument("--start", default=None, help="期初快照日 YYYY-MM-DD（与 --end 同用）")
    ap.add_argument("--end", default=None, help="期末快照日 YYYY-MM-DD")
    ap.add_argument("--top", type=int, default=TOP_N, help=f"榜单条数（默认 {TOP_N}）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--save", action="store_true",
                    help="写 03-分析与复盘/auto/attribution-*.{md,json}")
    args = ap.parse_args(argv)
    try:
        result = build(month=args.month, start=args.start, end=args.end, top=args.top)
    except Exception as e:
        print(f"归因失败：{e}", file=sys.stderr)
        return 2
    return emit(result, json_flag=args.json, save_flag=args.save)


if __name__ == "__main__":
    raise SystemExit(main())
