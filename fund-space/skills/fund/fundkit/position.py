#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fund_daily — fund-space 每日持仓监控（确定性层）

职责：读快照 → 拉行情 → 算偏离 → 判定纪律触发 → 产出事件清单。
**只产出数字与事件，不产出文字解读**（解读交给上层 LLM）。

特点：
- 持仓工作簿**只读**，绝不写入
- 净值按「净值日期」缓存，同一日期不重复拉
- 拉不到数据时降级为「沿用上次净值」并显式标注，绝不估算
- A/B 账户完全独立，分母为各账户总资产（含现金）
- 规则全部读自 01-投资规划/策略.json，不硬编码

用法：
    python3 fund_daily.py                 # 输出事件清单到 stdout
    python3 fund_daily.py --json          # 输出完整 JSON
    python3 fund_daily.py --account A     # 只看某账户
    python3 fund_daily.py --date 2026-10-26   # 指定快照日期（默认最新）
    python3 fund_daily.py --no-net        # 离线模式，只用缓存
"""

import argparse
import datetime
import json
import math
import os
import re
import sys
import zipfile
from xml.etree import ElementTree as ET

from . import paths
SS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
EPOCH = datetime.datetime(1899, 12, 30)

# 取数统一走 skill 层，禁止在本文件手写请求（口径与限流策略的唯一真源）
from . import fund_source as fs  # noqa: E402


# ================================================================ 板块联动

# 持仓基金名 → 相关板块关键词（用于把基金映射到今日板块涨幅）
# 与 market-brief 的 FUND_SECTOR_KEYWORDS 同源，避免两处口径不一致。
FUND_SECTOR_KEYWORDS = {
    "半导体设备": ["半导体材料设备", "半导体设备"],
    "半导体材料": ["半导体材料"],
    "半导体": ["半导体", "芯片"],
    "机器人": ["机器人"],
    "红利低波100": ["红利低波"],
    "红利": ["红利"],
    "创业板指": ["创业板"],
    "科创50": ["科创"],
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
    "上证指数": [],
    "深证成指": [],
}

# 基金名 → 板块/指数 secid（精确映射，优先于关键词匹配）
# 这些是指数而非东财板块，关键词表里没有 —— 用 secid 直接取行情。
SECTOR_SECID_OVERRIDE = {
    "中证红利": "1.000922",
    "红利低波100": "2.930955",
    "创业板指": "0.399006",
    "科创50": "1.000688",
    "上证指数": "1.000001",
    "深证成指": "0.399001",
}


def match_sector(fund_name, sector_today):
    """把基金名匹配到今日有行情的板块。返回 (板块名, 今日涨幅%) 或 (None, None)。

    按关键词长度降序匹配 —— 「半导体材料设备」要先于「半导体」判定，
    否则 123456 会错配到泛半导体板块。
    """
    ordered = sorted(
        [k for k, v in sector_today.items() if v is not None and FUND_SECTOR_KEYWORDS.get(k)],
        key=lambda k: max(len(p) for p in FUND_SECTOR_KEYWORDS.get(k, [])),
        reverse=True)
    for name in ordered:
        for pat in sorted(FUND_SECTOR_KEYWORDS.get(name, []), key=len, reverse=True):
            if pat in fund_name:
                return name, sector_today.get(name)
    return None, None


def load_sector_today(strategy=None):
    """取今日各板块涨幅（走 fund-market skill 层）。

    返回 ({板块名: 涨幅}, 健康信息)。取不到就返回空 dict —— 不阻塞主流程。
    """
    try:
        from . import market_source as ms
        idx = ms.run("indices")
        rows = idx.get("indices", {}).get("a", [])
        today = {x["name"]: x.get("chg_pct") for x in rows}
        # 降级到备源时指数列表可能缺板块 → 独立补取
        for name, secid in ms.SECTOR_CODE_MAP.items():
            if today.get(name) is not None:
                continue
            try:
                st = ms.stage_stats(secid, windows=(1,))
                if st and st.get("today_pct") is not None:
                    today[name] = st["today_pct"]
            except Exception:
                pass
        # 指数类（红利/创业板/科创50）不在东财板块表里，单独补
        for name, secid in SECTOR_SECID_OVERRIDE.items():
            if today.get(name) is not None:
                continue
            try:
                st = ms.stage_stats(secid, windows=(1,))
                if st and st.get("today_pct") is not None:
                    today[name] = st["today_pct"]
            except Exception:
                pass
        health = {"ok": idx.get("ok"), "errors": idx.get("errors", {}),
                  "as_of": idx.get("as_of"),
                  "is_trading_hours": idx.get("is_trading_hours")}
        return today, health
    except Exception as e:
        return {}, {"ok": False, "error": str(e)[:120]}


# ================================================================ 基础工具


def ser2date(v):
    try:
        return (EPOCH + datetime.timedelta(days=int(float(v)))).strftime("%Y-%m-%d")
    except Exception:
        return str(v)


def norm_code(v):
    """基金代码统一为字符串，去掉 openpyxl/编辑器可能写成数字带 .0 的尾缀"""
    if v is None:
        return None
    s = str(v).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s or None


# ================================================================ 策略
def load_strategy(path=None):
    p = path or str(paths.strategy_path())
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ================================================================ 读取持仓工作簿（只读）
def read_ledger(path):
    """返回 {date_str: [持仓行...]}，列 A日期 B账户 C代码 D名称 E市值 F收益率 J板块"""
    out = {}
    with zipfile.ZipFile(path) as z:
        try:
            ss_root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter(SS + "t")) for si in ss_root]
        except KeyError:
            shared = []
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rid = {r.get("Id"): r.get("Target") for r in rels}
        rel_attr = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
        target = None
        for s in wb.iter(SS + "sheet"):
            if s.get("name") == "持仓录入":
                target = rid[s.get(rel_attr)]
        if not target:
            raise RuntimeError("找不到「持仓录入」工作表")
        if not target.startswith("xl/"):
            target = "xl/" + target
        root = ET.fromstring(z.read(target))

        for c in root.iter(SS + "c"):
            ref = c.get("r")
            if not ref:
                continue
            m = re.match(r"([A-Z]+)(\d+)", ref)
            col, row = m.group(1), int(m.group(2))
            t = c.get("t")
            v = c.find(SS + "v")
            is_el = c.find(SS + "is")
            if t == "inlineStr" and is_el is not None:
                val = "".join(x.text or "" for x in is_el.iter(SS + "t"))
            elif t == "s" and v is not None:
                val = shared[int(v.text)]
            elif v is not None:
                val = v.text
            else:
                continue
            d = out.setdefault(row, {})
            d[col] = val

    buckets = {}
    for row, d in out.items():
        if row < 2 or not d.get("C"):
            continue
        date = ser2date(d.get("A"))
        acct = (d.get("B") or "").strip()
        if not acct:
            continue
        try:
            mv = float(d.get("E"))
            ret = float(d.get("F"))
        except (TypeError, ValueError):
            continue
        buckets.setdefault(date, []).append({
            "acct": acct,
            "code": norm_code(d.get("C")),
            "name": d.get("D"),
            "sector": d.get("J") or "",
            "mv": mv,
            "ret": ret,
        })
    return buckets


# ================================================================ 行情缓存
def load_cache(strategy, code):
    return fs.cache_load(code)


def save_cache(strategy, code, payload):
    fs.cache_save(code, payload)


def fetch_batch_nav(strategy, codes):
    """批量最新净值（skill 层实现）—— 注意字段是 nav_acc（累计净值）"""
    return fs.fetch_batch_nav(codes)


def fetch_history(strategy, code):
    """历史累计净值序列（skill 层实现，带缓存）"""
    return fs.fetch_history(code)


def nav_on_or_before(series, target_date):
    return fs.nav_on_or_before(series, target_date)


def nav_before(series, target_date):
    """快照锚点：取严格早于 target_date 的最后一个净值（见 fund_source.nav_before 文档）"""
    return fs.nav_before(series, target_date)


# ================================================================ 债券基金规模（清盘风险）
def fetch_scale_yi(strategy, code):
    """规模（亿元）—— skill 层实现"""
    return fs.fetch_scale(code)


# ================================================================ 共用判定（brief / risk / watch 复用）
def judgement_blockers(p):
    """返回禁止依据该持仓数据下单的原因；兼容历史输出对象。"""
    reasons = list(p.get("freeze_reasons") or [])
    for key, reason in (("nav_missing", "最新累计净值缺失或无效"),
                        ("anchor_missing", "快照净值锚点缺失或无效"),
                        ("no_new_nav", "净值未更新"),
                        ("qdii_lag", "QDII 净值滞后"),
                        ("nav_stale", "净值早于快照日"),
                        ("anomaly", "累计净值比值异常")):
        if p.get(key):
            reasons.append(reason)
    if not p.get("nav_date"):
        reasons.append("净值日期缺失")
    if not p.get("anchor_date"):
        reasons.append("锚点日期缺失")
    if p.get("judge_frozen") and not reasons:
        reasons.append("判定冻结")
    return list(dict.fromkeys(reasons))


def stop_state(p, limits):
    """止损唯一口径：真实累计净值收益、策略豁免、数据冻结。"""
    ret = p.get("est_ret")
    reasons = judgement_blockers(p)
    valid = isinstance(ret, (int, float)) and math.isfinite(ret)
    if not valid:
        reasons.append("收益率缺失或无效")
    exempt = p.get("sector") in set(limits.get("stop_loss_exempt_sectors") or [])
    threshold = limits["stop_loss"] * 100
    # 仅消除浮点乘除在等号处的机器误差；不使用展示的 0.01pp 舍入作阈值。
    at_line = valid and math.isclose(ret, threshold, rel_tol=0, abs_tol=1e-10)
    return {"exempt": exempt, "frozen": bool(reasons), "reasons": reasons,
            "threshold_pct": threshold,
            "distance_pp": ret - threshold if valid else None,
            "breached": bool(valid and not exempt and (ret < threshold or at_line))}


# ================================================================ 核心计算
def analyse_account(acct, cfg, holdings, navinfo, strategy, market_latest=None,
                    sector_today=None):
    """单账户独立分析。分母 = 该账户总资产（含现金）。

    market_latest: 全市场最新净值日（用于识别 QDII 净值滞后）
    sector_today: {板块名: 今日涨幅%} —— 来自 fund-market，用于推算
        「今天板块涨了 X%，这只基金今晚净值会怎样」。
        ⚠ 这是**方向性预估**，不是净值预测：
        基金真实净值还要看它自己的持仓与跟踪误差。
    """
    limits = cfg["limits"]
    bmap = cfg["bucket_of_sector"]
    alerts = strategy["alerts"]
    sector_today = sector_today or {}

    capital = cfg["capital"]
    # 固定本金分母：当前配置与倒推现金必须用同一市值时点。
    # 快照现金单独保留作对照；两个值都不是已核实的支付宝余额。
    mv_total = sum(h["mv"] for h in holdings)
    snapshot_cash = capital - mv_total

    # 单只基金与止损
    positions = []
    for h in holdings:
        nav = navinfo.get(h["code"]) or {}
        cur_nav = nav.get("nav_acc")
        nav_date = nav.get("date")
        is_qdii = "QDII" in (h["name"] or "")
        est_ret = h["ret"]
        stale = False
        ratio = None
        anomaly = False
        anchor_date = h.get("snap_nav_date")
        def valid_nav(value):
            return isinstance(value, (int, float)) and math.isfinite(value) and value > 0
        nav_missing = not (valid_nav(cur_nav) and nav_date)
        anchor_missing = not (valid_nav(h.get("snap_nav")) and anchor_date)
        if not nav_missing and not anchor_missing:
            ratio = cur_nav / h["snap_nav"]
            # 异常护栏：非极端基金单日不可能涨跌 25%，出现即判定数据异常，拒绝使用该比值
            if abs(ratio - 1) > 0.25:
                anomaly = True
                ratio = None
            else:
                est_ret = ((1 + h["ret"] / 100) * ratio - 1) * 100
                # 滞后：可用净值日期早于快照日（QDII 常态滞后不计入）→ 归因不可靠
                stale = (not is_qdii) and bool(nav_date) and nav_date < h["snapshot_date"]
        elif nav_date and nav_date < h.get("snapshot_date", ""):
            stale = not is_qdii

        # 判定冻结：净值不足以支撑今天的止损判断
        #  1) no_new_nav —— 最新净值日 == 锚点日，压根没有新数据
        #  2) qdii_lag   —— QDII 净值落后于全市场最新净值日，其收益率不含最新海外市场变动
        no_new_nav = bool(anchor_date) and bool(nav_date) and nav_date <= anchor_date
        qdii_lag = is_qdii and bool(nav_date) and bool(market_latest) and nav_date < market_latest
        freeze_reasons = []
        for bad, reason in ((nav_missing, "最新累计净值缺失或无效"),
                            (anchor_missing, "快照净值锚点缺失或无效"),
                            (no_new_nav, "净值未更新"), (qdii_lag, "QDII 净值滞后"),
                            (stale, "净值早于快照日"), (anomaly, "累计净值比值异常")):
            if bad:
                freeze_reasons.append(reason)
        judge_frozen = bool(freeze_reasons)
        # 冻结时，估算收益率退化为快照收益率（该值只代表锚点日，不代表今天）
        if judge_frozen and ratio is not None and no_new_nav:
            est_ret = h["ret"]
            ratio = None
            cur_nav = None

        weight = (h["mv"] * (ratio or 1)) / capital * 100 if capital else 0
        cur_mv = h["mv"] * (ratio or 1)
        pnl = (cur_mv - h["mv"]) if ratio else 0
        dist_to_stop = est_ret - limits["stop_loss"] * 100   # 正数 = 距止损还有多少个百分点
        cost = h["mv"] / (1 + h["ret"] / 100) if h["ret"] > -100 else h["mv"]

        # 板块联动：今天相关板块涨了 X% → 今晚净值大致会怎么走
        # ⚠ 方向性预估，不是净值预测（真实净值取决于基金自身持仓与跟踪误差）。
        #   口径：**加法**（指数基金日涨幅 ≈ 跟踪指数日涨幅，beta≈1）。
        #   绝不能用复利 —— 复利等于假设「已有亏损也按 beta 同比例复利」，
        #   会把 -21.79% 算成 -18.69%（虚高 3.1pp），直接导致止损误判。
        sec_name, sec_chg = match_sector(h.get("name") or "", sector_today)
        proj_ret = None
        if sec_chg is not None:
            proj_ret = round(est_ret + sec_chg, 2)
        proj_stop_dist = (round(proj_ret - limits["stop_loss"] * 100, 2)
                          if proj_ret is not None else None)

        positions.append({
            "code": h["code"], "name": h["name"], "sector": h["sector"],
            "bucket": bmap.get(h["sector"], "未分类"),
            "snap_mv": round(h["mv"], 2), "cur_mv": round(cur_mv, 2),
            "cost": round(cost, 2),
            "snap_ret": h["ret"], "est_ret": est_ret,  # 判定保留精度，展示再舍入
            "pnl_est": round(pnl, 0),
            "weight": round(weight, 2),
            "dist_to_stop_pp": round(dist_to_stop, 2),
            "nav_date": nav_date, "nav_unit": nav.get("nav_unit"),
            "anchor_date": anchor_date,
            "judge_frozen": judge_frozen, "no_new_nav": no_new_nav, "qdii_lag": qdii_lag,
            "nav_stale": stale, "anomaly": anomaly, "is_qdii": is_qdii,
            "nav_missing": nav_missing, "anchor_missing": anchor_missing,
            "freeze_reasons": freeze_reasons,
            "daily_chg": nav.get("chg"),
            # 板块联动
            "linked_sector": sec_name,
            "linked_sector_chg": sec_chg,
            "proj_ret_tonight": proj_ret,
            "proj_dist_to_stop_pp": proj_stop_dist,
            "proj_still_breached": (proj_stop_dist < 0) if proj_stop_dist is not None else None,
        })

    total_cur = sum(p["cur_mv"] for p in positions)
    cash = capital - total_cur
    # 桶占比
    buckets = {k: 0.0 for k in cfg["tri_buckets"]}
    for p in positions:
        buckets[p["bucket"]] = buckets.get(p["bucket"], 0.0) + p["cur_mv"]
    cash_pct = cash / capital * 100
    buckets["现金"] = cash

    bucket_rows = []
    for name, target in cfg["tri_buckets"].items():
        if name == "现金":
            actual_pct, actual_amt = cash_pct, cash
        else:
            actual_amt = buckets.get(name, 0.0)
            actual_pct = actual_amt / capital * 100
        bucket_rows.append({
            "bucket": name, "target_pct": target * 100,
            "actual_pct": round(actual_pct, 2), "actual_amt": round(actual_amt, 2),
            "deviation_pp": round(actual_pct - target * 100, 2),
        })

    # 板块集中度（对照该账户自己的板块目标区间，而非统一 35%）
    sector_targets = cfg.get("sector_targets") or {}
    sector_rows = []
    by_sector = {}
    for p in positions:
        by_sector.setdefault(p["sector"], 0.0)
        by_sector[p["sector"]] += p["cur_mv"]
    for sec, amt in sorted(by_sector.items(), key=lambda x: -x[1]):
        pct = amt / capital * 100
        lo, hi = sector_targets.get(sec, [0, limits["max_sector"] * 100])
        sector_rows.append({
            "sector": sec, "amount": round(amt, 2), "pct": round(pct, 2),
            "target_lo": lo, "target_hi": hi,
            "over_cap": pct > hi,
            "under_target": pct < lo,
            "near_cap": hi - lo > 0 and pct > hi - alerts["L2_watch_limit_pp"] and pct <= hi,
            "deviation_pp": round(pct - hi, 2) if hi else None,
        })

    # A股占比（B 账户约束）
    a_share_pct = None
    if "max_a_share" in limits:
        a_amt = sum(p["cur_mv"] for p in positions
                    if p["sector"] in ("宽基指数", "科技成长", "主动混合", "红利防御"))
        a_share_pct = round(a_amt / capital * 100, 2)

    total_cost = sum(p["cost"] for p in positions)
    return {
        "account": acct, "label": cfg["label"], "capital": capital,
        "mv_total": round(mv_total, 2),                 # 快照市值（比较基准）
        "mv_current": round(total_cur, 2),              # 当前配置使用的市值
        "snapshot_cash": round(snapshot_cash, 2),
        "cash": round(cash, 2), "cash_pct": round(cash_pct, 2),
        "total_assets": round(cash + total_cur, 2),     # 固定本金口径，非实时净资产
        "day_pnl": round(total_cur - mv_total, 2),
        "day_pnl_pct": round((total_cur / mv_total - 1) * 100, 2) if mv_total else None,
        "cost_total": round(total_cost, 2),
        "pnl_est_total": round(total_cur - total_cost, 2),
        "weighted_ret": round((total_cur / total_cost - 1) * 100, 2) if total_cost else None,
        "positions": positions, "buckets": bucket_rows, "sectors": sector_rows,
        "a_share_pct": a_share_pct,
        "market_latest": market_latest,
    }


def classify(acc, strategy):
    """事件分级：L0 静默 / L1 观察 / L2 行动 / L3 决策"""
    acct = acc["account"]
    cfg = strategy["accounts"][acct]
    limits = cfg["limits"]
    al = strategy["alerts"]
    ev = []

    # 豁免 -20% 止损的板块（2026-11-01 新增）：如长期定投的黄金。
    # 逻辑依据：定投品种越跌越买，套用固定止损会出现「定投 → 破线 → 赎回」的自相矛盾，
    # 因此其风险由「板块占比上限」而非「单只收益率」约束。
    exempt = set(limits.get("stop_loss_exempt_sectors") or [])

    for p in acc["positions"]:
        state = stop_state(p, limits)
        stop_on = not state["exempt"]
        # 冻结原因由所有建议入口共用，不把缺数据误写为 QDII 滞后。
        if state["frozen"]:
            why = "；".join(state["reasons"])
            if not stop_on:
                pass   # 豁免品种：不产止损/冻结事件，风险由板块占比上限管
            elif state["breached"]:
                ev.append({"level": "L2", "type": "止损触发（待净值确认）", "acct": acct, "code": p["code"],
                           "name": p["name"], "detail": f"{p['est_ret']:.2f}% ≤ 止损线 {limits['stop_loss']*100:.0f}%，"
                                                         f"但{why}，需净值更新后重判，暂不执行赎回"})
            else:
                ev.append({"level": "L1", "type": "判定冻结", "acct": acct, "code": p["code"],
                           "name": p["name"], "detail": f"{p['est_ret']:.2f}%，距 -20% 仅 {p['dist_to_stop_pp']:.2f}pp，"
                                                         f"但{why}，暂停处置"})
        elif state["breached"]:
            ev.append({"level": "L2", "type": "止损触发", "acct": acct, "code": p["code"],
                       "name": p["name"], "detail": f"{p['est_ret']:.2f}% ≤ 止损线 {limits['stop_loss']*100:.0f}%，"
                                                  f"市值 ¥{p['cur_mv']:.2f}，按纪律无条件赎回"})
        elif stop_on and p["dist_to_stop_pp"] <= al["L1_near_stop_loss_pp"]:
            ev.append({"level": "L1", "type": "逼近止损", "acct": acct, "code": p["code"],
                       "name": p["name"], "detail": f"{p['est_ret']:.2f}%，距 -20% 仅 {p['dist_to_stop_pp']:.2f}pp"})

        # 单基金上限：对所有品种生效（含冻结品种与豁免止损品种）
        if p["weight"] > limits["max_single_fund"] * 100:
            ev.append({"level": "L2", "type": "超单基金上限", "acct": acct, "code": p["code"],
                       "name": p["name"], "detail": f"占比 {p['weight']:.2f}% > {limits['max_single_fund']*100:.0f}%"})
        elif p["weight"] > limits["max_single_fund"] * 100 - al["L2_watch_limit_pp"]:
            ev.append({"level": "L1", "type": "接近单基金上限", "acct": acct, "code": p["code"],
                       "name": p["name"], "detail": f"占比 {p['weight']:.2f}%"})

    for s in acc["sectors"]:
        if s["over_cap"]:
            ev.append({"level": "L2", "type": "超板块目标上限", "acct": acct, "code": None,
                       "name": s["sector"],
                       "detail": f"{s['pct']:.2f}% > 目标上限 {s['target_hi']:.0f}%，停止新增并择机减仓"})
        elif s["near_cap"]:
            ev.append({"level": "L1", "type": "接近板块目标上限", "acct": acct, "code": None,
                       "name": s["sector"], "detail": f"{s['pct']:.2f}%，目标上限 {s['target_hi']:.0f}%"})
        elif s["under_target"] and s["target_lo"] > 0:
            ev.append({"level": "L1", "type": "板块低于目标下限", "acct": acct, "code": None,
                       "name": s["sector"], "detail": f"{s['pct']:.2f}% < 目标下限 {s['target_lo']:.0f}%，"
                                                     f"欠配 {s['target_lo']-s['pct']:.2f}pp"})

    for b in acc["buckets"]:
        if abs(b["deviation_pp"]) >= al["bucket_watch_pp"]:
            ev.append({"level": "L1", "type": "桶偏离", "acct": acct, "code": None,
                       "name": b["bucket"], "detail": f"实际 {b['actual_pct']:.2f}% vs 目标 {b['target_pct']:.0f}%，"
                                                     f"偏离 {b['deviation_pp']:+.2f}pp"})

    if acc["cash_pct"] < limits["min_cash"] * 100:
        ev.append({"level": "L2", "type": "现金不足", "acct": acct, "code": None, "name": "现金",
                   "detail": f"{acc['cash_pct']:.2f}% < 下限 {limits['min_cash']*100:.0f}%，停止一切加仓"})

    if acc.get("a_share_pct") is not None and acc["a_share_pct"] > limits["max_a_share"] * 100:
        ev.append({"level": "L2", "type": "A股超限", "acct": acct, "code": None, "name": "A股",
                   "detail": f"{acc['a_share_pct']:.2f}% > {limits['max_a_share']*100:.0f}%"})

    for p in acc["positions"]:
        if p["anomaly"]:
            ev.append({"level": "L1", "type": "净值口径异常", "acct": acct, "code": p["code"],
                       "name": p["name"], "detail": f"累计净值比值偏离 >25%（净值 {p['nav_date']}），"
                                                 f"已跳过滚动计算，沿用快照收益率 {p['snap_ret']:.2f}%"})
        if p["nav_stale"]:
            ev.append({"level": "L1", "type": "净值滞后", "acct": acct, "code": p["code"],
                       "name": p["name"], "detail": f"净值日期 {p['nav_date']}，归因已跳过"})

    order = {"L2": 0, "L3": 1, "L1": 2}
    return sorted(ev, key=lambda e: order.get(e["level"], 9))


# ================================================================ 主流程
def run(snapshot_date=None, accounts=None, offline=False, strategy=None):
    strategy = strategy or load_strategy()
    ledger = str(paths.resolve(strategy["paths"]["ledger"]))
    buckets = read_ledger(ledger)
    if not buckets:
        raise RuntimeError("记录本中没有任何快照")

    snap_date = snapshot_date or max(buckets)
    if snap_date not in buckets:
        raise RuntimeError(f"快照日期 {snap_date} 不存在，可用：{sorted(buckets)[-5:]}")

    holdings = buckets[snap_date]
    targets = accounts or list(strategy["accounts"].keys())

    # --- 取行情：一次批量拿最新净值 + 缓存补历史锚点 ---
    codes = sorted({h["code"] for h in holdings if h["code"]})
    navinfo = {}
    # 网络降级留痕：任何取数失败都写进输出，供 brief/check/daily 展示原因
    net_degraded = []
    if not offline:
        try:
            navinfo = fetch_batch_nav(strategy, codes)
        except Exception as e:
            net_degraded.append(f"批量净值：{str(e)[:160]}")
            print(f"[warn] 批量净值获取失败，降级为缓存: {e}", file=sys.stderr)

    # 为每只基金补「快照日净值」锚点（用于推算当前收益率）
    # 顺序很重要：先把缓存刷新到最新，再解析锚点，否则会拿到过期的锚点导致重复计算涨跌
    if not offline:
        for code in codes:
            info = navinfo.get(code)
            c = load_cache(strategy, code)
            if info and info.get("date") and (not c or not c.get("series") or c["series"][-1][0] < info["date"]):
                try:
                    hist = fetch_history(strategy, code)
                    if hist:
                        save_cache(strategy, code, hist)
                except Exception as e:
                    net_degraded.append(f"{code} 历史净值：{str(e)[:120]}")
                    print(f"[warn] {code} 历史净值刷新失败: {e}", file=sys.stderr)

    for h in holdings:
        code = h["code"]
        h["snapshot_date"] = snap_date
        c = load_cache(strategy, code) if code else None
        # 锚点必须取「严格早于快照日」的最后一个净值：
        # 用户在交易时段录快照时，当日净值尚未发布，用含当日的锚点会让 ratio 恒为 1，滚动计算静默失效。
        if c and c.get("series"):
            hit = nav_before(c["series"], snap_date)
            if hit:
                h["snap_nav"] = hit[1]
                h["snap_nav_date"] = hit[0]
        if not h.get("snap_nav"):
            if offline:
                continue
            try:
                hist = fetch_history(strategy, code)
                if hist:
                    save_cache(strategy, code, hist)
                    hit = nav_before(hist["series"], snap_date)
                    if hit:
                        h["snap_nav"] = hit[1]
                        h["snap_nav_date"] = hit[0]
                    if code not in navinfo:
                        navinfo[code] = {"nav_acc": hist["series"][-1][1],
                                          "date": hist["series"][-1][0], "chg": None}
            except Exception as e:
                net_degraded.append(f"{code} 历史净值：{str(e)[:120]}")
                print(f"[warn] {code} 历史净值获取失败: {e}", file=sys.stderr)

    # 离线模式：用缓存里的最后一条净值充当「最新净值」，否则滚动计算无从谈起
    if offline:
        for code in codes:
            c = load_cache(strategy, code) or {}
            ser = c.get("series") or []
            if ser and code not in navinfo:
                navinfo[code] = {"nav_acc": ser[-1][1], "nav_unit": None,
                                 "date": ser[-1][0], "chg": None}

    # --- 分账户独立分析 ---
    # 全市场最新净值日：用于识别哪些 QDII 的净值落后于市场（判定冻结）
    market_latest = None
    for code in codes:
        d = (navinfo.get(code) or {}).get("date")
        if d and (market_latest is None or d > market_latest):
            market_latest = d

    # 今日板块涨幅（用于推算今晚净值方向 + 止损线距离）
    sector_today, market_health = ({}, {"ok": False, "note": "离线模式，不取板块行情"})
    if not offline:
        sector_today, market_health = load_sector_today(strategy)

    results, events = {}, []
    for acct in targets:
        rows = [h for h in holdings if h.get("acct") == acct]
        if not rows:
            continue
        acc = analyse_account(acct, strategy["accounts"][acct], rows, navinfo, strategy,
                              market_latest, sector_today)
        results[acct] = acc
        events.extend(classify(acc, strategy))

    # 债券基金清盘风险（仅债券板块，每周一次）
    fund_risk = []
    for acct in targets:
        for p in results.get(acct, {}).get("positions", []):
            if p["sector"] == "债券":
                c = load_cache(strategy, p["code"]) or {}
                sc = c.get("scale")
                if sc is None and not offline:
                    try:
                        sc = fetch_scale_yi(strategy, p["code"])
                        if sc:
                            c["scale"] = sc
                            save_cache(strategy, p["code"], c)
                    except Exception:
                        pass
                if sc and sc["scale_yi"] < strategy["alerts"]["fund_liquidation_warn_yi"]:
                    fund_risk.append({"acct": acct, "code": p["code"], "name": p["name"],
                                      "scale_yi": sc["scale_yi"], "date": sc["date"]})
                    events.append({"level": "L2", "type": "清盘风险", "acct": acct, "code": p["code"],
                                   "name": p["name"],
                                   "detail": f"净资产仅 {sc['scale_yi']} 亿（{sc['date']}），"
                                             f"远低于 5000 万清盘线，建议换仓"})

    out = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "as_of": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "is_trading_hours": "09:30" <= datetime.datetime.now().strftime("%H:%M") <= "15:00",
        "snapshot_date": snap_date,
        "market_latest_nav_date": market_latest,
        "market_health": market_health,
        "net_degraded": net_degraded,
        "sector_today": sector_today,
        "accounts": results,
        "events": events,
        "fund_liquidation_risk": fund_risk,
        "event_count": {"L2": sum(1 for e in events if e["level"] == "L2"),
                        "L1": sum(1 for e in events if e["level"] == "L1"),
                        "L3": sum(1 for e in events if e["level"] == "L3")},
    }
    return out


def render_text(out):
    """stdout 文本：给 --no-agent 通道直接投递用"""
    lines = []
    counts = out["event_count"]
    l2 = [e for e in out["events"] if e["level"] == "L2"]
    if not l2:
        return ""   # 空 stdout = Hermes 静默不推送
    lines.append(f"⚠️ 纪律告警 · 快照 {out['snapshot_date']} · 数据时点 {out.get('as_of','?')}")
    for e in l2:
        lines.append(f"[{e['acct']}] {e['type']} · {e['name']} — {e['detail']}")
        # 止损事件附带"今晚预估"：今天相关板块涨了会让赎回价更高
        if e["type"] == "止损触发" and e.get("code"):
            proj = _find_proj(out, e["acct"], e["code"])
            if proj and proj.get("proj_ret_tonight") is not None:
                flag = "仍破线" if proj.get("proj_still_breached") else "已回到线上"
                lines.append(f"     ↳ 今日 {proj['linked_sector']} "
                             f"{proj['linked_sector_chg']:+.2f}% → 今晚净值预估 "
                             f"{proj['proj_ret_tonight']:+.2f}%（{flag}，"
                             f"距止损线 {proj['proj_dist_to_stop_pp']:+.2f}pp）")
    if counts["L1"]:
        lines.append(f"（另有 {counts['L1']} 条观察级事项，见日报）")
    return "\n".join(lines)


def _find_proj(out, acct, code):
    for p in out.get("accounts", {}).get(acct, {}).get("positions", []):
        if p.get("code") == code:
            return p
    return None


def main():
    ap = argparse.ArgumentParser(description="fund-space 每日持仓监控")
    ap.add_argument("--date", help="快照日期，默认最新")
    ap.add_argument("--account", help="只分析某账户")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON")
    ap.add_argument("--no-net", action="store_true", help="离线模式")
    ap.add_argument("--save", action="store_true", help="保存到 03-分析与复盘/auto/")
    args = ap.parse_args()

    strategy = load_strategy()
    out = run(snapshot_date=args.date,
              accounts=[args.account] if args.account else None,
              offline=args.no_net, strategy=strategy)

    if args.save:
        d = str(paths.resolve(strategy["paths"]["auto_output"]))
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, f"{out['snapshot_date']}-监控.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"[saved] {p}", file=sys.stderr)

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        txt = render_text(out)
        if txt:
            print(txt)
        else:
            c = out["event_count"]
            print(f"[quiet] L2={c['L2']} L1={c['L1']} L3={c['L3']} — 无行动级事件", file=sys.stderr)


if __name__ == "__main__":
    main()
