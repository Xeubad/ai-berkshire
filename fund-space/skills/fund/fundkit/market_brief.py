#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
market_brief — 盘面归因层（确定性判定，零 token）

回答四个问题，每个答案都是**规则算出来的**，不是人临场判断的：

  Q1 今天为什么涨/跌？      → 归因分解：外部驱动 / 内部结构 / 量能配合
  Q2 这是趋势还是急涨？      → 阶段涨幅 vs 单日涨幅的背离检测
  Q3 某个热点该不该跟？      → 追高判定：位置、涨幅、风险指标、是否已有暴露
  Q4 这对我的持仓意味着什么？→ 板块联动：持仓基金跟踪指数 vs 相关板块今日涨跌

设计动机（2026-10-28 那轮分析暴露的问题）
------------------------------------------------
那一轮里，解读层手工做了 8 件本该确定性的事：
  ① 拉阶段涨幅判断"急涨 vs 趋势"
  ② 拉距高点回撤判断位置
  ③ 拉主力资金流 + 板块宽度判断"热度"
  ④ 拉全市场涨跌家数判断"普涨 vs 分化"
  ⑤ 算同口径成交额同比判断"放量 vs 缩量"
  ⑥ 查基金跟踪指数 → 映射到板块代码
  ⑦ 估算持仓基金今日净值变化 → 算"反弹后距止损线还差多少"
  ⑧ 综合判断"能不能追"

本脚本把 ①②③④⑤⑦⑧ 规则化；⑥ 由 fund-data 提供映射表。
输出是**结构化判定 + 判定依据**，不含任何主观措辞 ——
措辞由解读层（Agent）根据本脚本的判定结果来写。

CLI（本模块可独立运行；日常入口是 `python3 tools/fundkit/run.py brief`）:
    PYTHONPATH=tools python3 -m fundkit.market_brief                     # 归因 + 追高扫描（默认）
    PYTHONPATH=tools python3 -m fundkit.market_brief --theme 机器人      # 指定热点主题
    PYTHONPATH=tools python3 -m fundkit.market_brief --positions 123456,654321   # 持仓联动分析
    PYTHONPATH=tools python3 -m fundkit.market_brief --json              # 只输出 JSON

数据来源：全部经 fund-market / fund-data skill 层取数（不手写 URL）
"""

import json
import os
import sys

from . import paths

from . import market_source as ms          # noqa: E402
from . import fund_source as fs            # noqa: E402

STRATEGY = str(paths.strategy_path())

# ------------------------------------------------------------------ 判定阈值
# 全部写死在此，避免散落各处；改阈值只改这一处
TH = {
    # 急涨 vs 趋势：单日涨幅 / 阶段涨幅 的比值越大，越像"急涨"
    "spike_ratio_high": 3.0,       # 比值 > 3 → 急涨（追高警示）
    "spike_ratio_mid": 1.5,        # 比值 > 1.5 → 偏急
    # 位置：距 20 日高点越近，越"高"
    "high_position_pct": -3.0,      # 距 20 日峰 < -3% → 高位
    "low_position_pct": -15.0,     # 距 20 日峰 < -15% → 低位（超跌）
    # 追高禁区
    "chase_forbidden_daily_pct": 5.0,   # 单日涨幅 > 5% → 禁追
    "chase_forbidden_20d_pct": 15.0,   # 近 20 日 > 15% 且当日前 3 → 禁追
    "chase_1y_annual_below": 0.0,      # 近 1 年年化 < 0 → 禁追
    "chase_mdd_worse_than": -30.0,     # 1 年最大回撤 < -30% → 禁追
    # 量能
    "volume_expand_pct": 10.0,     # 同一时点成交额同比 > 10% → 放量
    # 宽度
    "breadth_strong_pct": 65.0,    # 上涨占比 > 65% → 普涨
    "breadth_weak_pct": 35.0,      # 上涨占比 < 35% → 分化
}


def load_strategy():
    try:
        with open(STRATEGY, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


# ------------------------------------------------------------------ 持仓读取
def read_latest_snapshot():
    """读记录本最新快照 → {acct: [持仓]}（只读，不写）"""
    import zipfile
    import re
    from xml.etree import ElementTree as ET

    M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    path = str(paths.holdings_path())
    if not os.path.exists(path):
        return {}, None

    def cr(ref):
        m = re.match(r"([A-Z]+)(\d+)", ref)
        return (m.group(1), int(m.group(2))) if m else (None, None)

    def cv(c, ss):
        t = c.get("t")
        v = c.find(M + "v")
        i = c.find(M + "is")
        if t == "inlineStr" and i is not None:
            return "".join(x.text or "" for x in i.iter(M + "t"))
        if t == "s" and v is not None:
            try:
                return ss[int(v.text)]
            except (ValueError, IndexError):
                return None
        return v.text if v is not None else None

    with zipfile.ZipFile(path) as z:
        try:
            ssr = ET.fromstring(z.read("xl/sharedStrings.xml"))
            ss = ["".join(t.text or "" for t in si.iter(M + "t")) for si in ssr]
        except KeyError:
            ss = []
        root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        rows = {}
        for c in root.iter(M + "c"):
            ref = c.get("r")
            if not ref:
                continue
            col, rw = cr(ref)
            val = cv(c, ss)
            if val is not None:
                rows.setdefault(rw, {})[col] = val

    buckets = {}
    for rw in sorted(rows):
        if rw < 3:
            continue
        d = rows[rw]
        date = str(d.get("A", ""))
        if not date or not date.replace(".", "").isdigit():
            continue
        try:
            buckets.setdefault(date, []).append({
                "acct": d.get("B"), "code": str(d.get("C", "")),
                "name": d.get("D"), "sector": d.get("J", "") or "",
                "mv": float(d.get("E") or 0), "ret": float(d.get("F") or 0),
            })
        except (TypeError, ValueError):
            continue
    if not buckets:
        return {}, None
    latest_key = max(buckets, key=lambda k: float(k))
    latest = _serial_to_date(latest_key)
    by_acct = {}
    for h in buckets[latest_key]:
        by_acct.setdefault(h["acct"], []).append(h)
    return by_acct, latest


def _serial_to_date(serial):
    """Excel 日期序列号 → YYYY-MM-DD。"""
    try:
        import datetime
        return (datetime.datetime(1899, 12, 30) +
                datetime.timedelta(days=int(float(serial)))).strftime("%Y-%m-%d")
    except Exception:
        return str(serial)


# ------------------------------------------------------------------ 归因：Q1
def attribute_move(mkt, news):
    """归因分解：今天为什么涨/跌。

    判定完全基于数字组合，不含主观措辞。
    """
    a_idx = mkt.get("indices", {}).get("a", [])
    us = mkt.get("indices", {}).get("us_hk", [])

    drivers = []
    cautions = []

    def g(name, field="chg_pct"):
        """取某指数/板块的今日涨幅。

        A 股指数降级到备源（腾讯/新浪）时列表里可能缺板块与红利低波这类指数，
        这时独立补取 —— 否则「风格切换」维度会整个消失。
        """
        for x in a_idx:
            if x["name"] == name:
                v = x.get(field)
                if v is not None:
                    return v
        secid = ms.SECTOR_CODE_MAP.get(name) or EXTRA_INDEX_SECID.get(name)
        if not secid:
            return None
        try:
            st = ms.stage_stats(secid, windows=(1,))
            if st:
                return st.get("today_pct") if field == "chg_pct" else None
        except Exception:
            pass
        return None

    # ① 外部驱动：美股科技
    sox = next((x for x in us if "费城" in x["name"]), None)
    ndx = next((x for x in us if "纳斯达克100" in x["name"]), None)
    dji = next((x for x in us if "道琼斯" in x["name"]), None)
    if sox and sox.get("chg_pct") is not None:
        tech_heavy = (sox["chg_pct"] - (dji["chg_pct"] if dji else 0)) > 1.5
        drivers.append({
            "type": "外部驱动",
            "factor": "美股科技股",
            "evidence": {
                "费城半导体": sox["chg_pct"], "纳斯达克100": ndx["chg_pct"] if ndx else None,
                "道琼斯": dji["chg_pct"] if dji else None,
            },
            "verdict": "美股科技显著强于大盘，属科技主导而非全面risk-on" if tech_heavy
                       else "美股涨幅结构偏均衡",
            "confidence": "high" if abs(sox["chg_pct"]) >= 1.5 else "medium",
        })

    # ② 内部结构：风格切换（成长 vs 防御）
    growth = g("创业板指")
    value = g("红利低波100")
    if growth is not None and value is not None:
        spread = growth - value
        if spread > 1.5:
            drivers.append({
                "type": "内部结构",
                "factor": "风格切换：红利/防御 → 科技成长",
                "evidence": {"创业板指": growth, "红利低波100": value, "差值pp": round(spread, 2)},
                "verdict": "资金从防御端流向成长端",
                "confidence": "high" if spread > 2.5 else "medium",
            })
        elif spread < -1.5:
            drivers.append({
                "type": "内部结构", "factor": "风格切换：科技成长 → 红利/防御",
                "evidence": {"创业板指": growth, "红利低波100": value, "差值pp": round(spread, 2)},
                "verdict": "资金从成长端流向防御端",
                "confidence": "high" if spread < -2.5 else "medium",
            })

    # ③ 量能配合
    # ⚠ 盘中**必须用同口径同时点对比**（今日累计 vs 昨日同时点）。
    #   日线口径的"今日 vs 昨日全天"在盘中必然是缩量 —— 半天比全天，
    #   会得出「较昨日缩量」的错误结论（实测 -27.4% vs 实际 +12.2% 放量）。
    it = mkt.get("intraday_same_time") or {}
    yoy = it.get("today_vs_prev_same_time_pct")
    if yoy is not None:
        drivers.append({
            "type": "量能",
            "factor": "同口径成交额同比（同一时点累计）",
            "evidence": {"今日": yoy, "口径": f"沪市 {it.get('as_of_hm')} 累计 vs 昨日同时点"},
            "verdict": "放量上涨/下跌" if yoy > TH["volume_expand_pct"]
                       else ("缩量上涨/下跌（反弹力度存疑）" if yoy < 0 else "量能平稳"),
            "confidence": "high",
            "caveat": "盘中同时点口径；收盘后应改用日线全日同比",
        })
    else:
        daily_yoy = (mkt.get("turnover_yoy") or {}).get("latest_vs_prev_pct")
        if daily_yoy is not None:
            intraday = mkt.get("is_trading_hours")
            drivers.append({
                "type": "量能", "factor": "成交额同比（日线口径）",
                "evidence": {"日线同比": daily_yoy},
                "verdict": ("⚠ 盘中数据不可比（半天 vs 全天），量能判断需收盘后重跑"
                            if intraday else "较昨日放量" if daily_yoy > 0 else "较昨日缩量"),
                "confidence": "low" if intraday else "medium",
                "caveat": "同时点成交额不可得（东财限流）" if not intraday else "盘中",
            })

    # ④ 市场宽度
    br = mkt.get("breadth") or {}
    if br.get("advance_ratio_pct") is not None:
        ratio = br["advance_ratio_pct"]
        drivers.append({
            "type": "市场宽度",
            "factor": "涨跌家数",
            "evidence": {"上涨": br.get("up"), "下跌": br.get("down"),
                         "上涨占比%": ratio},
            "verdict": "普涨格局" if ratio > TH["breadth_strong_pct"]
                       else ("分化格局" if ratio < TH["breadth_weak_pct"] else "涨跌互现"),
            "confidence": "high",
        })

    # ⑤ 宏观：美债与 FOMC
    ty = news.get("treasury_yield") or {}
    latest = ty.get("latest") or {}
    chg = ty.get("chg_vs_5d_ago_pp") or {}
    if latest.get("y10y") is not None and chg.get("y10y") is not None:
        drivers.append({
            "type": "宏观",
            "factor": "美债 10Y 收益率",
            "evidence": {"10Y": latest["y10y"], "近5日变化pp": chg["y10y"]},
            "verdict": "收益率下行，成长股估值端受益" if chg["y10y"] < 0
                       else "收益率上行，成长股估值端承压",
            "confidence": "high",
        })
    fomc = (news.get("fomc_calendar") or {}).get("next_meetings") or []
    if fomc and fomc[0].get("status") == "进行中":
        drivers.append({
            "type": "宏观",
            "factor": "FOMC 议息会议",
            "evidence": {"会议": f"{fomc[0].get('start_date')} ~ {fomc[0].get('end_date')}",
                         "状态": fomc[0].get("status")},
            "verdict": "决议窗口内，事件风险尚未落地 —— 加仓前应等决议结果",
            "confidence": "high",
            "actionable": True,
        })

    # ⚠ 警示项
    for x in a_idx:
        st = (x.get("stage") or {}).get("20d") or {}
        cum20 = st.get("cum_pct")
        today = x.get("chg_pct")
        if cum20 is not None and today is not None and cum20 < -15 and today > 3:
            cautions.append({
                "target": x["name"], "today_pct": today, "cum_20d_pct": cum20,
                "note": f"近20日 {cum20}% 后今日 +{today}%，属超跌反弹而非趋势反转",
            })

    return {"drivers": drivers, "cautions": cautions}


# ------------------------------------------------------------------ 归因：Q2 急涨 vs 趋势
def judge_trend(secid, name, mkt):
    """判定：急涨 / 趋势 / 正常波动。

    依据：单日涨幅 与 20 日累计涨幅 的比值 + 距 20 日高点的位置。
    """
    st = None
    today = None
    for x in mkt.get("indices", {}).get("a", []):
        if x.get("secid") == secid or x.get("name") == name:
            st = (x.get("stage") or {})
            today = x.get("chg_pct")
            break
    if not st or today is None:
        # 指数列表里没有（降级到备源时常见）→ 直接取该板块日线
        try:
            s = ms.stage_stats(secid, windows=(5, 20))
            st = (s or {}).get("windows") or {}
            today = (s or {}).get("today_pct")
        except Exception:
            return None

    if not st or today is None:
        return None
    d20 = st.get("20d") or {}
    cum20 = d20.get("cum_pct")
    dd = d20.get("dd_from_peak_pct")
    d5 = st.get("5d") or {}
    cum5 = d5.get("cum_pct")

    if today is None or cum20 is None:
        return None

    ratio = abs(today / cum20) if cum20 not in (0, None) and abs(cum20) > 0.5 else None

    if ratio is not None and ratio > TH["spike_ratio_high"]:
        kind, label = "spike", "急涨（单日涨幅远超阶段涨幅）"
    elif ratio is not None and ratio > TH["spike_ratio_mid"]:
        kind, label = "spike_mild", "偏急（涨幅集中于今日）"
    elif cum20 > 15:
        kind, label = "trend", "趋势性上涨（阶段涨幅持续累积）"
    elif cum20 < -15:
        kind, label = "rebound", "超跌区间（阶段跌幅深）"
    else:
        kind, label = "normal", "正常波动"

    if dd is not None:
        if dd > TH["high_position_pct"]:
            pos, pos_label = "high", "高位"
        elif dd < TH["low_position_pct"]:
            pos, pos_label = "low", "低位"
        else:
            pos, pos_label = "mid", "中位"
    else:
        pos, pos_label = "unknown", "未知"

    return {
        "name": name, "secid": secid,
        "today_pct": today, "cum_5d_pct": cum5, "cum_20d_pct": cum20,
        "dd_from_20d_peak_pct": dd,
        "spike_ratio": round(ratio, 2) if ratio else None,
        "judgement": kind, "judgement_label": label,
        "position": pos, "position_label": pos_label,
        "chase_risk": "high" if (kind in ("spike", "spike_mild") and pos == "high")
                      else ("medium" if kind in ("spike", "spike_mild") else "low"),
    }


# ------------------------------------------------------------------ 归因：Q3 追高判定
def judge_chase(theme, mkt, holdings_by_sector=None):
    """该不该跟？输出结构化判定 + 依据。

    判定维度：
      ① 位置（距 20 日高点）
      ② 涨幅结构（急涨 vs 趋势）
      ③ 风险指标（主题基金近 1 年年化 / 回撤）—— 若有该主题基金
      ④ 是否已有暴露（持仓里是否已有该方向 → 无需新建）
    """
    theme = theme or "机器人"
    secid = ms.SECTOR_CODE_MAP.get(theme)
    if not secid:
        return {"theme": theme, "verdict": "unknown", "verdict_label": "未知主题",
                "error": f"未知主题 {theme}，先用 market_source.py map 反查代码",
                "reasons": [], "evidence": []}

    trend = judge_trend(secid, theme, mkt)
    if not trend:
        return {"theme": theme, "verdict": "unknown", "verdict_label": "数据不可得",
                "error": f"{theme} 阶段数据不可得（东财限流且无缓存）。板块 K 线无备源，"
                         f"无法降级 —— 应改用已有持仓的板块做判断",
                "reasons": [], "evidence": [],
                "hint": "东财恢复后重跑即可；板块 K 线只有东财一个源"}

    flow = {}
    try:
        flow = ms.fetch_sector_flow(secid) or {}
    except Exception:
        flow = {}

    blocks = []
    verdict = "follow"
    reasons = []

    # ① 涨幅结构
    if trend["judgement"] in ("spike", "spike_mild"):
        blocks.append(f"单日 {trend['today_pct']:+.2f}% vs 近20日 {trend['cum_20d_pct']:+.2f}%，"
                      f"比值 {trend['spike_ratio']} → {trend['judgement_label']}")
        verdict = "no_chase"
        reasons.append("涨幅高度集中于单日，非趋势性")
    else:
        blocks.append(f"单日 {trend['today_pct']:+.2f}%，近20日 {trend['cum_20d_pct']:+.2f}%，"
                      f"结构为 {trend['judgement_label']}")

    # ② 位置
    dd = trend.get("dd_from_20d_peak_pct")
    if dd is not None:
        blocks.append(f"距20日高点 {dd:+.2f}% → {trend['position_label']}")
        if trend["position"] == "high" and verdict == "follow":
            verdict = "caution"
            reasons.append("处于阶段高位，追高性价比差")

    # ③ 单日涨幅硬阈值
    if abs(trend["today_pct"]) > TH["chase_forbidden_daily_pct"]:
        blocks.append(f"单日涨幅 {trend['today_pct']:+.2f}% 超过 {TH['chase_forbidden_daily_pct']}% 追高禁区")
        verdict = "no_chase"
        reasons.append("触发单日涨幅禁追线")

    # ④ 热度证据
    if flow:
        blocks.append(f"热度：成分 {flow.get('constituents')} 只，"
                      f"上涨 {flow.get('up_count')} 只（{flow.get('up_ratio_pct')}%），"
                      f"涨停 {flow.get('limit_up_count')} 只，主力净流入 {flow.get('main_inflow_yi')} 亿")

    # ⑤ 已有暴露
    if holdings_by_sector:
        mine = [h for h in holdings_by_sector if theme in (h.get("sector") or "")
                or theme in (h.get("name") or "")]
        if mine:
            blocks.append(f"已持有 {len(mine)} 只相关标的：" +
                          "、".join(f"{h['code']} {h['name'][:12]}" for h in mine[:4]))
            reasons.append("已有暴露，缺口应通过现有标的补，不需新建品种")

    # ⑥ 主题基金风险指标（若有）
    theme_funds = _theme_funds(theme)
    if theme_funds:
        rows = []
        for code, name in theme_funds[:4]:
            try:
                m = fs.risk_metrics(code)
            except Exception:
                continue
            if not m or not m.get("1y"):
                continue
            rows.append({
                "code": code, "name": name,
                "ann_1y": m["1y"]["ann"], "mdd_1y": m["1y"]["mdd"],
                "vol_1y": m["1y"]["vol"], "sharpe_1y": m["1y"]["sharpe"],
            })
        if rows:
            blocks.append("主题基金近1年风险指标：" +
                          "；".join(f"{r['name'][:16]} 年化{r['ann_1y']:+.1f}% "
                                    f"回撤{r['mdd_1y']:.1f}% 波动{r['vol_1y']:.1f}%" for r in rows))
            bad = [r for r in rows if r["ann_1y"] < TH["chase_1y_annual_below"]
                   or r["mdd_1y"] < TH["chase_mdd_worse_than"]]
            if bad:
                verdict = "no_chase"
                reasons.append(f"{len(bad)}/{len(rows)} 只主题基金近1年年化为负或回撤超 -30%")

    return {
        "theme": theme, "secid": secid,
        "verdict": verdict,          # follow / caution / no_chase
        "verdict_label": {"follow": "可跟（仍需分批与信号）",
                          "caution": "谨慎（位置偏高或结构不稳）",
                          "no_chase": "不追"}[verdict],
        "reasons": reasons, "evidence": blocks,
        "trend": trend,
        "flow": {k: flow.get(k) for k in
                 ("constituents", "up_count", "up_ratio_pct", "limit_up_count", "main_inflow_yi")} if flow else None,
    }


# 主题 → 场外基金候选映射（用于风险指标）。
# 公开包刻意留空：候选池属于个人研究线索，绝不随仓库分发。
# 取数顺序：FUND_SPACE_THEME_FUNDS 指定的 JSON 优先，
# 否则读取私有工作区的 04-研究参考/主题基金池.json；
# 文件格式 {"主题": [[代码, 名称], ...]}（见 extensions/fund-space/README.md）。
THEME_FUNDS = {}


def _load_theme_funds(path=None):
    path = path or os.environ.get("FUND_SPACE_THEME_FUNDS", "") \
        or str(paths.home() / "04-研究参考" / "主题基金池.json")
    if not path or not os.path.exists(path):
        return THEME_FUNDS
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return THEME_FUNDS
    for key, rows in raw.items():
        THEME_FUNDS[key] = [(str(code), str(name)) for code, name in rows]
    return THEME_FUNDS


_load_theme_funds()


def _theme_funds(theme):
    for k, v in THEME_FUNDS.items():
        if k in theme:
            return v
    return []


# ------------------------------------------------------------------ 归因：Q4 持仓联动
def judge_positions(mkt, holdings_by_acct, strategy):
    """持仓基金与今日板块涨跌的联动 —— 推算"若今天赎回，能拿到什么价"。

    ⚠ 口径声明（重要，勿混用）：
      本模块用的是**快照收益 + 跟踪指数今日涨幅**的粗略外推，
      它**不包含快照日之后已发生的净值下跌**。
      实测：快照后若净值继续下跌，粗略外推与 fund_daily 的
      **累计净值滚动**口径可以差十几个百分点。

      **结论：止损判定必须以 fund_daily 的累计净值滚动口径为准。**
      本模块只用于回答「今天板块涨了 X%，对这只基金大致意味着什么方向」，
      不可单独用于止损决策。

    真实净值要等当晚公布。
    """
    a_idx = mkt.get("indices", {}).get("a", [])
    sector_today = {x["name"]: x.get("chg_pct") for x in a_idx}

    # A 股指数降级到备源后可能缺少板块指数 → 独立补取板块实时涨幅。
    # 遍历 SECTOR_CODE_MAP 全表（含红利低波等非持仓相关板块），
    # 因为持仓基金要匹配的是「基金名关键词 → 板块名」，缺一个板块就少一批基金能联动。
    for name, secid in ms.SECTOR_CODE_MAP.items():
        if sector_today.get(name) is not None:
            continue
        try:
            st = ms.stage_stats(secid, windows=(1,))
            if st and st.get("today_pct") is not None:
                sector_today[name] = st["today_pct"]
        except Exception:
            pass
    # 中证指数类（如红利低波100）不在 SECTOR_CODE_MAP 里，单独补
    for name, secid in (("红利低波100", "2.930955"), ("中证红利", "1.000922"),
                        ("创业板指", "0.399006"), ("科创50", "1.000688")):
        if sector_today.get(name) is not None:
            continue
        try:
            st = ms.stage_stats(secid, windows=(1,))
            if st and st.get("today_pct") is not None:
                sector_today[name] = st["today_pct"]
        except Exception:
            pass

    # 持仓基金 → 相关板块（按跟踪指数名匹配板块名）
    # 匹配顺序：按「关键词长度」降序 —— 最具体的板块先判。
    # 否则 123456（半导体材料设备指数基金）会先撞上泛「半导体」板块，
    # 拿到 +4.57% 而不是「半导体设备」的 +3.96%，估算偏差 0.6pp。
    ordered_sectors = sorted(
        [k for k, v in sector_today.items() if v is not None and FUND_SECTOR_KEYWORDS.get(k)],
        key=lambda k: max(len(p) for p in FUND_SECTOR_KEYWORDS.get(k, [])),
        reverse=True)

    out = {}
    for acct, holdings in (holdings_by_acct or {}).items():
        rows = []
        for h in holdings:
            code, name = h["code"], h.get("name") or ""
            # 找该基金今天能对上的板块
            matched, beta = None, None
            for sname in ordered_sectors:
                pct = sector_today.get(sname)
                if pct is None:
                    continue
                if _sector_matches(name, sname):
                    matched, beta = sname, pct
                    break
            if matched is None:
                rows.append({"code": code, "name": name, "sector": h.get("sector"),
                             "snap_ret": h.get("ret"), "mv": h.get("mv"),
                             "linked_sector": None, "sector_today_pct": None,
                             "est_ret_today": None,
                             "note": "未匹配到板块（主动基金/QDII 等），不做联动推算"})
                continue
            snap_ret = h.get("ret") or 0.0
            # 口径：指数基金的**日净值变化 ≈ 跟踪指数的日涨幅**（beta≈1）。
            # 所以是「加法」：今日估算收益 = 快照收益 + 跟踪指数今日涨幅。
            #
            # ⚠ 曾经写成 (1+r)(1+b) 复利是错的：那等于假设「快照亏损也按 beta 同比例复利」，
            # 会把 -21.79% 算成 -18.69%（虚高 3.1pp），直接导致止损误判（看起来"没破线"）。
            # 正确：-21.79% + 3.96% = -17.83%。
            est = snap_ret + beta
            limit = (strategy.get("accounts", {}).get(acct, {})
                     .get("limits", {}).get("stop_loss", -0.2) * 100)
            dist = est - limit
            rows.append({
                "code": code, "name": name, "sector": h.get("sector"),
                "snap_ret": round(snap_ret, 2), "mv": h.get("mv"),
                "linked_sector": matched, "sector_today_pct": beta,
                "est_ret_today": round(est, 2),
                "est_mv_today": round((h.get("mv") or 0) * (1 + beta / 100), 2),
                "stop_loss_line": round(limit, 2),
                "dist_to_stop_pp": round(dist, 2),
                "still_breached": dist < 0,
                "critical": 0 <= dist < 3.0,   # 距线不足 3pp → 临界，需重点盯
                "note": "粗略外推（快照收益+跟踪指数今日涨幅），不含快照后已发生的下跌；"
                        "止损判定以 fund_daily 累计净值滚动口径为准",
            })
        out[acct] = rows
    return out


# 指数 secid（不在东财板块表里的核心指数）
EXTRA_INDEX_SECID = {
    "中证红利": "1.000922",
    "红利低波100": "2.930955",
    "创业板指": "0.399006",
    "科创50": "1.000688",
    "上证指数": "1.000001",
    "深证成指": "0.399001",
}

# 基金名 → 相关板块关键词（双向匹配）。
# 关键词是"基金名里出现的词"，板块名里出现其中之一即视为同一方向。
# 这是近似的 beta 映射，不精确 —— 输出已标注「近似推算」。
FUND_SECTOR_KEYWORDS = {
    "半导体设备": ["半导体材料设备", "半导体设备"],
    "半导体材料": ["半导体材料"],
    "半导体": ["半导体", "芯片"],
    "机器人": ["机器人"],
    "红利低波100": ["红利低波"],
    "红利": ["红利"],
    "创业板指": ["创业板"],
    "科创50": ["科创"],
    "上证指数": [],
    "深证成指": [],
    "中证红利": ["中证红利"],
    "电力": ["电力"],
    "煤炭": ["煤炭"],
    "有色金属": ["有色金属"],
    "银行": ["银行"],
    "证券": ["证券"],
    "保险": ["保险"],
    "军工": ["军工", "国防"],
    "白酒": ["白酒"],
    "人工智能": ["人工智能", "AI"],
    "算力": ["算力"],
    "存储芯片": ["存储"],
    "光伏": ["光伏"],
}


def _sector_matches(fund_name, sector_name):
    """粗匹配：基金名含板块关键词则视为相关。

    匹配顺序按关键词长度降序 —— 「半导体材料设备」要先于「半导体」判定，
    否则 123456（跟踪半导体材料设备指数）会被错配到泛半导体板块。
    """
    pats = FUND_SECTOR_KEYWORDS.get(sector_name, [])
    if not pats:
        return False
    for p in sorted(pats, key=len, reverse=True):
        if p in fund_name:
            return True
    return False


# ------------------------------------------------------------------ 主流程
def build(theme="机器人", mkt=None, news=None, holdings_by_acct=None,
          snap_date=None, strategy=None):
    """构建盘面归因结果（纯函数，可被 fund.py brief 复用已取好的行情）。

    mkt / news / holdings 传入则不再重复取数 —— brief 全流程只拉一次行情。
    """
    strategy = strategy or load_strategy()
    if mkt is None:
        mkt = ms.run("all")
    if news is None:
        try:
            from . import news_source as ns
            news = ns.run("macro")
        except Exception as e:
            news = {"error": str(e)}
    if holdings_by_acct is None:
        holdings_by_acct, snap_date = read_latest_snapshot()

    flat = [h for hs in (holdings_by_acct or {}).values() for h in hs]
    return {
        "generated_at": mkt.get("generated_at"),
        "as_of": mkt.get("as_of"),
        "is_trading_hours": mkt.get("is_trading_hours"),
        "snapshot_date": snap_date,
        "data_health": {
            "market_ok": mkt.get("ok"),
            "market_errors": mkt.get("errors", {}),
            "stale_parts": _stale_parts(mkt),
        },
        "attribution": attribute_move(mkt, news),
        "theme_judgement": judge_chase(theme, mkt, flat),
        "position_impact": judge_positions(mkt, holdings_by_acct, strategy),
    }


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--theme", default="机器人")
    ap.add_argument("--positions", default="")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    result = build(args.theme)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        _print_text(result)
    return result


def _stale_parts(mkt):
    """列出哪些数据是缓存回退（可能是旧数据）。"""
    out = []
    for key in ("sectors", "flow", "breadth", "turnover"):
        node = mkt.get(key)
        if isinstance(node, dict) and isinstance(node.get("_meta"), dict) and node["_meta"].get("stale"):
            out.append({"part": key, "age_seconds": node["_meta"].get("age_seconds"),
                        "reason": node["_meta"].get("reason")})
    return out


def _print_text(r):
    print(f"═══ 盘面归因  as_of {r['as_of']}  快照 {r['snapshot_date']} ═══")
    if r["data_health"]["stale_parts"]:
        print(f"⚠ 部分数据为缓存回退：{[s['part'] for s in r['data_health']['stale_parts']]}")
    print("\n【Q1 今天为什么动】")
    for d in r["attribution"]["drivers"]:
        print(f"  ▸ {d['type']}｜{d['factor']}  ({d['confidence']})")
        print(f"    证据: {d['evidence']}")
        print(f"    判定: {d['verdict']}")
    if r["attribution"]["cautions"]:
        print("\n  ⚠ 警示:")
        for c in r["attribution"]["cautions"]:
            print(f"    {c['target']}: {c['note']}")

    tj = r["theme_judgement"]
    print(f"\n【Q3 主题 '{tj.get('theme')}' 该不该跟】 → {tj.get('verdict_label')}")
    if tj.get("error"):
        print(f"    ⚠ {tj['error']}")
    for b in tj.get("evidence", []):
        print(f"    · {b}")
    for rs in tj.get("reasons", []):
        print(f"    ⚑ {rs}")

    print("\n【Q4 持仓联动（近似推算，真实净值当晚公布）】")
    for acct, rows in (r["position_impact"] or {}).items():
        print(f"  ── 账户 {acct} ──")
        for x in sorted(rows, key=lambda y: y.get("est_ret_today") if y.get("est_ret_today") is not None else 99):
            if x.get("linked_sector"):
                flag = " 🔴仍破止损线" if x.get("still_breached") else (
                    " 🟡临界(<3pp)" if x.get("critical") else "")
                print(f"    {x['code']} {x['name'][:20]:<22} 快照{x['snap_ret']:>7.2f}% → "
                      f"今日估{x['est_ret_today']:>7.2f}%  (配对板块 {x['linked_sector']} {x['sector_today_pct']:+.2f}%)"
                      f"  距止损 {x['dist_to_stop_pp']:>+7.2f}pp{flag}")
            else:
                print(f"    {x['code']} {x['name'][:20]:<22} {x['note']}")


if __name__ == "__main__":
    main()
