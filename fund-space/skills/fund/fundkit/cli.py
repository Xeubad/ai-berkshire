#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fundkit — 基金组合确定性决策引擎（唯一入口）

设计目标（2026-11 合并多个脚本时确立）
------------------------------------------------
合并前：9 个脚本、5 种命令行风格，要出一份日报得记住 8 条命令、
在 prompt 里人工拼 8 段 JSON —— 「东一点西一点」的技术根因在数据层，不在文档层。

合并后：只需要记住一条 `run.py brief`。

子命令
------
  brief     一键决策卡：时间门→持仓→回撤守卫→台账→行情→新闻→归因→入场条件
            输出单一决策对象（--json）+ ≤25 行中文简报（默认）
  how       金额级调仓表：每个账户每个桶，差多少钱、该买还是该卖
  watch     止损距离排行榜（含 QDII 冻结标记）
  entry     A股入场四条件判定
  why       今日涨跌归因
  scan      八维扫描明细
  pick      新建仓选品（不选已持有）
  check     数据健康度 + 口径一致性体检（--json 输出 schema_version=1）
  daily     每日一键：check + brief + 一页式 Markdown（cron 友好）

  position / market / news / thesis / guard / clock / screen / map
            薄封装，直接透传各 core 模块的原生命令

铁律
----
1. 本文件**不做买卖判断**，只聚合 core 里已经规则化的判定，再排版。
   任何需要主观判断的地方，输出「待解读」而不是编一个数。
2. 所有取数走 core，不得在本文件手写 URL。
3. 拿不到数据一律写「未覆盖」，绝不估算。
"""

import argparse
import json
import os
import sys
from datetime import datetime

from . import paths

SCHEMA_VERSION = 1


# ------------------------------------------------------------------ 工具
def _load_strategy():
    with open(paths.strategy_path(), encoding="utf-8") as f:
        return json.load(f)


def _pct(v, digits=2, sign=True):
    if v is None:
        return "—"
    return f"{v:+.{digits}f}%" if sign else f"{v:.{digits}f}%"


def _money(v):
    if v is None:
        return "—"
    return f"¥{v:,.0f}"


def _num(v, digits=2, unit=""):
    if v is None:
        return "—"
    return f"{v:.{digits}f}{unit}"


# ------------------------------------------------------------------ 数据聚合
def collect(snapshot_date=None, theme="机器人", with_news=True):
    """跑完整链路，只拉一次行情，供所有子命令复用。"""
    from . import session_clock as sc
    from . import position as ps
    from . import market_source as ms

    now = datetime.now()
    clock = sc.build_clock(now)

    daily = ps.run(snapshot_date=snapshot_date)
    mkt = ms.run("all")

    news = {}
    if with_news:
        try:
            from . import news_source as ns
            news = ns.macro()
        except Exception as e:
            news = {"error": str(e)[:120]}

    out = {"now": now, "clock": clock, "daily": daily, "market": mkt, "news": news,
           "theme": theme}
    return out


def _guard(daily):
    from . import drawdown_guard as dg
    strategy = _load_strategy()
    cfg = strategy.get("account_drawdown_control") or {}
    if not cfg.get("enabled"):
        return {"enabled": False, "accounts": []}
    state_path = str(paths.resolve(cfg["state_file"]))
    state = {}
    if os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    if not state:
        state = dg.build_state(cfg, list(daily["accounts"].keys()))
    now = datetime.now().strftime("%Y-%m-%dT%H:%M")
    rows = dg.evaluate(cfg, state, daily, now)
    return {"enabled": True, "config_version": cfg.get("version"),
            "as_of": now, "accounts": rows}


def _thesis(apply=False):
    from . import thesis_check as tc
    if not paths.ledger_path().exists():
        return {"available": False}
    with open(paths.ledger_path(), encoding="utf-8") as f:
        ledger = json.load(f)
    metrics, err = tc.collect_metrics()
    fired, near, skipped = tc.evaluate(ledger, metrics, apply=apply)
    if apply and fired:
        ledger["updated_at"] = datetime.now().strftime("%Y-%m-%dT%H:%M")
        with open(paths.ledger_path(), "w", encoding="utf-8") as f:
            json.dump(ledger, f, ensure_ascii=False, indent=2)
    pending = [p for p in ledger.get("pending_actions", []) if p.get("status") != "已执行"]
    return {"available": True, "metrics": metrics, "errors": err,
            "fired": fired, "near": near[:5], "skipped": skipped,
            "pending_actions": pending}


def _brief(mkt, news, daily, theme):
    from . import market_brief as mb
    holdings = daily.get("accounts") or {}
    by_acct = {k: v.get("positions", []) for k, v in holdings.items()}
    return mb.build(theme=theme, mkt=mkt, news=news,
                    holdings_by_acct=by_acct,
                    snap_date=daily.get("snapshot_date"),
                    strategy=_load_strategy())


# ------------------------------------------------------------------ 入场四条件
# 默认阈值 = 原硬编码口径，保证未配置策略 entry_rules 时行为不变。
DEFAULT_ENTRY_RULES = {
    "volume": {"avg_days": 20, "max_ratio_pct": 75.0, "consecutive_days": 3},
    "price": {"sh_range": [3300.0, 3400.0], "cyb_range": [2100.0, 2300.0]},
    "structure": {"dividend_vs_ma250_max_pct": -3.0},
    "external": {"note": "当期利率预期/政策落地需核对当前台账与官方公告，脚本不猜"},
}


def _entry_rules(strategy=None):
    """合并策略.json 的 entry_rules 与默认值，非法字段回退默认并给出警告。

    返回 (rules, warnings)。量能参考窗口沿用原口径：最后一日之前的 avg_days 日。
    """
    warnings = []
    if strategy is None:
        try:
            strategy = _load_strategy()
        except Exception as e:
            warnings.append(f"策略.json 不可读（{str(e)[:50]}），入场条件用默认值")
            strategy = {}
    raw = (strategy or {}).get("entry_rules") or {}
    if not isinstance(raw, dict):
        warnings.append("entry_rules 不是对象，整体用默认值")
        raw = {}

    def _num(section, key, cast=float, minimum=None):
        default = DEFAULT_ENTRY_RULES[section][key]
        val = (raw.get(section) or {}).get(key, default)
        try:
            num = cast(val)
        except (TypeError, ValueError):
            warnings.append(f"entry_rules.{section}.{key}={val!r} 非法，用默认 {default}")
            return default
        if minimum is not None and num < minimum:
            warnings.append(f"entry_rules.{section}.{key}={val!r} 小于 {minimum}，用默认 {default}")
            return default
        return num

    def _range(section, key):
        default = DEFAULT_ENTRY_RULES[section][key]
        val = (raw.get(section) or {}).get(key, default)
        ok = (isinstance(val, (list, tuple)) and len(val) == 2
              and all(isinstance(x, (int, float)) for x in val) and val[0] < val[1])
        if not ok:
            warnings.append(f"entry_rules.{section}.{key}={val!r} 非法，用默认 {default}")
            return list(default)
        return [float(val[0]), float(val[1])]

    rules = {
        "volume": {
            "avg_days": _num("volume", "avg_days", cast=int, minimum=2),
            "max_ratio_pct": _num("volume", "max_ratio_pct", minimum=1.0),
            "consecutive_days": _num("volume", "consecutive_days", cast=int, minimum=1),
        },
        "price": {"sh_range": _range("price", "sh_range"),
                  "cyb_range": _range("price", "cyb_range")},
        "structure": {"dividend_vs_ma250_max_pct":
                      _num("structure", "dividend_vs_ma250_max_pct")},
        "external": {"note": str((raw.get("external") or {}).get("note")
                                 or DEFAULT_ENTRY_RULES["external"]["note"])},
    }
    return rules, warnings


def entry_conditions(mkt=None, strategy=None, turnover=None, metrics=None):
    """A股入场四条件（口径见 references/decision-workflow.md §5，阈值来自策略.json entry_rules）。

    ① 量能：成交额 ≤ 20 日均量的 75%，且连续 3 日不创新低（均可配置）
    ② 价格：上证 3300~3400 或 创业板 2100~2300（可配置）
    ③ 结构：中证红利跌破年线 3% 以上（可配置）
    ④ 外部：12 月加息预期 <50%（需人工输入，脚本不猜）
    turnover/metrics 可注入，供离线测试；默认联网取数。
    """
    from . import market_source as ms

    rules, rule_warnings = _entry_rules(strategy)
    vol_rule = rules["volume"]
    last_n = vol_rule["consecutive_days"]

    rows = []
    if mkt is None:
        mkt = ms.run("indices")

    # ① 量能
    vol_ok, vol_detail = None, "数据未更新"
    try:
        if turnover is None:
            turnover = ms.fetch_turnover_yoy(days=vol_rule["avg_days"] + last_n + 2)
        hist = (turnover or {}).get("daily") or []
        amts = [r for r in hist if r.get("total_yi")]
        need = vol_rule["avg_days"] + 1
        if len(amts) >= max(need, last_n):
            ref = sum(x["total_yi"] for x in amts[-need:-1]) / float(vol_rule["avg_days"])
            last = [x["total_yi"] for x in amts[-last_n:]]
            thr = ref * vol_rule["max_ratio_pct"] / 100.0
            vol_ok = all(a <= thr for a in last)
            vol_detail = (f"{vol_rule['avg_days']}日均量 {ref/1e4:.2f}万亿×"
                          f"{vol_rule['max_ratio_pct']:.0f}%={thr/1e4:.2f}万亿；"
                          f"近{last_n}日 {[round(a/1e4,2) for a in last]}万亿")
        elif amts:
            vol_detail = (f"日线不足 {need} 根（仅 {len(amts)}），"
                          f"无法算 {vol_rule['avg_days']} 日均量")
        else:
            vol_detail = "日线取数失败（0 行），本轮无法判断量能"
    except Exception as e:
        vol_detail = f"取数失败：{str(e)[:60]}"
    rows.append({"no": "①", "name": "量能", "met": vol_ok, "detail": vol_detail})

    # ② 价格
    price_ok, price_detail = None, "数据未更新"
    try:
        a = {x["name"]: x for x in (mkt.get("indices", {}).get("a") or [])}
        sh, cyb = a.get("上证指数", {}), a.get("创业板指", {})
        sh_p, cyb_p = sh.get("price"), cyb.get("price")
        sh_lo, sh_hi = rules["price"]["sh_range"]
        cyb_lo, cyb_hi = rules["price"]["cyb_range"]
        hit_sh = sh_p is not None and sh_lo <= sh_p <= sh_hi
        hit_cyb = cyb_p is not None and cyb_lo <= cyb_p <= cyb_hi
        price_ok = True if hit_sh or hit_cyb else (
            False if sh_p is not None and cyb_p is not None else None)
        price_detail = (f"上证 {_num(sh_p)}（{'✓在' if hit_sh else '✗不在'}"
                        f"{sh_lo:.0f}~{sh_hi:.0f}）"
                        f"｜创业板 {_num(cyb_p)}（{'✓在' if hit_cyb else '✗不在'}"
                        f"{cyb_lo:.0f}~{cyb_hi:.0f}）")
    except Exception as e:
        price_detail = f"取数失败：{str(e)[:60]}"
    rows.append({"no": "②", "name": "价格", "met": price_ok, "detail": price_detail})

    # ③ 结构（红利 vs 年线）
    struct_ok, struct_detail = None, "数据未更新"
    try:
        if metrics is None:
            from . import thesis_check as tc
            metrics, _ = tc.collect_metrics()
        dv = (metrics or {}).get("dividend_vs_ma250")
        thr_dv = rules["structure"]["dividend_vs_ma250_max_pct"]
        if dv is not None:
            struct_ok = dv <= thr_dv
            struct_detail = (f"中证红利距年线 {dv:+.2f}%"
                             f"（跌破 {abs(thr_dv):g}% 才算强势股杀跌到位）")
        else:
            struct_detail = "红利年线偏离取不到"
    except Exception as e:
        struct_detail = f"取数失败：{str(e)[:60]}"
    rows.append({"no": "③", "name": "结构", "met": struct_ok, "detail": struct_detail})

    rows.append({"no": "④", "name": "外部", "met": None,
                 "detail": rules["external"]["note"]})

    auto = [r for r in rows if r["met"] is not None]
    hit = sum(1 for r in auto if r["met"])
    technical_ready = bool(rows[0]["met"]) and bool(rows[1]["met"])
    # 当前尚未实现“不创新低”，价位与时点也不等于下单许可。
    blockers = ["指数不创新低条件尚未自动覆盖",
                "入场阈值为策略.json entry_rules（缺省 3300~3400/2100~2300、量能 75%），"
                "改动须与当前策略或台账核对",
                "数据时效、账户守卫、实际现金及执行记录须复核"]
    return {"conditions": rows, "auto_cov": len(auto), "hit": hit,
            "technical_ready": technical_ready, "first_batch_ready": False,
            "blockers": blockers, "rules": rules, "rule_warnings": rule_warnings,
            "note": "自动项仅供观察；" + "；".join(blockers) + "。核验后由解读层给出分账户方案。"}


# ------------------------------------------------------------------ 决策对象
def decide(bundle, guard, thesis, mb, entry):
    """把各模块的判定合成一个决策对象。不新增判断，只做归并。"""
    from . import position as ps
    daily = bundle["daily"]
    strategy = _load_strategy()
    accts = {}

    for acct, info in (daily.get("accounts") or {}).items():
        positions = info.get("positions") or []
        stops = []
        limits = strategy["accounts"][acct]["limits"]
        for p in positions:
            state = ps.stop_state(p, limits)
            d2s = state["distance_pp"]
            if state["exempt"] or d2s is None:
                continue
            if state["breached"]:
                level = "破线"
            elif d2s <= strategy["alerts"]["L1_near_stop_loss_pp"]:
                level = "接近"
            else:
                continue
            stops.append({"code": p["code"], "name": p["name"],
                          "ret": p.get("est_ret"), "dist_to_stop_pp": round(d2s, 2),
                          "level": level, "is_qdii": p.get("is_qdii"),
                          "judge_frozen": state["frozen"], "freeze_reasons": state["reasons"],
                          "threshold_pct": state["threshold_pct"],
                          "amount": p.get("cur_mv"), "nav_date": p.get("nav_date")})
        stops.sort(key=lambda x: x["dist_to_stop_pp"])

        accts[acct] = {
            "label": info.get("label"),
            "capital": info.get("capital"),
            "mv_total": info.get("mv_total"),
            "mv_current": info.get("mv_current"),
            "total_assets": info.get("total_assets"),
            "day_pnl": info.get("day_pnl"),
            "day_pnl_pct": info.get("day_pnl_pct"),
            "cash": info.get("cash"),
            "cash_pct": info.get("cash_pct"),
            "weighted_ret": info.get("weighted_ret"),
            "buckets": info.get("buckets") or [],
            "a_share_pct": info.get("a_share_pct"),
            "nearest_stop": stops[:3],
            "stop_breached": [s for s in stops if s["level"] == "破线"],
        }

    # 账户级回撤
    guard_by_acct = {}
    for r in (guard.get("accounts") or []):
        guard_by_acct[r["account"]] = r

    # ---- 行动清单（只从既有判定推导，不新造规则）
    actions, forbidden = [], []
    for acct, a in accts.items():
        for s in a["stop_breached"]:
            frozen = s["judge_frozen"]
            reason = (f"收益率 {s['ret']:+.2f}% ≤ 策略止损线 {s['threshold_pct']:.0f}%")
            reason += ("；" + "；".join(s["freeze_reasons"]) + "，更新后重判"
                       if frozen else "；按纪律赎回，提交前核对持有份额与赎回费")
            actions.append({
                "acct": acct, "action": "等待净值确认" if frozen else "赎回",
                "code": s["code"], "target": s["name"],
                "amount": None if frozen else s["amount"], "nav_date": s["nav_date"],
                "status": "判定冻结" if frozen else "待执行核对",
                "reason": reason, "urgency": "高" if frozen else "最高"})
            forbidden.append(f"{acct}：不得摊平 {s['name']}（破线标的不补仓）")

        g = guard_by_acct.get(acct)
        if g:
            for e in g.get("events", []):
                if e.get("level") in ("L2", "L3"):
                    actions.append({"acct": acct, "action": e.get("action") or e.get("type"),
                                    "target": "账户级", "reason": e.get("detail", ""),
                                    "urgency": "高"})
                    if e.get("action") == "pause_all_buy":
                        forbidden.append(f"{acct}：暂停一切买入（黄金长期定投除外）")

    # 追高禁区
    tj = (mb or {}).get("theme_judgement") or {}
    if tj.get("verdict") == "no_chase" or "不追" in str(tj.get("verdict_label") or ""):
        r0 = ((tj.get("reasons") or [""])[0]) or "触发追高禁区"
        forbidden.append(f"不追「{tj.get('theme')}」（{r0}）")

    # 入场自动项不能跳过未覆盖条件授权买入。
    if entry and not entry.get("first_batch_ready"):
        forbidden.append("A股新增买入暂缓：" + (
            "；".join(entry["blockers"]) if entry.get("blockers")
            else f"入场条件未齐（{entry.get('hit')}/{entry.get('auto_cov')} 自动项）"))

    # ---- 一句话（优先级阶梯，纯规则）
    one = _one_liner(accts, guard_by_acct, thesis, entry)
    return {"accounts": accts, "guard": guard_by_acct, "thesis": thesis,
            "actions": actions, "forbidden": forbidden, "one_liner": one,
            "entry": entry}


def _one_liner(accts, guard_by_acct, thesis, entry):
    for acct, a in accts.items():
        if any(not s["judge_frozen"] for s in a["stop_breached"]):
            return "先处理止损，其余不动。"
    for acct, g in guard_by_acct.items():
        if g.get("armed") and any(e.get("level") in ("L2", "L3") for e in g.get("events", [])):
            return f"{acct} 账户已触发回撤守卫，按守卫条款减仓/停买。"
    if (thesis or {}).get("fired"):
        return f"台账有 {len(thesis['fired'])} 条触发器命中，先复核判断再动手。"
    if entry and not entry.get("first_batch_ready"):
        return "A股入场仍需复核，暂不据此新增权益；其他资产按各自规则判断。"
    if entry and entry.get("first_batch_ready"):
        return "入场自动项已满足，复核账户守卫、现金和选品后制定首批方案。"
    return "按纪律持有，无操作。"


# ------------------------------------------------------------------ 渲染
def render_brief(d, bundle):
    clock = bundle["clock"]
    daily = bundle["daily"]
    mkt = bundle["market"]
    lines = []

    lines.append(f"═══ fund-space 日报  {clock['now']}  {clock['weekday_cn']}·"
                 f"A股{clock['markets']['A股']}｜美股{clock['markets']['美股']} ═══")

    # 数据健康度
    stale = []
    for key in ("indices", "sectors", "breadth", "turnover", "global_assets"):
        node = mkt.get(key)
        if isinstance(node, dict) and (node.get("_meta") or {}).get("stale"):
            stale.append(key)
    if mkt.get("stale_warnings"):
        stale += [w["block"] for w in mkt["stale_warnings"] if w["block"] not in stale]
    errs = list((mkt.get("errors") or {}).keys())
    nav_deg = daily.get("net_degraded") or []
    lines.append(f"数据  净值至 {daily.get('market_latest_nav_date') or '—'}"
                 f"｜快照 {daily.get('snapshot_date') or '—'}"
                 f"｜过期 {len(set(stale))}｜异常 {len(errs)}"
                 f"｜取数降级 {len(nav_deg)}"
                 + (f" ⚠ {'/'.join(sorted(set(stale)))[:60]}" if stale else ""))

    # 市场
    a = {x["name"]: x for x in (mkt.get("indices", {}).get("a") or [])}
    sh, cyb, kc = a.get("上证指数", {}), a.get("创业板指", {}), a.get("科创50", {})
    to = mkt.get("turnover") or {}
    br = mkt.get("breadth") or {}
    lines.append(f"市场  上证 {_num(sh.get('price'))} {_pct(sh.get('chg_pct'))}"
                 f"｜创业板 {_pct(cyb.get('chg_pct'))}｜科创50 {_pct(kc.get('chg_pct'))}"
                 f"｜成交 {_num(to['total_turnover_yi']/1e4, 2, '万亿') if to.get('total_turnover_yi') is not None else '未覆盖'}"
                 f"｜宽度 {_num(br.get('advance_ratio_pct'),1,'%')}")

    sec = (mkt.get("sectors") or {})
    gs = (sec.get("gainers") or [])[:3]
    ls = (sec.get("losers") or [])[:2]
    if gs:
        lines.append("板块  领涨 " + " ".join(f"{x['name'][:6]}{_pct(x['chg_pct'])}" for x in gs)
                     + "｜领跌 " + " ".join(f"{x['name'][:6]}{_pct(x['chg_pct'])}" for x in ls))
    else:
        why = (mkt.get("errors") or {}).get("sectors", "未取到")
        lines.append(f"板块  未覆盖（{str(why)[:46]}）")

    # 分账户
    for acct in ("A", "B"):
        a_ = d["accounts"].get(acct)
        if not a_:
            continue
        g = d["guard"].get(acct) or {}
        day = a_.get("day_pnl")
        day_s = (f"｜较快照 {day:+,.0f}" + f"({_pct(a_.get('day_pnl_pct'))})") if day is not None else ""
        lines.append(f"{acct}账户 市值 {_money(a_.get('mv_current') or a_['mv_total'])}"
                     f"｜现金 {_money(a_['cash'])}（{_num(a_['cash_pct'],1,'%')}，倒推待人工核对）"
                     f"｜加权 {_pct(a_['weighted_ret'])}"
                     f"{day_s}"
                     f"｜权益 {_num(g.get('risk_pct'),1,'%')}"
                     f"｜守卫 {'已激活' if g.get('armed') else '未激活'}")
        bk = "｜".join(
            f"{b['bucket'].replace('仓','')} {b['actual_pct']:.0f}/{b['target_pct']:.0f}"
            for b in a_["buckets"])
        if bk:
            lines.append(f"      桶：{bk}（实际/目标 %）")
        ns = a_["nearest_stop"]
        if ns:
            s0 = ns[0]
            lines.append(f"      最近止损 {s0['name']} "
                         f"{_pct(s0['ret'])}（距 {s0['dist_to_stop_pp']:+.2f}pp·{s0['level']}"
                         f"{'·判定冻结' if s0['judge_frozen'] else ''}）")

    # 入场条件
    e = d["entry"]
    cond = " ".join(f"{c['no']}{'✓' if c['met'] else ('✗' if c['met'] is False else '?')}"
                    for c in e["conditions"])
    lines.append(f"入场  {cond}  自动项命中 {e['hit']}/{e['auto_cov']}"
                 f"｜第一批 {'可启动' if e['first_batch_ready'] else '不可启动'}")

    # 台账
    t = d["thesis"]
    if t.get("available"):
        fired = t.get("fired") or []
        near = t.get("near") or []
        near_s = "／".join(
            f"{x.get('trigger')} 差{_num(x.get('dist_pct'),1,'%')}" for x in near[:2])
        lines.append(f"台账  命中 {len(fired)}｜最近 {near_s or '—'}"
                     + (f"｜待办 {len(t.get('pending_actions') or [])}" if t.get("pending_actions") else ""))
        for f_ in fired[:3]:
            lines.append(f"      ⚑ {f_.get('trigger')} {str(f_.get('desc') or '')[:40]}"
                         f"（现值 {_num(f_.get('current'),2)} {f_.get('op')} {_num(f_.get('target'),0)}）")

    # 操作
    acts = d["actions"]
    if not acts:
        lines.append("操作  无已确认操作")
    for x in acts:
        lines.append(f"操作  [{x['acct']}]{x['action']} {x['target']}"
                     f"｜{_money(x.get('amount'))}｜{x.get('status', '待复核')}"
                     f"｜净值 {x.get('nav_date') or '未覆盖'}｜{x['reason']}")
    if d["forbidden"]:
        lines.append("禁做  " + "；".join(d["forbidden"]))
    lines.append("执行  A股基金须交易日 15:00 前下单，逾期顺延；金额为估算，核对支付宝份额/费用。")
    lines.append(f"一句话 {d['one_liner']}")
    return "\n".join(lines)


def _held_positions(daily):
    return [p for info in (daily.get("accounts") or {}).values()
            for p in (info.get("positions") or [])]


def _build_brief(snapshot_date=None, theme=None, no_news=False, apply=False,
                 no_quality=False, bundle=None):
    """构造决策卡对象（不打印）。brief / daily 共用一个 bundle，避免重复取数。"""
    from . import data_quality as dq

    if bundle is None:
        bundle = collect(snapshot_date=snapshot_date, theme=theme or "",
                         with_news=not no_news)
    # 未指定主题时，用当日最强板块自动当主题（数据驱动，不预设）
    if not theme:
        gs = ((bundle["market"].get("sectors") or {}).get("gainers") or [])
        theme = gs[0]["name"] if gs else "半导体"
    guard = _guard(bundle["daily"])
    thesis = _thesis(apply=apply)
    entry = entry_conditions(bundle["market"])
    mb = _brief(bundle["market"], bundle["news"], bundle["daily"], theme)
    d = decide(bundle, guard, thesis, mb, entry)
    d["schema_version"] = SCHEMA_VERSION
    d["theme"] = theme
    d["as_of"] = bundle["clock"]["now"]
    d["clock"] = bundle["clock"]

    quality = dq.assess(positions=_held_positions(bundle["daily"]),
                        snapshot_date=bundle["daily"].get("snapshot_date"),
                        with_cross_source=not no_quality)
    d["data_quality"] = quality
    d["data_health"] = {
        "market_ok": bundle["market"].get("ok"),
        "stale": bundle["market"].get("stale_warnings") or [],
        "errors": bundle["market"].get("errors") or {},
        "nav_date": bundle["daily"].get("market_latest_nav_date"),
        "snapshot_date": bundle["daily"].get("snapshot_date"),
        "quality": quality["status"],
        "quality_frozen": quality["summary"]["frozen_codes"],
        "nav_degraded": bundle["daily"].get("net_degraded") or [],
    }
    if quality["status"] == "freeze":
        names = "、".join(f["code"] for f in quality["funds"] if f["status"] == "freeze")
        d["forbidden"].append(f"数据质量冻结：{names} 净值互验失败/失真，暂缓下单，先人工核对")
    d["attribution"] = (mb or {}).get("attribution")
    d["theme_judgement"] = (mb or {}).get("theme_judgement")
    return d, bundle


# ------------------------------------------------------------------ 子命令
def cmd_brief(args):
    d, bundle = _build_brief(snapshot_date=args.date, theme=args.theme,
                             no_news=args.no_news, apply=args.apply,
                             no_quality=getattr(args, "no_quality", False))
    if args.json:
        print(json.dumps(d, ensure_ascii=False, indent=1, default=str))
        return 0
    print(render_brief(d, bundle))
    return 0


def cmd_daily(args):
    """每日一键流程：体检 + 决策卡 + 一页式 Markdown。"""
    from . import daily
    rep = daily.run(snapshot_date=args.date, theme=args.theme,
                    no_news=args.no_news, apply=args.apply,
                    no_quality=getattr(args, "no_quality", False))
    return daily.emit(rep, json_flag=args.json, md_path=getattr(args, "md", None),
                      save_flag=getattr(args, "save", False))


def cmd_how(args):
    """金额级调仓表 —— 最有用的一个视图：差多少钱。"""
    from . import position as ps
    daily = ps.run(snapshot_date=args.date)
    for acct, info in (daily.get("accounts") or {}).items():
        cap = info.get("capital") or 0
        print(f"\n【{acct} 账户】本金 {_money(cap)}｜市值 {_money(info.get('mv_current'))}"
              f"｜现金 {_money(info.get('cash'))}({_num(info.get('cash_pct'),1,'%')})")
        print(f"  {'仓位':<6}{'实际':>9}{'目标':>9}{'差额':>11}  动作")
        for b in info.get("buckets") or []:
            target_amt = cap * (b.get("target_pct") or 0) / 100.0
            actual_amt = b.get("actual_amt") or 0
            diff = target_amt - actual_amt
            if abs(diff) < cap * 0.01:
                act = "保持"
            elif diff > 0:
                act = f"加 {_money(diff)}"
            else:
                act = f"减 {_money(-diff)}"
            print(f"  {b['bucket']:<6}{_num(b.get('actual_pct'),1,'%'):>9}"
                  f"{_num(b.get('target_pct'),1,'%'):>9}{_money(diff):>11}  {act}")
    print("\n注：差额按账户本金计算；现金差额为正表示需保留或增加现金；为负表示超目标现金。现金为倒推值，待人工核对；配置差额不构成操作指令。")
    return 0


def cmd_watch(args):
    from . import position as ps
    daily = ps.run(snapshot_date=args.date)
    strategy = _load_strategy()
    for acct, info in (daily.get("accounts") or {}).items():
        rows = []
        for p in info.get("positions") or []:
            state = ps.stop_state(p, strategy["accounts"][acct]["limits"])
            if state["exempt"] or state["distance_pp"] is None:
                continue
            rows.append((state["distance_pp"], p, state))
        rows.sort(key=lambda x: x[0])
        print(f"【{acct} 账户】名称 | 收益 | 距止损 | 净值日期 | 状态")
        for d2s, p, state in rows[: args.top]:
            label = "破线" if state["breached"] else (
                "接近" if d2s <= strategy["alerts"]["L1_near_stop_loss_pp"] else "安全")
            if state["frozen"]:
                label += "·判定冻结：" + "；".join(state["reasons"])
            print(f"{p['name']} | {_pct(p.get('est_ret'))} | {d2s:+.2f}pp | "
                  f"{p.get('nav_date') or '未覆盖'} | {label}")
    return 0


def cmd_entry(args):
    e = entry_conditions()
    for c in e["conditions"]:
        mark = "✓满足" if c["met"] else ("✗未满足" if c["met"] is False else "？未覆盖")
        print(f"{c['no']} {c['name']}  {mark}\n   {c['detail']}")
    print(f"\n自动项命中 {e['hit']}/{e['auto_cov']}｜第一批 {'可启动' if e['first_batch_ready'] else '不可启动'}")
    print(e["note"])
    for w in e.get("rule_warnings") or []:
        print(f"⚠ {w}")
    return 0


def cmd_why(args):
    from . import market_source as ms
    from . import market_brief as mb
    res = mb.build(args.theme, mkt=ms.run("all"))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1, default=str))
        return 0
    for dr in res["attribution"]["drivers"]:
        print(f"▸ {dr['type']}｜{dr['factor']}  ({dr['confidence']})")
        print(f"   证据: {dr['evidence']}")
        print(f"   判定: {dr['verdict']}")
    for c in res["attribution"].get("cautions") or []:
        print(f"  ⚠ {c['target']}: {c['note']}")
    return 0


def cmd_scan(args):
    """八维扫描：每维一行，给出数据源与当前读数。"""
    bundle = collect(theme=args.theme)
    mkt, daily = bundle["market"], bundle["daily"]
    thesis = _thesis()
    e = entry_conditions(mkt)

    def _find(names):
        a = {x["name"]: x for x in (mkt.get("indices", {}).get("a") or [])}
        return [(n, a.get(n)) for n in names if a.get(n)]

    dims = []
    core = _find(["上证指数", "创业板指", "科创50"])
    dims.append(("A股", "  ".join(f"{n}{_pct(x.get('chg_pct'))}" for n, x in core) or "未覆盖",
                 "market_source.indices"))

    gl = (mkt.get("global_assets") or {}).get("assets") or []
    dims.append(("全球资产", "  ".join(f"{x['name'][:4]}{_pct(x.get('chg_pct'))}" for x in gl[:5]) or "未覆盖",
                 "market_source.global"))

    nt = bundle["news"] or {}
    ty = (nt.get("treasury_yield") or {}).get("latest") or {}
    fomc_n = len(nt.get("fomc_calendar") or [])
    dims.append(("政策", f"10Y美债 {_num(ty.get('y10y'), 2, '%')}"
                         f"（{ty.get('date') or '—'}）｜2s10s {_num((nt.get('treasury_yield') or {}).get('spread_10y_2y_pp'), 2, 'pp')}"
                         f"｜FOMC {fomc_n} 项", "news_source.macro"))

    br = mkt.get("breadth") or {}
    to = mkt.get("turnover") or {}
    dims.append(("市场结构", f"宽度 {_num(br.get('advance_ratio_pct'),1,'%')}"
                             f"｜成交 {(to.get('total_turnover_yi') or 0)/1e4:.2f}万亿",
                 "market_source.breadth+turnover"))

    sec = mkt.get("sectors") or {}
    dims.append(("热点", "  ".join(f"{x['name'][:6]}{_pct(x['chg_pct'])}"
                                   for x in (sec.get("gainers") or [])[:3]) or "未覆盖",
                 "market_source.sectors"))

    senti = br.get("advance_ratio_pct")
    dims.append(("情绪", (f"上涨占比 {_num(senti,1,'%')}"
                          + ("（普涨）" if senti and senti > 70 else
                             "（分化）" if senti and senti > 40 else "（普跌）"))
                 if senti is not None else "未覆盖", "market_source.breadth"))

    flow = mkt.get("flow") if isinstance(mkt.get("flow"), dict) else None
    if not flow and args.flow:
        try:
            from . import market_source as ms
            secid = ms.SECTOR_CODE_MAP.get(args.flow, args.flow)
            flow = ms.fetch_sector_flow(secid, label=args.flow)
        except Exception as e:
            flow = {"error": str(e)[:60]}
    if flow and not flow.get("error"):
        dims.append(("主力动向",
                     f"{flow.get('name')} 净流入 {_num(flow.get('main_inflow_yi'), 2, '亿')}"
                     f"｜涨占比 {_num(flow.get('up_ratio_pct'), 1, '%')}"
                     f"｜涨停 {flow.get('limit_up_display')}",
                     "market_source.flow"))
    else:
        dims.append(("主力动向",
                     f"需指定板块：run.py scan --flow 半导体"
                     + (f"（{flow.get('error')}）" if flow and flow.get("error") else ""),
                     "market_source.flow"))

    gl_all = (mkt.get("global_assets") or {}).get("assets") or []
    oil = next((x for x in gl_all if x.get("code") == "hf_OIL"), {})
    gold = next((x for x in gl_all if x.get("code") == "hf_GC"), {})
    a50 = next((x for x in gl_all if x.get("code") == "hf_CHA50CFD"), {})
    dims.append(("战争地缘", f"布伦特 {_num(oil.get('price'))} {_pct(oil.get('chg_pct'))}"
                             f"｜黄金 {_num(gold.get('price'))} {_pct(gold.get('chg_pct'))}"
                             f"｜A50期货 {_pct(a50.get('chg_pct'))}（事件面需人工核实）",
                 "market_source.global"))

    print(f"═══ 八维扫描  {bundle['clock']['now']} ═══")
    for i, (name, val, src) in enumerate(dims, 1):
        print(f"{i}. {name:<6} {val}")
        print(f"   └ {src}")
    cond = " ".join(f"{c['no']}{'✓' if c['met'] else ('✗' if c['met'] is False else '?')}"
                    for c in e["conditions"])
    print(f"\n入场四条件 {cond}｜自动项 {e['hit']}/{e['auto_cov']}")
    return 0


def _check_report(bundle=None, quality=None):
    """体检的机器可读版本：check --json 与 daily 共用。"""
    from . import market_source as ms
    from . import position as ps
    from . import data_quality as dq

    report = {"schema_version": SCHEMA_VERSION,
              "as_of": datetime.now().strftime("%Y-%m-%dT%H:%M"),
              "ok": True, "warnings": [], "errors": [], "sections": {}}
    sections = report["sections"]

    def fail(msg):
        report["errors"].append(msg)
        report["ok"] = False

    def warn(msg):
        report["warnings"].append(msg)

    bundle = bundle or {}

    # ---- [1] 行情源
    mkt = bundle.get("market") or ms.run("all")
    sources = []
    for key in ("indices", "sectors", "breadth", "turnover", "global_assets"):
        node = mkt.get(key)
        meta = (node or {}).get("_meta") if isinstance(node, dict) else None
        if not isinstance(meta, dict):
            continue
        item = {"key": key, "stale": bool(meta.get("stale")),
                "age_hours": round((meta.get("age_seconds") or 0) / 3600, 1),
                "reason": meta.get("reason") or ""}
        sources.append(item)
        if item["stale"]:
            warn(f"{key} 行情过期：{item['reason'] or '原因未给出'}")
    a_rows = ((mkt.get("indices") or {}).get("a")) or []
    g_rows = ((mkt.get("global_assets") or {}).get("assets")) or []
    errors = {k: str(v)[:120] for k, v in (mkt.get("errors") or {}).items()}
    market_ok = bool(a_rows) and bool(g_rows) and not errors \
        and not any(s["stale"] for s in sources)
    if not a_rows or not g_rows:
        fail("A股指数或全球资产缺失")
    for k, v in errors.items():
        fail(f"行情源 {k} 报错：{v}")
    if any(s["stale"] for s in sources):
        fail("行情源存在过期项")
    sections["market"] = {"ok": market_ok, "sources": sources,
                          "indices": len(a_rows), "global_assets": len(g_rows),
                          "errors": errors}

    # ---- [2] 策略口径
    strategy = _load_strategy()
    strategy_ok = True
    accounts = []
    for acct in ("A", "B"):
        cfg = (strategy.get("accounts") or {}).get(acct) or {}
        tgt = cfg.get("tri_buckets") or {}
        item = {"account": acct, "capital": cfg.get("capital"),
                "capital_ok": bool(cfg.get("capital")), "buckets_ok": None}
        if isinstance(tgt, dict) and tgt:
            s = sum(v for v in tgt.values() if isinstance(v, (int, float)))
            if s <= 1.5:                       # 以小数存储（0.36 = 36%）
                s *= 100
            item["buckets"] = tgt
            item["bucket_sum_pct"] = round(s, 1)
            item["buckets_ok"] = abs(s - 100) < 0.5
            if not item["buckets_ok"]:
                strategy_ok = False
                fail(f"{acct} 三角目标合计 {s:.1f}% 不等于 100%")
        if not item["capital_ok"]:
            strategy_ok = False
            fail(f"{acct} 缺少 capital")
        accounts.append(item)
    g = strategy.get("account_drawdown_control") or {}
    sections["strategy"] = {"ok": strategy_ok, "accounts": accounts,
                            "guard_enabled": bool(g.get("enabled")),
                            "guard_version": g.get("version")}

    # ---- [2.1] 稳定增长规则
    sg = strategy.get("stable_growth_rules") or {}
    stable = {"present": bool(sg)}
    if not sg:
        strategy_ok = False
        fail("缺少 stable_growth_rules")
    else:
        rbc = sg.get("risk_budget") or {}
        stable["risk_budget"] = {
            "max_single_risk_contrib_pct": rbc.get("max_single_risk_contrib_pct"),
            "max_high_vol_weight_pct": rbc.get("max_high_vol_weight_pct"),
        }
        vols, missing_vol = [], []
        for acct in ("A", "B"):
            vt = ((strategy.get("accounts", {}).get(acct) or {}).get("stable_growth") or {}).get(
                "vol_target_pct")
            vols.append({"account": acct, "vol_target_pct": vt})
            if not vt:
                missing_vol.append(acct)
        stable["vol_targets"] = vols
        if missing_vol:
            strategy_ok = False
            fail(f"{'/'.join(missing_vol)} 缺少 vol_target_pct")
        tiers = ((sg.get("take_profit_ladder") or {}).get("tiers") or [])
        mono = all(tiers[i]["ret_pct"] < tiers[i + 1]["ret_pct"]
                   and tiers[i]["keep_pct"] > tiers[i + 1]["keep_pct"]
                   for i in range(len(tiers) - 1))
        stable["take_profit_tiers"] = len(tiers)
        stable["tiers_monotonic"] = mono
        if not mono:
            strategy_ok = False
            fail("止盈阶梯阈值或保留比例非单调")
        pend = sg.get("pending_confirmation") or []
        stable["pending_confirmation"] = [p.get("id", "?") for p in pend]
        dl = sg.get("decision_layer") or {}
        cd = sg.get("capital_deployment") or {}
        mtp, mfloor = rbc.get("min_trade_pct"), rbc.get("min_trade_floor_yuan")
        buf = cd.get("equity_add_vol_buffer_pp")
        stable["decision_layer"] = {"order_levels": len(dl.get("order") or []),
                                    "min_trade_pct": mtp,
                                    "min_trade_floor_yuan": mfloor,
                                    "equity_add_vol_buffer_pp": buf}
        if not dl.get("order"):
            strategy_ok = False
            fail("缺少 decision_layer：risk 不会生成订单，只会给并列建议")
        missing_keys = [k for k, v in (("min_trade_pct", mtp),
                                       ("min_trade_floor_yuan", mfloor),
                                       ("equity_add_vol_buffer_pp", buf)) if v is None]
        if missing_keys:
            strategy_ok = False
            fail("缺少参数：" + "、".join(missing_keys))
    sections["strategy"]["ok"] = strategy_ok
    sections["stable_growth"] = stable

    # ---- [3] 判断台账
    ledger = {"exists": paths.ledger_path().exists()}
    if ledger["exists"]:
        with open(paths.ledger_path(), encoding="utf-8") as f:
            lg = json.load(f)
        ledger.update({
            "theses": len(lg.get("theses", [])),
            "changes": len(lg.get("changes", [])),
            "pending": len([p for p in lg.get("pending_actions", [])
                            if p.get("status") != "已执行"]),
        })
    else:
        fail("判断台账缺失")
    sections["ledger"] = ledger

    # ---- [4] 快照一致性
    daily = bundle.get("daily") or ps.run()
    stale_pos = [p for info in (daily.get("accounts") or {}).values()
                 for p in (info.get("positions") or []) if p.get("nav_stale")]
    sections["snapshot"] = {"snapshot_date": daily.get("snapshot_date"),
                            "nav_date": daily.get("market_latest_nav_date"),
                            "stale_positions": len(stale_pos)}
    if stale_pos:
        warn(f"{len(stale_pos)} 只持仓净值滞后（QDII 正常现象，但判定会冻结）")

    # ---- [5] 净值质量（双源互验 / 陈旧度 / 异常值）
    if quality is None:
        quality = dq.assess(positions=_held_positions(daily),
                            snapshot_date=daily.get("snapshot_date"))
    sections["data_quality"] = quality
    if quality["status"] == "freeze":
        fail("净值质量 freeze：" + "、".join(quality["summary"]["frozen_codes"]))
    elif quality["status"] == "warn":
        warn("净值质量 warn：" + "、".join(quality["summary"]["warn_codes"]))
    return report


def _render_check(rep):
    from . import data_quality as dq

    s = rep["sections"]
    lines = ["═══ fund-space 体检 ═══", "", "[1] 行情源"]
    market = s.get("market") or {}
    for src in market.get("sources") or []:
        lines.append(f"  {src['key']:<14} {'⚠过期' if src['stale'] else '✓'} "
                     f"{src['age_hours']:.1f}h  {src['reason']}")
    lines.append(f"  {'A股指数':<13} {'✓' if market.get('indices') else '✗'} "
                 f"{market.get('indices', 0)} 个")
    lines.append(f"  {'全球资产':<13} {'✓' if market.get('global_assets') else '✗'} "
                 f"{market.get('global_assets', 0)} 项")
    for k, v in (market.get("errors") or {}).items():
        lines.append(f"  {k:<14} ✗ {v[:70]}")

    lines.append("")
    lines.append("[2] 策略口径")
    for item in s.get("strategy", {}).get("accounts") or []:
        if item.get("buckets"):
            lines.append(f"  {item['account']} 三角目标 {item['buckets']} "
                         f"合计 {item['bucket_sum_pct']:.1f}%  "
                         f"{'✓' if item.get('buckets_ok') else '⚠'}")
        if not item.get("capital_ok"):
            lines.append(f"  {item['account']} ⚠ 缺少 capital")
    st = s.get("strategy") or {}
    lines.append("  回撤守卫 " + (f"已启用 v{st.get('guard_version')}"
                                   if st.get("guard_enabled") else "未启用"))

    lines.append("")
    lines.append("[2.1] 稳定增长规则")
    stable = s.get("stable_growth") or {}
    if not stable.get("present"):
        lines.append("  ⚠ 缺少 stable_growth_rules")
    else:
        rbc = stable.get("risk_budget") or {}
        for v in stable.get("vol_targets") or []:
            lines.append(f"  {v['account']} 目标波动 {v.get('vol_target_pct')}%｜"
                         f"单只风险贡献上限 {rbc.get('max_single_risk_contrib_pct')}%｜"
                         f"高波动权重上限 {rbc.get('max_high_vol_weight_pct')}%")
            if not v.get("vol_target_pct"):
                lines.append(f"  ⚠ {v['account']} 缺少 vol_target_pct")
        if "take_profit_tiers" in stable:
            lines.append(f"  止盈阶梯 {stable['take_profit_tiers']} 档 "
                         f"{'✓ 单调' if stable.get('tiers_monotonic') else '⚠ 阈值或保留比例非单调'}")
        pend = stable.get("pending_confirmation") or []
        lines.append(f"  待签字 {len(pend)} 项" + (f"：{'、'.join(pend)}" if pend else ""))
        dl = stable.get("decision_layer") or {}
        if dl.get("order_levels"):
            n = dl["order_levels"]
            lines.append(f"  决策层 优先级 {n} 级（P0→P{n - 1}）"
                         f"｜最小交易额 max(¥{dl.get('min_trade_floor_yuan')}, "
                         f"本金×{dl.get('min_trade_pct')}%)"
                         f"｜加权益需波动余量 {dl.get('equity_add_vol_buffer_pp')}pp")
        else:
            lines.append("  ⚠ 缺少 decision_layer：risk 不会生成订单，只会给并列建议")
        for k in ("min_trade_pct", "min_trade_floor_yuan", "equity_add_vol_buffer_pp"):
            if dl.get(k) is None:
                lines.append(f"  ⚠ 缺少 {k}")

    lg = s.get("ledger") or {}
    lines.append("")
    lines.append("[3] 判断台账")
    if lg.get("exists"):
        lines.append(f"  论点 {lg.get('theses', 0)} 条｜变更 {lg.get('changes', 0)} 条"
                     f"｜待办 {lg.get('pending', 0)} 条")
    else:
        lines.append("  ✗ 台账缺失")

    snap = s.get("snapshot") or {}
    lines.append("")
    lines.append("[4] 快照一致性")
    lines.append(f"  快照 {snap.get('snapshot_date')}｜最新净值 {snap.get('nav_date')}")
    if snap.get("stale_positions"):
        lines.append(f"  ⚠ {snap['stale_positions']} 只持仓净值滞后"
                     f"（QDII 正常现象，但判定会冻结）")

    quality = s.get("data_quality") or {}
    if quality:
        lines.append("")
        lines.append("[5] 净值质量")
        for ln in dq.render(quality).splitlines():
            lines.append("  " + ln)

    lines.append("")
    extra = f"（警告 {len(rep.get('warnings') or [])}）" if rep.get("warnings") else ""
    lines.append("结果: " + ("通过" if rep.get("ok") else "存在告警") + extra)
    return "\n".join(lines)


def cmd_check(args):
    """体检：数据源是否新鲜 + 口径是否自洽 + 净值质量。"""
    rep = _check_report()
    if getattr(args, "json", False):
        print(json.dumps(rep, ensure_ascii=False, indent=1, default=str))
    else:
        print(_render_check(rep))
    return 0 if rep["ok"] else 1


def cmd_risk(args):
    """稳定增长曲线检查：波动预算 / 风险贡献 / 止盈阶梯 / 资金利用率。"""
    from . import risk_budget as rb
    targets = None
    if getattr(args, "vol", None):
        v = args.vol * 100 if args.vol < 1 else args.vol
        targets = {"A": v, "B": v}
    res = rb.build(snapshot_date=getattr(args, "date", None), targets=targets,
                   quick=getattr(args, "quick", False))
    res["schema_version"] = SCHEMA_VERSION
    if getattr(args, "json", False):
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print(rb.render(res))
    return 0


def cmd_attribution(args):
    """月度归因：各基金贡献/拖累榜（快照口径估算，输出 Markdown/JSON）。"""
    from . import attribution
    try:
        result = attribution.build(month=getattr(args, "month", None),
                                   start=getattr(args, "start", None),
                                   end=getattr(args, "end", None),
                                   top=getattr(args, "top", 5))
    except Exception as e:
        print(f"归因失败：{e}", file=sys.stderr)
        return 2
    return attribution.emit(result, json_flag=getattr(args, "json", False),
                            save_flag=getattr(args, "save", False))


def _passthrough(module, argv):
    """透传原生脚本 CLI（position/market/news/thesis/guard/clock/screen/map）。

    The old implementation executed ``core/module.py`` by path.  A package must
    be launched as a module so its relative imports remain valid; the package
    parent is injected into PYTHONPATH for a portable copy.
    """
    import subprocess
    stem = module[:-3] if module.endswith(".py") else module
    package_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = os.environ.copy()
    prior = env.get("PYTHONPATH")
    env["PYTHONPATH"] = package_parent + (os.pathsep + prior if prior else "")
    return subprocess.call(
        [sys.executable, "-m", f"fundkit.{stem}"] + argv,
        cwd=str(paths.home()), env=env)


# ------------------------------------------------------------------ 入口
def main():
    ap = argparse.ArgumentParser(
        prog="run.py", description="fundkit 唯一入口",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--json", action="store_true", help="输出机器可读 JSON")
        p.add_argument("--date", default=None, help="指定快照日期 YYYY-MM-DD")

    p = sub.add_parser("brief", help="一键决策卡（最常用）")
    common(p)
    p.add_argument("--theme", default=None, help="要判定的热点主题（默认取当日最强板块）")
    p.add_argument("--apply", action="store_true", help="把命中的触发器写回台账")
    p.add_argument("--no-news", action="store_true", help="跳过新闻抓取（更快）")
    p.add_argument("--no-quality", action="store_true", help="跳过净值双源互验（更快）")
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("daily", help="每日一键：体检 + 决策卡 + 一页式报告")
    common(p)
    p.add_argument("--theme", default=None, help="判定主题（默认当日最强板块）")
    p.add_argument("--no-news", action="store_true", help="跳过新闻抓取")
    p.add_argument("--apply", action="store_true", help="把命中的触发器写回台账")
    p.add_argument("--no-quality", action="store_true", help="跳过净值双源互验")
    p.add_argument("--md", default=None, help="另写 Markdown 到指定路径")
    p.add_argument("--save", action="store_true",
                   help="写 03-分析与复盘/auto/daily-YYYY-MM-DD.{md,json}")
    p.set_defaults(func=cmd_daily)

    p = sub.add_parser("how", help="金额级调仓表")
    common(p)
    p.set_defaults(func=cmd_how)

    p = sub.add_parser("watch", help="止损距离排行榜")
    common(p)
    p.add_argument("--top", type=int, default=12)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("entry", help="A股入场四条件")
    common(p)
    p.set_defaults(func=cmd_entry)

    p = sub.add_parser("why", help="今日涨跌归因")
    common(p)
    p.add_argument("--theme", default="机器人")
    p.set_defaults(func=cmd_why)

    p = sub.add_parser("scan", help="八维扫描")
    common(p)
    p.add_argument("--theme", default="机器人")
    p.add_argument("--flow", default="", help="关注板块（如 半导体）")
    p.set_defaults(func=cmd_scan)

    p = sub.add_parser("check", help="数据与口径体检")
    common(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("risk", help="稳定增长检查：波动预算/风险贡献/止盈/资金利用率")
    common(p)
    p.add_argument("--vol", type=float, default=None,
                   help="统一覆盖两账户目标波动率（0.10 或 10 均可）")
    p.add_argument("--quick", action="store_true", help="跳过规模与同指数检查（少 20+ 次网络请求）")
    p.set_defaults(func=cmd_risk)

    p = sub.add_parser("attribution", help="月度归因：各基金贡献/拖累榜")
    p.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    p.add_argument("--month", default=None, help="YYYY-MM（默认最新快照所在月）")
    p.add_argument("--start", default=None, help="期初快照日 YYYY-MM-DD（与 --end 同用）")
    p.add_argument("--end", default=None, help="期末快照日 YYYY-MM-DD")
    p.add_argument("--top", type=int, default=5, help="榜单条数（默认 5）")
    p.add_argument("--save", action="store_true",
                   help="写 03-分析与复盘/auto/attribution-*.{md,json}")
    p.set_defaults(func=cmd_attribution)

    # 透传（pick 与 screen 等价，前者是文档里的名字，后者保留兼容）
    for name, mod, hint in (
        ("position", "position.py", "持仓日报"),
        ("market", "market_source.py", "行情源"),
        ("news", "news_source.py", "新闻宏观"),
        ("thesis", "thesis_check.py", "判断台账触发器"),
        ("guard", "drawdown_guard.py", "账户级回撤守卫"),
        ("clock", "session_clock.py", "时间门"),
        ("pick", "fund_screen.py", "选品筛选（新建仓）"),
        ("screen", "fund_screen.py", "选品筛选（pick 的别名）"),
        ("map", "index_map.py", "跟踪指数映射（加 --profile 看权重股/行业）"),
        ("data-quality", "data_quality.py", "净值质量闸门（双源互验）"),
    ):
        p = sub.add_parser(name, help=f"透传：{hint}")
        p.set_defaults(passthrough=mod)

    ap.add_argument("--home", default=None,
                    help="私有基金工作区根目录（也可用 FUND_SPACE_HOME）")
    raw = list(sys.argv[1:])
    home_arg = None
    if "--home" in raw:
        i = raw.index("--home")
        if i + 1 >= len(raw):
            ap.error("--home 需要一个目录参数")
        home_arg = raw[i + 1]
        del raw[i:i + 2]
    else:
        for i, item in enumerate(list(raw)):
            if item.startswith("--home="):
                home_arg = item.split("=", 1)[1]
                del raw[i]
                break
    try:
        paths.set_home(home_arg)
    except Exception as e:
        ap.error(str(e))
    args, extra = ap.parse_known_args(raw)
    if not args.cmd:
        ap.print_help()
        return 0
    if hasattr(args, "passthrough"):
        return _passthrough(args.passthrough, extra)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
