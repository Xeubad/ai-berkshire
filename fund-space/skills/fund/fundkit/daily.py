#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""daily — 每日一键流程：体检 + 决策卡 + 一页式 Markdown 报告

设计
----
`check` 与 `brief` 原本各拉一遍全量行情/持仓。daily 先 collect 一次，
brief 与 check 共用同一个 bundle（含净值质量评估），避免重复取数。

输出
----
  --json        合并 JSON：{schema_version, generated_at, ok, market, check, brief}
  默认          一页式 Markdown（可直接贴进复盘）
  --md PATH     额外写 Markdown 文件
  --save        写 03-分析与复盘/auto/daily-YYYY-MM-DD.{md,json}
  退出码        0 = 体检通过；1 = 存在 freeze / 过期 / 口径异常

不安装任何 launchd/系统服务；cron 示例见
skills/fund/references/daily-automation.md。

CLI:
    python3 daily.py --no-news --save
    python3 daily.py --json
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

SCHEMA_VERSION = 1


# ------------------------------------------------------------------ 取数聚合
def _market_digest(mkt):
    a = {x.get("name"): x for x in (mkt.get("indices") or {}).get("a") or []}
    keep = ("上证指数", "深证成指", "创业板指", "科创50")
    indices = [{"name": n, "price": a[n].get("price"), "chg_pct": a[n].get("chg_pct")}
               for n in keep if n in a]
    to = mkt.get("turnover") or {}
    br = mkt.get("breadth") or {}
    sec = mkt.get("sectors") or {}
    return {
        "indices": indices,
        "total_turnover_yi": to.get("total_turnover_yi"),
        "advance_ratio_pct": br.get("advance_ratio_pct"),
        "gainers": [{"name": x.get("name"), "chg_pct": x.get("chg_pct")}
                    for x in (sec.get("gainers") or [])[:3]],
        "losers": [{"name": x.get("name"), "chg_pct": x.get("chg_pct")}
                   for x in (sec.get("losers") or [])[:2]],
        "stale": [w.get("block") for w in (mkt.get("stale_warnings") or [])],
        "errors": list((mkt.get("errors") or {}).keys()),
    }


def run(snapshot_date=None, theme=None, no_news=False, apply=False,
        no_quality=False, bundle=None):
    """跑一次完整链路，返回合并报告。bundle 可注入，供离线测试与复用。

    真实取数时附带最近一个月的归因摘要（attribution）；注入 bundle 时
    不重读账本，attribution 置 None。归因失败不影响日报，只记 error。
    """
    from . import cli

    fresh = bundle is None
    if fresh:
        bundle = cli.collect(snapshot_date=snapshot_date, theme=theme or "",
                             with_news=not no_news)
    brief, bundle = cli._build_brief(snapshot_date=snapshot_date, theme=theme,
                                     no_news=no_news, apply=apply,
                                     no_quality=no_quality, bundle=bundle)
    check = cli._check_report(bundle=bundle,
                              quality=brief.get("data_quality"))
    attribution = None
    if fresh:
        try:
            from . import attribution as attr
            attribution = attr.build()
        except Exception as e:  # 归因是附加信息，失败不阻断日报
            attribution = {"schema_version": 1, "error": str(e)[:160]}
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M"),
        "ok": bool(check.get("ok")),
        "market": _market_digest(bundle.get("market") or {}),
        "check": check,
        "brief": brief,
        "attribution": attribution,
    }


# ------------------------------------------------------------------ 格式化
def _m(v):
    return f"¥{v:,.0f}" if isinstance(v, (int, float)) else "—"


def _p(v, sign=True):
    if not isinstance(v, (int, float)):
        return "—"
    return f"{v:+.2f}%" if sign else f"{v:.2f}%"


def _n(v, digits=2, unit=""):
    return f"{v:.{digits}f}{unit}" if isinstance(v, (int, float)) else "—"


def _sgn(v):
    return f"{v:+,.0f}" if isinstance(v, (int, float)) else "—"


def _uns(v):
    return f"{v:,.0f}" if isinstance(v, (int, float)) else "—"


# ------------------------------------------------------------------ Markdown
def render_markdown(report):
    b = report.get("brief") or {}
    c = report.get("check") or {}
    mkt = report.get("market") or {}
    day = (report.get("generated_at") or b.get("as_of") or "")[:10]
    lines = [f"# fund-space 每日报告 {day}", "",
             f"> 生成 {report.get('generated_at')}｜结果 "
             f"**{'通过' if report.get('ok') else '存在告警'}**", "",
             "## 一句话", "", f"**{b.get('one_liner') or '—'}**", "",
             "## 数据质量"]

    q = b.get("data_quality") or {}
    sm = q.get("summary") or {}
    lines.append(f"- 净值质量 **{(q.get('status') or '—').upper()}**："
                 f"{sm.get('funds', 0)} 只（ok {sm.get('ok', 0)} / warn {sm.get('warn', 0)}"
                 f" / freeze {sm.get('freeze', 0)}）")
    if sm.get("frozen_codes"):
        lines.append("- 冻结：" + "、".join(sm["frozen_codes"]) + "（暂缓下单，先人工核对）")
    for d in (sm.get("degraded") or [])[:3]:
        lines.append(f"- 降级：{d}")
    dh = b.get("data_health") or {}
    lines.append(f"- 净值日至 {dh.get('nav_date') or '—'}｜快照 "
                 f"{dh.get('snapshot_date') or '—'}｜行情过期 "
                 f"{len(dh.get('stale') or [])} 项｜异常 {len(dh.get('errors') or {})} 项"
                 f"｜取数降级 {len(dh.get('nav_degraded') or [])} 项")
    for msg in (dh.get("nav_degraded") or [])[:3]:
        lines.append(f"- 取数降级：{msg}")

    at = report.get("attribution") or {}
    if at.get("error"):
        lines.extend(["", "## 月度归因", f"- 不可用：{at['error']}"])
    elif at.get("start_date"):
        s = at.get("summary") or {}
        head = at.get("month") or f"{at.get('start_date')} → {at.get('end_date')}"
        lines.extend(["", "## 月度归因"])
        lines.append(f"- {head}（{at.get('start_date')} → {at.get('end_date')}）"
                     f"估算贡献 {_sgn(s.get('total_contribution'))} 元"
                     f"｜市值 {_uns(s.get('total_mv0'))} → {_uns(s.get('total_mv1'))}"
                     f"｜排名 {s.get('ranked', 0)} 只")
        for tag, items in (("贡献", at.get("top_contributors")),
                           ("拖累", at.get("top_drags"))):
            items = items or []
            if items:
                txt = "、".join(
                    f"{str(x.get('name') or x['code'])[:12]} {_sgn(x.get('contribution'))}"
                    for x in items[:3])
                lines.append(f"- {tag} Top{len(items[:3])}：{txt}")
        lines.append("- 口径：成本反推估算（申赎/清仓另计），明细 `attribution --json`")

    lines.append("")
    lines.append("## 市场")
    if mkt.get("indices"):
        lines.append("- " + "｜".join(
            f"{x['name']} {_n(x.get('price'))} {_p(x.get('chg_pct'))}"
            for x in mkt["indices"]))
    else:
        lines.append("- 指数未覆盖")
    to = mkt.get("total_turnover_yi")
    lines.append(f"- 成交 {_n(to / 1e4, 2, '万亿') if isinstance(to, (int, float)) else '未覆盖'}"
                 f"｜宽度 {_n(mkt.get('advance_ratio_pct'), 1, '%')}")
    if mkt.get("gainers") or mkt.get("losers"):
        gs = " ".join(f"{x['name'][:6]}{_p(x.get('chg_pct'))}" for x in mkt.get("gainers") or [])
        ls = " ".join(f"{x['name'][:6]}{_p(x.get('chg_pct'))}" for x in mkt.get("losers") or [])
        lines.append(f"- 领涨 {gs or '—'}｜领跌 {ls or '—'}")

    for acct in ("A", "B"):
        a_ = (b.get("accounts") or {}).get(acct)
        if not a_:
            continue
        lines.append("")
        lines.append(f"## {acct} 账户")
        day_pnl = a_.get("day_pnl")
        day_s = (f"｜较快照 {day_pnl:+,.0f}（{_p(a_.get('day_pnl_pct'))}）"
                 if isinstance(day_pnl, (int, float)) else "")
        lines.append(f"- 市值 {_m(a_.get('mv_current') or a_.get('mv_total'))}"
                     f"｜现金 {_m(a_.get('cash'))}（{_n(a_.get('cash_pct'), 1, '%')}）"
                     f"｜加权 {_p(a_.get('weighted_ret'))}{day_s}")
        buckets = a_.get("buckets") or []
        if buckets:
            lines.append("- 桶：" + "｜".join(
                f"{x['bucket'].replace('仓', '')} {x['actual_pct']:.0f}/{x['target_pct']:.0f}%"
                for x in buckets))
        g = (b.get("guard") or {}).get(acct) or {}
        if g:
            lines.append(f"- 权益暴露 {_n(g.get('risk_pct'), 1, '%')}｜守卫 "
                         f"{'已激活' if g.get('armed') else '未激活'}")
        ns = a_.get("nearest_stop") or []
        if ns:
            s0 = ns[0]
            lines.append(f"- 最近止损 {s0['name']} {_p(s0.get('ret'))}"
                         f"（距 {s0['dist_to_stop_pp']:+.2f}pp·{s0['level']}"
                         f"{'·判定冻结' if s0.get('judge_frozen') else ''}）")

    lines.append("")
    lines.append("## 操作与禁做")
    acts = b.get("actions") or []
    if not acts:
        lines.append("- 无已确认操作")
    for x in acts:
        lines.append(f"- [{x.get('acct')}] {x.get('action')} {x.get('target')}"
                     f"｜{_m(x.get('amount'))}｜{x.get('status', '待复核')}"
                     f"｜净值 {x.get('nav_date') or '未覆盖'}")
    for f in b.get("forbidden") or []:
        lines.append(f"- 禁做：{f}")

    e = b.get("entry") or {}
    if e.get("conditions"):
        cond = " ".join(
            f"{x['no']}{'✓' if x.get('met') else ('✗' if x.get('met') is False else '?')}"
            for x in e["conditions"])
        lines.append("")
        lines.append("## 入场条件")
        lines.append(f"- {cond}｜自动项命中 {e.get('hit')}/{e.get('auto_cov')}"
                     f"｜第一批 {'可启动' if e.get('first_batch_ready') else '不可启动'}")

    t = b.get("thesis") or {}
    if t.get("available"):
        lines.append("")
        lines.append("## 判断台账")
        lines.append(f"- 命中 {len(t.get('fired') or [])}"
                     f"｜最近待办 {len(t.get('pending_actions') or [])}")
        for f_ in (t.get("fired") or [])[:3]:
            lines.append(f"- ⚑ {f_.get('trigger')} {str(f_.get('desc') or '')[:40]}")

    lines.append("")
    lines.append("## 体检摘要")
    st = c.get("sections") or {}
    lines.append(f"- 行情源 {'通过' if (st.get('market') or {}).get('ok') else '异常'}"
                 f"｜策略口径 {'通过' if (st.get('strategy') or {}).get('ok') else '异常'}"
                 f"｜台账 {'存在' if (st.get('ledger') or {}).get('exists') else '缺失'}")
    for w in (c.get("warnings") or [])[:6]:
        lines.append(f"- 警告：{w}")
    for err in (c.get("errors") or [])[:6]:
        lines.append(f"- 错误：{err}")

    lines.extend(["", "---",
                  f"生成于 {report.get('generated_at')}；金额为估算，不构成投资建议；"
                  "数据口径以 `check --json` 为准。"])
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ 输出 / 落盘
def save(report, out_dir=None):
    from . import paths
    out = Path(out_dir) if out_dir else paths.auto_output_dir()
    out.mkdir(parents=True, exist_ok=True)
    day = (report.get("generated_at") or "unknown")[:10]
    md = out / f"daily-{day}.md"
    js = out / f"daily-{day}.json"
    md.write_text(render_markdown(report), encoding="utf-8")
    js.write_text(json.dumps(report, ensure_ascii=False, indent=1, default=str),
                  encoding="utf-8")
    return [str(md), str(js)]


def emit(report, json_flag=False, md_path=None, save_flag=False):
    lines = []
    if md_path:
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(render_markdown(report))
        lines.append(f"已写入 {md_path}")
    if save_flag:
        lines.extend(f"已写入 {p}" for p in save(report))
    for msg in lines:
        print(msg, file=sys.stderr)
    if json_flag:
        print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    else:
        print(render_markdown(report))
    return 0 if report.get("ok") else 1


# ------------------------------------------------------------------ CLI
def main(argv=None):
    from . import paths

    ap = argparse.ArgumentParser(prog="daily.py", description="每日一键：体检 + 决策卡 + 报告")
    ap.add_argument("--home", default=None, help="私有基金工作区根目录")
    ap.add_argument("--date", default=None, help="快照日期 YYYY-MM-DD")
    ap.add_argument("--theme", default=None, help="判定主题（默认当日最强板块）")
    ap.add_argument("--no-news", action="store_true", help="跳过新闻抓取")
    ap.add_argument("--apply", action="store_true", help="把命中的触发器写回台账")
    ap.add_argument("--no-quality", action="store_true", help="跳过净值双源互验")
    ap.add_argument("--json", action="store_true", help="输出合并 JSON")
    ap.add_argument("--md", default=None, help="另写 Markdown 到指定路径")
    ap.add_argument("--save", action="store_true",
                    help="写 03-分析与复盘/auto/daily-YYYY-MM-DD.{md,json}")
    args = ap.parse_args(argv)

    paths.set_home(args.home)
    report = run(snapshot_date=args.date, theme=args.theme, no_news=args.no_news,
                 apply=args.apply, no_quality=args.no_quality)
    return emit(report, json_flag=args.json, md_path=args.md, save_flag=args.save)


if __name__ == "__main__":
    raise SystemExit(main())
