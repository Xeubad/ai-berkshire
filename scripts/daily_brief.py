#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日 markdown 简报：跑一次 fundkit.daily，落 local/briefings/YYYY-MM-DD.{md,json}

结构（一页）：
  一句话 / 异常项 / 账户概览 / 数据健康 / 风险距离 / 入场状态 / 今日禁做 / 月度归因

用法：
  python3 scripts/daily_brief.py                  # 默认跳过新闻，写 local/briefings/
  python3 scripts/daily_brief.py --with-news      # 抓新闻（更慢、更依赖外部源）
  python3 scripts/daily_brief.py --date 2026-12-05 --out-dir local/briefings

退出码：0=体检通过；1=存在告警（简报仍会写入）；2=运行失败。
真实金额与基金代码只写 local/（.gitignore 已排除），未配置任何网络推送。
"""
import argparse
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fund-space/skills/fund"))


def _money(v):
    return f"¥{v:,.2f}" if isinstance(v, (int, float)) else "—"


def _f(v, d=2):
    return f"{v:,.{d}f}" if isinstance(v, (int, float)) else "—"


def _pct(v, d=2):
    return f"{v:+.{d}f}%" if isinstance(v, (int, float)) else "—"


def _sgn(v, d=0):
    return f"{v:+,.{d}f}" if isinstance(v, (int, float)) else "—"


def _num(v, d=0):
    return f"{v:,.{d}f}" if isinstance(v, (int, float)) else "—"


def collect_anomalies(report):
    """从 daily 报告提取需要即时提醒的异常，返回 [{kind, acct, text}]。

    覆盖：止损破线 / 回撤守卫激活 / 净值冻结 / 行情过期。
    数据源报错不在此列（属降级信息，写入数据健康段）。
    """
    b = report.get("brief") or {}
    out = []
    for acct, a in (b.get("accounts") or {}).items():
        for s in a.get("nearest_stop") or []:
            if s.get("level") != "破线":
                continue
            note = ""
            if s.get("judge_frozen"):
                note = "（判定冻结：{}，新净值后重判）".format(
                    "、".join(s.get("freeze_reasons") or ["QDII 净值滞后"]))
            dist = s.get("dist_to_stop_pp")
            dist_s = f"{dist:+.2f}pp" if isinstance(dist, (int, float)) else "—"
            out.append({"kind": "stop_breach", "acct": acct,
                        "text": f"[止损破线] {acct}·{s.get('code')} {s.get('name')}："
                                f"{_pct(s.get('ret'))}，距 {s.get('threshold_pct')}% 线 "
                                f"{dist_s}{note}"})
    for acct, g in (b.get("guard") or {}).items():
        if g.get("armed") or g.get("triggered"):
            out.append({"kind": "guard", "acct": acct,
                        "text": f"[回撤守卫] {acct} 账户已激活："
                                f"加权 {_pct(g.get('weighted_ret'))}"})
    dq = b.get("data_quality") or {}
    sm = dq.get("summary") or {}
    frozen = sm.get("frozen_codes") or (b.get("data_health") or {}).get("quality_frozen") or []
    if (dq.get("status") or "").lower() == "freeze" or (sm.get("freeze") or 0) > 0:
        out.append({"kind": "nav_freeze", "acct": "-",
                    "text": f"[净值冻结] {sm.get('freeze', len(frozen))} 只："
                            f"{'、'.join(frozen) or '见 data_quality'}"})
    stale = (b.get("data_health") or {}).get("stale") or []
    if stale:
        blocks = [w.get("block") if isinstance(w, dict) else str(w) for w in stale]
        out.append({"kind": "stale_market", "acct": "-",
                    "text": "[行情过期] " + "、".join(blocks[:5])})
    return out


def _snapshot_age(dh, generated_at):
    snap = dh.get("snapshot_date")
    if not snap or not generated_at:
        return ""
    try:
        d0 = datetime.strptime(snap[:10], "%Y-%m-%d")
        d1 = datetime.strptime(generated_at[:10], "%Y-%m-%d")
        days = (d1 - d0).days
        return f"（{days} 天前）" if days > 1 else ""
    except Exception:
        return ""


def render_briefing(report):
    """把 daily 合并报告渲染成一页简报（Markdown）。"""
    b = report.get("brief") or {}
    c = report.get("check") or {}
    dh = b.get("data_health") or {}
    dq = b.get("data_quality") or {}
    sm = dq.get("summary") or {}
    day = (report.get("generated_at") or "")[:10]
    status = "通过" if report.get("ok") else "存在告警"
    lines = [f"# fund-space 每日简报 {day}", "",
             f"> 生成 {report.get('generated_at')}｜状态 **{status}**｜"
             f"净值日 {dh.get('nav_date') or '—'}｜快照 {dh.get('snapshot_date') or '—'}"
             f"{_snapshot_age(dh, report.get('generated_at'))}", "",
             "## 一句话", "", f"**{b.get('one_liner') or '—'}**", "",
             "## 异常项", ""]

    anoms = collect_anomalies(report)
    if anoms:
        lines += [f"- {a['text']}" for a in anoms]
    else:
        lines.append("- 无止损破线 / 守卫激活 / 净值冻结 / 行情过期")
    acts = b.get("actions") or []
    if acts:
        lines.append("")
        lines.append("**建议动作**")
        for x in acts:
            lines.append(f"- [{x.get('acct')}] {x.get('action')} {x.get('target')}"
                         f"｜{_money(x.get('amount'))}｜{x.get('status') or '待复核'}"
                         f"｜净值 {x.get('nav_date') or '—'}")

    lines += ["", "## 账户概览", "",
              "| 账户 | 市值 | 现金(占比) | 加权收益 | 较快照 | 权益暴露 | 守卫 |",
              "|---|---:|---:|---:|---:|---:|---|"]
    for acct in ("A", "B"):
        a = (b.get("accounts") or {}).get(acct)
        if not a:
            continue
        g = (b.get("guard") or {}).get(acct) or {}
        day_pnl = a.get("day_pnl")
        dp = (f"{_sgn(day_pnl)}（{_pct(a.get('day_pnl_pct'))}）"
              if isinstance(day_pnl, (int, float)) else "—")
        lines.append(f"| {acct} | {_money(a.get('mv_current') or a.get('mv_total'))} | "
                     f"{_money(a.get('cash'))}（{_f(a.get('cash_pct'), 1)}%） | "
                     f"{_pct(a.get('weighted_ret'))} | {dp} | "
                     f"{_f(g.get('risk_pct'), 1)}% | "
                     f"{'已激活' if g.get('armed') else '未激活'} |")

    lines += ["", "## 数据健康", "",
              f"- 净值质量 **{(dq.get('status') or '—').upper()}**："
              f"{sm.get('funds', 0)} 只（ok {sm.get('ok', 0)} / warn {sm.get('warn', 0)}"
              f" / freeze {sm.get('freeze', 0)}）",
              f"- 净值日至 {dh.get('nav_date') or '—'}｜快照 "
              f"{dh.get('snapshot_date') or '—'}{_snapshot_age(dh, report.get('generated_at'))}"
              f"｜行情过期 {len(dh.get('stale') or [])} 项"
              f"｜异常 {len(dh.get('errors') or {})} 项"
              f"｜取数降级 {len(dh.get('nav_degraded') or [])} 项"]
    if sm.get("frozen_codes"):
        lines.append("- 冻结：" + "、".join(sm["frozen_codes"]) + "（暂缓下单，先人工核对）")
    for msg in (dh.get("nav_degraded") or [])[:3]:
        lines.append(f"- 取数降级：{msg}")
    st = c.get("sections") or {}
    mv_ok = (st.get("market") or {}).get("ok")
    lines.append(f"- 体检：行情源 {'通过' if mv_ok else '异常'}"
                 f"｜策略口径 {'通过' if (st.get('strategy') or {}).get('ok') else '异常'}"
                 f"｜台账 {'存在' if (st.get('ledger') or {}).get('exists') else '缺失'}")
    errs = dh.get("errors") or {}
    for key in list(errs)[:5]:
        first = errs[key]
        if isinstance(first, list) and first:
            first = first[0]
        lines.append(f"- 行情源异常：{key} — {str(first)[:80]}")
    for w in (c.get("warnings") or [])[:3]:
        lines.append(f"- 体检警告：{w}")

    lines += ["", "## 风险距离", ""]
    any_stop = False
    for acct in ("A", "B"):
        for s in ((b.get("accounts") or {}).get(acct) or {}).get("nearest_stop") or []:
            any_stop = True
            dist = s.get("dist_to_stop_pp")
            dist_s = f"{dist:+.2f}pp" if isinstance(dist, (int, float)) else "—"
            frozen = "·判定冻结" if s.get("judge_frozen") else ""
            lines.append(f"- [{acct}] {s.get('name')} {_pct(s.get('ret'))}"
                         f"｜距线 {dist_s}·{s.get('level')}{frozen}"
                         f"｜净值 {s.get('nav_date') or '—'}")
    if not any_stop:
        lines.append("- 无接近/破线持仓")
    for acct in ("A", "B"):
        g = (b.get("guard") or {}).get(acct) or {}
        ev = (g.get("events") or [{}])[-1].get("detail") if g.get("events") else None
        suffix = f"（{ev}）" if ev else ""
        lines.append(f"- 回撤守卫 {acct}：{'已激活' if g.get('armed') else '未激活'}{suffix}")

    e = b.get("entry") or {}
    conds = e.get("conditions") or []
    if conds:
        marks = " ".join(
            f"{x.get('no')}{'✓' if x.get('met') else ('✗' if x.get('met') is False else '?')}"
            for x in conds)
        lines += ["", "## 入场状态", "",
                  f"- {marks}｜自动项命中 {e.get('hit')}/{e.get('auto_cov')}"
                  f"｜第一批 {'可启动' if e.get('first_batch_ready') else '不可启动'}"]
        for x in conds:
            lines.append(f"- {x.get('no')} {x.get('name')}：{x.get('detail')}")
    else:
        lines += ["", "## 入场状态", "", "- 未覆盖"]

    forb = b.get("forbidden") or []
    lines += ["", "## 今日禁做", ""]
    lines += [f"- {f}" for f in forb] or ["- 无"]

    at = report.get("attribution") or {}
    lines += ["", "## 月度归因", ""]
    if at.get("error"):
        lines.append(f"- 不可用：{at['error']}")
    elif at.get("start_date"):
        s = at.get("summary") or {}
        head = at.get("month") or f"{at.get('start_date')} → {at.get('end_date')}"
        lines.append(f"- {head}（{at.get('start_date')} → {at.get('end_date')}）"
                     f"估算贡献 {_sgn(s.get('total_contribution'))} 元"
                     f"｜市值 {_num(s.get('total_mv0'))} → {_num(s.get('total_mv1'))}"
                     f"｜排名 {s.get('ranked', 0)} 只")
        for tag, items in (("贡献", at.get("top_contributors")),
                           ("拖累", at.get("top_drags"))):
            items = items or []
            if items:
                txt = "、".join(
                    f"{str(x.get('name') or x.get('code'))} {_sgn(x.get('contribution'))}"
                    for x in items[:3])
                lines.append(f"- {tag} Top{len(items[:3])}：{txt}")
        lines.append("- 口径：成本反推估算（申赎/清仓另计）")
    else:
        lines.append("- 无归因数据")

    lines += ["", "---",
              f"生成于 {report.get('generated_at')}；金额为估算，不构成投资建议；"
              "真实金额/代码仅存 local/。"]
    return "\n".join(lines) + "\n"


def build_report(snapshot_date=None, with_news=False, no_quality=False, home=None):
    """跑一次 daily；独立函数便于测试打桩。"""
    from fundkit import paths
    from fundkit import daily
    if home:
        paths.set_home(home)
    return daily.run(snapshot_date=snapshot_date, no_news=not with_news,
                     no_quality=no_quality)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="daily_brief.py",
                                 description="生成当日一页 markdown 简报（写 local/briefings/）")
    ap.add_argument("--home", default=None, help="私有基金工作区根目录")
    ap.add_argument("--date", default=None, help="快照日期 YYYY-MM-DD（默认最新）")
    ap.add_argument("--out-dir", default=str(ROOT / "local/briefings"),
                    help="输出目录（默认 local/briefings）")
    ap.add_argument("--with-news", action="store_true", help="抓新闻（默认跳过）")
    ap.add_argument("--no-quality", action="store_true", help="跳过净值双源互验（更快）")
    args = ap.parse_args(argv)

    try:
        report = build_report(snapshot_date=args.date, with_news=args.with_news,
                              no_quality=args.no_quality, home=args.home)
    except Exception:
        print("简报生成失败：", file=sys.stderr)
        traceback.print_exc()
        return 2

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    day = (report.get("generated_at") or datetime.now().strftime("%Y-%m-%dT%H:%M"))[:10]
    md = out / f"{day}.md"
    js = out / f"{day}.json"
    md.write_text(render_briefing(report), encoding="utf-8")
    js.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str),
                  encoding="utf-8")
    print(f"已写入 {md}")
    print(f"已写入 {js}")
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
