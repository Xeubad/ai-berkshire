#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""risk_budget — 稳定增长曲线检查器（风险预算 / 止盈阶梯 / 资金利用率）

为什么用「每只基金 × 协方差矩阵」而不是板块代理（本模块 v2 的核心改动）
----------------------------------------------------------------------
旧版 v1 用「板块级波动代理 + 写死 ρ=0.75」估算组合波动，再用目标波动线
判断能否加仓。问题出在**板块聚合**：同一板块里既有高波动品种，也有低波动
品种；用板块均值做代理会把高波动品种的风险抹平，组合波动被系统性低估，
于是「该减仓」会被判成「可加仓」。

错的不是数字，是粒度。板块是**账户配置的语言**，不是**风险的语言**。
所以 v2 一律用「每只基金 × 协方差矩阵」，不再用板块代理。

三个错配（v2 要治的就是这三个）
--------------------------------
1) 资本错配：大量现金/短债让账户波动看起来很低，但资金风险贡献为 0、
   收益也接近 0 —— 曲线看起来稳，是「钱没下水」的假象，不是风险管理的结果。
2) 风险错配：占比很小的单只高波动基金可以贡献远超其权重的组合风险；
   只看权重占比看不见这种集中。
3) 路径错配：成本口径收益率会掩盖「换手重置成本」，真实路径回撤远大于
   账面加权收益 —— 必须用净值路径峰值→谷底衡量。

口径铁律
--------
- 波动率 = 近 250 个交易日累计净值日收益的标准差 × √244；不足 60 日不参与协方差
- 权重分母 = 账户本金（含现金）；现金波动与相关性均记 0
- 风险贡献 rc_i = w_i·(Σ_j w_j σ_ij)/σ_p²，Σrc_i 恒等于 100%
- 交易日交集过短（QDII 净值日不一致）时退化到对角近似，并在输出标 `approx_cov`
- 不估算、不补数：取数失败的品种在输出里明确缺位，不参与风险贡献分配

用法
----
  python3 tools/fundkit/run.py risk              # 中文可执行清单
  python3 tools/fundkit/run.py risk --json       # 机器可读
  python3 tools/fundkit/run.py risk --vol 0.10   # 临时覆盖目标波动
  python3 tools/fundkit/run.py risk --quick      # 跳过规模/同指数检查（更快）
"""
import argparse
import datetime
import json
import math
import os
import sys

from . import paths

from . import fund_source as fs  # noqa: E402
from . import position as pos    # noqa: E402

STRATEGY_PATH = str(paths.strategy_path())
ANN = math.sqrt(244)
VOL_WINDOW = 250          # 波动率回看窗口（交易日）
MIN_DAYS = 60             # 参与协方差计算的最少交易日

# 目标波动率默认值（可被 策略.json → accounts.{X}.stable_growth.vol_target_pct 覆盖）
DEFAULT_TARGET = {"A": 9.5, "B": 8.5}
DEFAULT_RC_CAP = 20.0     # 单只风险贡献上限（%）
DEFAULT_HIVOL_CAP = 12.0  # 年化波动 >30% 的品种，权重合计上限（%）
# 风险贡献的判定容差（pp）。20.2% vs 20% 这种是四舍五入噪声，不是超限；
# 不留容差会让输出里冒出一堆「差额 ¥13」的无意义订单。
RC_TOL = 0.5
HIVOL_THRESHOLD = 30.0


# ------------------------------------------------------------------ 统计
def _series(code):
    try:
        h = fs.fetch_history(code)
    except Exception:                                  # noqa: BLE001
        return {}
    return {d: v for d, v in ((h or {}).get("series") or [])[-400:]}


def _vol_from_series(ser, n=VOL_WINDOW):
    ds = sorted(ser)
    if len(ds) < MIN_DAYS + 1:
        return None
    vals = [ser[d] for d in ds[-(n + 1):]]
    if any(not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in vals):
        return None
    rs = [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals)) if vals[i - 1]]
    if len(rs) < 2:
        return None
    m = sum(rs) / len(rs)
    return math.sqrt(sum((x - m) ** 2 for x in rs) / (len(rs) - 1)) * ANN * 100


def _cov(codes, series):
    """返回 (codes_ok, cov, vols, approx)。cov 的单位是日收益方差。"""
    ok = [c for c in codes if _vol_from_series(series.get(c) or {}) is not None]
    if not ok:
        return [], {}, {}, True
    common = sorted(set.intersection(*[set(series[c]) for c in ok]))[-VOL_WINDOW:]
    if len(common) < MIN_DAYS:
        return ok, {}, {c: _vol_from_series(series[c]) for c in ok}, True
    R = {c: [(series[c][common[i]] / series[c][common[i - 1]] - 1)
             for i in range(1, len(common))] for c in ok}
    n = len(common) - 1
    mu = {c: sum(R[c]) / n for c in ok}
    cov = {}
    for i, a in enumerate(ok):
        for b in ok[i:]:
            v = sum((R[a][k] - mu[a]) * (R[b][k] - mu[b]) for k in range(n)) / (n - 1)
            cov[(a, b)] = cov[(b, a)] = v
    return ok, cov, {c: math.sqrt(cov[(c, c)]) * ANN * 100 for c in ok}, False


def _pvol(w, ok, cov, vols, approx):
    if approx:
        return math.sqrt(sum((w.get(c, 0) * (vols.get(c) or 0) / 100) ** 2
                             for c in ok)) * 100, None
    var = sum(w.get(a, 0) * w.get(b, 0) * cov[(a, b)] for a in ok for b in ok)
    return math.sqrt(max(var, 0)) * ANN * 100, var


def _rc(w, ok, cov, var):
    if not var or var <= 0:
        return {}
    return {c: sum(w.get(c, 0) * w.get(d, 0) * cov[(c, d)] for d in ok) / var * 100
            for c in ok}


def _weight_for_rc(w, target, cap_pct, ok, cov, vols, approx):
    """二分求「target 权重降到多少，其风险贡献恰为 cap_pct」"""
    if approx:
        tot = sum((w.get(c, 0) * (vols.get(c) or 0) / 100) ** 2 for c in ok)
        if tot <= 0 or not vols.get(target):
            return w.get(target, 0)
        return math.sqrt(cap_pct / 100.0 * tot) / (vols[target] / 100)
    lo, hi = 0.0, w.get(target, 0)
    for _ in range(60):
        mid = (lo + hi) / 2
        w2 = dict(w)
        w2[target] = mid
        _, var2 = _pvol(w2, ok, cov, vols, approx)
        rc = (mid * sum(w2.get(d, 0) * cov[(target, d)] for d in ok) / var2 * 100) if var2 else 0
        hi, lo = (mid, lo) if rc > cap_pct else (hi, mid)
    return lo


def _solve_scale(w, ok, cov, vols, target_pct, approx, freed=None):
    """求风险资产的统一缩放系数 k，使组合波动降到 target_pct。

    freed：不参与缩放、也不产生波动的品种（债券）。缩放腾出的资金默认为
    现金/短债（0 波动），这与「减仓后钱回到现金」的真实路径一致。
    """
    if not target_pct:
        return 1.0
    keep = set(freed or ())
    base = {c: v for c, v in w.items() if c in keep}

    def vol_at(k):
        w2 = dict(base)
        for c in ok:
            if c not in keep:
                w2[c] = w.get(c, 0) * k
        return _pvol(w2, ok, cov, vols, approx)[0]

    if vol_at(0.0) >= target_pct:
        return 0.0
    if vol_at(1.0) <= target_pct:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(50):
        mid = (lo + hi) / 2
        if vol_at(mid) < target_pct:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ------------------------------------------------------------------ 决策层
# 为什么要有这一层（2026-11-05 用户反馈）：
#   第一版 `risk` 输出的是「诊断表 + 一堆并列动作」，同一只基金会同时出现在
#   「风险贡献超限减 ¥394」和「高波动权重超限减 ¥443」两条里，读者还得自己做减法。
#   分析可以并列，**操作不能并列** —— 落到下单只能是「这只卖多少、那只买多少」。
#   所以这里按 P0→P4 顺序依次施加到一份目标权重上，每步重算约束，
#   最后用「目标权重 − 当前权重」一次性生成不重叠的订单。
PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "P4": 4}
PRIORITY_LABEL = {
    "P0": "破止损·立即",
    "P1": "风控减仓·本周",
    "P2": "止盈落袋·本周",
    "P3": "现金部署·按批次",
    "P4": "归并再平衡·季度",
}


def _fit_single(plan, c, vol_tgt, ok, cov, vols, approx, iters=28):
    """二分求「只动 c 这一只」时，能把组合波动压到 vol_tgt 的最大权重。

    波动关于权重单调，可行区间是 [0, 当前权重]，端点可行则二分找最大可行点。
    """
    cur = plan.get(c, 0.0)
    if cur <= 0:
        return cur
    if _pvol(plan, ok, cov, vols, approx)[0] <= vol_tgt:
        return cur
    if _pvol({**plan, c: 0.0}, ok, cov, vols, approx)[0] > vol_tgt:
        return 0.0                      # 全清也不够，先清掉这只
    lo, hi = 0.0, cur
    for _ in range(iters):
        mid = (lo + hi) / 2
        if _pvol({**plan, c: mid}, ok, cov, vols, approx)[0] <= vol_tgt:
            lo = mid
        else:
            hi = mid
    return lo


def _plan(w, pos_list, ok, cov, vols, approx, cap, *, stop_loss, exempt_stop,
          rc_cap, hivol_cap, hivol_thr, tp_rows, thin_codes, force_exit_codes,
          vol_tgt=None, bond_codes=frozenset(), rc_tol=RC_TOL, min_trade=500.0):
    """返回 (orders, plan_w, notes)。orders 每只基金最多一条，买卖不重叠。

    实现要点：所有约束（止损/风险贡献/高波动权重/清盘/止盈/过薄）按 P0→P4 顺序
    套在**同一个** plan 上，最后用「plan − 当前」一次生成订单。所以不会出现
    「风险贡献要减 ¥394、高波动权重又要求减 ¥443」这种两笔互相重叠的建议 ——
    那是把并行约束当成串行动作的错。
    """
    plan = dict(w)
    prios, facts, notes = {}, {}, []
    stop_limits = {"stop_loss": stop_loss, "stop_loss_exempt_sectors": exempt_stop}
    states = {p["code"]: pos.stop_state(p, stop_limits) for p in pos_list}
    frozen = {c for c, state in states.items() if state["frozen"]}

    def mark(c, p, **kw):
        cur = prios.get(c)
        prios[c] = p if cur is None or PRIORITY_ORDER[p] < PRIORITY_ORDER[cur] else cur
        f = facts.setdefault(c, {})
        for k, v in kw.items():
            if v is None:
                continue
            if k == "hv_cut":
                f[k] = round(f.get(k, 0.0) + v, 6)      # 多轮累计
            elif k not in f:
                f[k] = v                                # 首轮取值，反映未处理前状态

    def why(c):
        """把多轮微调收敛成一句人能读的理由。"""
        f = facts.get(c) or {}
        b = []
        if "stop_ret" in f:
            b.append(f"收益率 {f['stop_ret']:+.2f}% 已破 {stop_loss * 100:.0f}% 止损线")
        if f.get("scale"):
            b.append("该份额规模 <1 亿，清盘风险")
        if "rc" in f:
            b.append(f"风险贡献 {f['rc']:.1f}% 超 {rc_cap:.0f}% 上限")
        if "hv" in f:
            cut = f.get("hv_cut", 0) * 100
            tail = f"，本只让出 {cut:.2f}pp" if cut >= 0.01 else ""
            b.append(f"高波动权重 {f['hv']:.2f}% 超 {hivol_cap:.0f}% 上限{tail}")
        if "tp" in f:
            ret, tier, keep = f["tp"]
            b.append(f"浮盈 {ret:+.1f}% 触及 +{tier:.0f}% 档，按阶梯保留 {keep:.0f}%")
        if "vol_gap" in f:
            v, t = f["vol_gap"]
            b.append(f"波动 {v:.2f}% 超目标 {t}%，本只单独减仓即可收敛")
        if f.get("thin"):
            b.append("权重过薄，归并")
        return "；".join(b) or "结构调整"

    # ---- P0 破止损（黄金等豁免板块跳过）----
    for p in pos_list:
        c, ret = p["code"], p.get("est_ret")
        if c in frozen:
            continue
        if states[c]["breached"] and plan.get(c, 0) > 0:
            plan[c] = 0.0
            mark(c, "P0", stop_ret=ret)

    # ---- P1a 风险贡献超限：逐只压到上限，每步重算 ----
    for _ in range(len(ok)):
        var = _pvol(plan, ok, cov, vols, approx)[1]
        rc = _rc(plan, ok, cov, var)
        eligible = [c for c in rc if c not in frozen]
        worst = max(eligible, key=lambda c: rc[c]) if eligible else None
        if not worst or rc.get(worst, 0) <= rc_cap + rc_tol:
            break
        keep = _weight_for_rc(plan, worst, rc_cap, ok, cov, vols, approx)
        if keep >= plan.get(worst, 0) - 1e-9:
            break
        mark(worst, "P1", rc=rc[worst])
        plan[worst] = keep

    # ---- P1b 高波动权重超限：继续减「波动×权重」最大的那只 ----
    for _ in range(len(ok)):
        hv = sum(plan.get(c, 0) * 100 for c in ok if (vols.get(c) or 0) > hivol_thr)
        if hv <= hivol_cap:
            break
        cands = [c for c in ok if c not in frozen
                 and (vols.get(c) or 0) > hivol_thr and plan.get(c, 0) > 0]
        if not cands:
            break
        c = max(cands, key=lambda x: (vols.get(x) or 0) * plan.get(x, 0))
        need = (hv - hivol_cap) / 100.0
        cut = min(plan[c], need)
        plan[c] -= cut
        mark(c, "P1", hv=hv, hv_cut=cut)

    # ---- P1c 单一份额规模 < 1 亿：清出（清盘风险）----
    for c in force_exit_codes:
        if c not in frozen and plan.get(c, 0) > 0:
            plan[c] = 0.0
            mark(c, "P1", scale=True)

    # ---- P1d 波动仍超目标：用「单只最小代价」把波动收敛回目标 ----
    # 之前的实现只有「风险贡献上限」和「高波动权重上限」两个约束，波动目标本身没有
    # 订单生成器 —— 账户波动明显超目标时，工具却只给一点点减仓，远不够。
    # 这里只动一只：二分求出「单只减到多少刚好达标」，取代价最小的那只，最多 3 轮。
    if vol_tgt:
        for _ in range(3):
            v_now = _pvol(plan, ok, cov, vols, approx)[0]
            if v_now <= vol_tgt + 0.02:
                break
            nonbond = [c for c in ok if c not in bond_codes and c not in frozen
                       and plan.get(c, 0) > 0]
            if not nonbond:
                break
            best, best_cost = None, None
            for c in nonbond:
                nw = _fit_single(plan, c, vol_tgt, ok, cov, vols, approx)
                cost = (plan[c] - nw) * cap
                if cost > 1 and (best_cost is None or cost < best_cost):
                    best, best_cost = c, cost
            if best is None:
                break
            nw = _fit_single(plan, best, vol_tgt, ok, cov, vols, approx)
            mark(best, "P1", vol_gap=(v_now, vol_tgt))
            plan[best] = nw

    # ---- P2 止盈 ----
    for t in tp_rows:
        c = t["code"]
        if c in frozen or plan.get(c, 0) <= 0:
            continue
        neww = plan[c] * t["keep_pct"] / 100.0
        if neww < plan[c]:
            mark(c, "P2", tp=(t["ret_pct"], t["tier_ret_pct"], t["keep_pct"]))
            plan[c] = neww

    # ---- P4 过薄归并（已有更高优先级订单的不动）----
    for c in thin_codes:
        if c not in frozen and plan.get(c, 0) > 0 and PRIORITY_ORDER.get(prios.get(c), 9) > 4:
            plan[c] = 0.0
            mark(c, "P4", thin=True)

    # ---- 生成订单；差额不足门槛则**回滚** plan，不能留一条执行不了的影子权重 ----
    name_of = {p["code"]: p.get("name") for p in pos_list}
    orders, blocked = [], 0
    for c in list(plan):
        diff = (plan.get(c, 0) - w.get(c, 0)) * cap
        if abs(diff) < 1e-8:
            continue
        if abs(diff) < min_trade and prios.get(c) != "P0":
            blocked += 1
            notes.append({"code": c, "gap": round(abs(diff), 2), "reason": why(c)})
            plan[c] = w.get(c, 0)          # 小额再平衡回滚；硬止损不受门槛豁免
            continue
        orders.append({
            "acct": None, "priority": prios.get(c, "P4"),
            "side": "卖出" if diff < 0 else "买入",
            "code": c, "name": name_of.get(c, c),
            "amount": round(abs(diff), 2),
            "nav_date": next((p.get("nav_date") for p in pos_list if p["code"] == c), None),
            "status": "待执行核对" if prios.get(c) == "P0" else "待复核方案",
            "executable": False,
            "preconditions": (["核对未执行/已执行交易、最新持仓、份额与赎回费"]
                              + (["核对止盈冷却期及已执行档位"] if prios.get(c) == "P2" else [])),
            "weight_from_pct": round(w.get(c, 0) * 100, 2),
            "weight_to_pct": round(plan.get(c, 0) * 100, 2),
            "reason": why(c),
        })
    orders.sort(key=lambda o: (PRIORITY_ORDER[o["priority"]],
                               -o["amount"] if o["side"] == "卖出" else o["amount"]))
    orders_blocked = blocked
    return orders, plan, notes, orders_blocked


# ------------------------------------------------------------------ 主计算
def build(snapshot_date=None, targets=None, quick=False):
    cfg = pos.load_strategy(STRATEGY_PATH)  # 配置读取失败时停止，不能换成默认策略出建议
    daily = pos.run(snapshot_date=snapshot_date)

    rules = cfg.get("stable_growth_rules") or {}
    tp_cfg = rules.get("take_profit_ladder") or {}
    rb_cfg = rules.get("risk_budget") or {}
    dp_cfg = rules.get("capital_deployment") or {}
    pd_cfg = rules.get("position_discipline") or {}
    alerts = cfg.get("alerts") or {}
    min_scale = alerts.get("fund_min_scale_yi", 10.0)

    tgt_map = dict(DEFAULT_TARGET)
    for k, acc in (cfg.get("accounts") or {}).items():
        v = ((acc.get("stable_growth") or {}).get("vol_target_pct"))
        if v:
            tgt_map[k] = v
    if targets:
        tgt_map.update(targets)

    out = {"as_of": daily.get("snapshot_date"),
           "market_latest_nav": daily.get("market_latest_nav_date"),
           "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
           "targets": tgt_map, "accounts": {}}

    for acct, info in (daily.get("accounts") or {}).items():
        cap = info.get("capital") or 0
        pos_list = [p for p in (info.get("positions") or []) if (p.get("cur_mv") or 0) > 0]
        codes = [p["code"] for p in pos_list]
        series = {c: _series(c) for c in codes}
        risk_data_issues = []
        for p in pos_list:
            c, nav_date = p["code"], p.get("nav_date")
            hist = series[c]
            last_date = max(hist, default=None)
            if last_date and nav_date and last_date < nav_date:
                risk_data_issues.append({"code": c, "name": p["name"],
                                        "history_date": last_date, "nav_date": nav_date,
                                        "reason": f"历史净值仅至 {last_date}，未覆盖净值日 {nav_date}"})
                series[c] = {}  # 非空旧缓存不能提供当前风险/部署判断
        ok, cov, vols, approx = _cov(codes, series)
        w = {p["code"]: p["cur_mv"] / cap for p in pos_list}
        missing_risk = [p["name"] for p in pos_list if p["code"] not in ok]
        frozen_positions = [{"code": p["code"], "name": p["name"],
                             "reasons": pos.judgement_blockers(p)}
                            for p in pos_list if pos.judgement_blockers(p)]
        risk_complete = not missing_risk and not frozen_positions
        # 不把已覆盖子集的波动当成整个账户的波动。
        vol, var = _pvol(w, ok, cov, vols, approx) if risk_complete else (None, None)
        cash = info.get("cash") or 0
        invested = (cap - cash) / cap * 100 if cap else None
        acct_sg = (cfg.get("accounts", {}).get(acct) or {}).get("stable_growth") or {}
        vol_tgt = tgt_map.get(acct)
        rc_cap = acct_sg.get("max_single_risk_contrib_pct") or rb_cfg.get(
            "max_single_risk_contrib_pct", DEFAULT_RC_CAP)
        hivol_cap = acct_sg.get("max_high_vol_weight_pct") or rb_cfg.get(
            "max_high_vol_weight_pct", DEFAULT_HIVOL_CAP)
        rc_tol = rb_cfg.get("risk_contrib_tolerance_pp", RC_TOL) or RC_TOL
        rc = _rc(w, ok, cov, var)
        hivol = sum(w[c] * 100 for c in ok
                    if (vols.get(c) or 0) > rb_cfg.get("high_vol_threshold_pct", HIVOL_THRESHOLD))

        # ---- 波动目标缺口：统一缩放到目标波动需要减多少钱 ----
        # 债券腿不参与缩放（它本来就不贡献波动），腾出的钱回现金/短债
        bond_codes = {p["code"] for p in pos_list if p.get("sector") == "债券"}
        risk_mv = sum((p.get("cur_mv") or 0) for p in pos_list
                      if p.get("sector") != "债券")
        k = (_solve_scale(w, ok, cov, vols, vol_tgt, approx, freed=bond_codes)
             if risk_complete and vol_tgt else 1.0)
        vol_plan = {
            "risk_mv": round(risk_mv, 0),
            "scale_k": round(k, 3),
            "cut_amount": round(risk_mv * (1 - k)) if k < 0.999 else 0,
            "note": ("已超目标，需把非债券资产缩到 %.0f%% 才能回到 %.2f%%（约减 ¥%s）"
                     % (k * 100, vol_tgt, f"{risk_mv * (1 - k):,.0f}")) if k < 0.999 else "在目标波动内",
        }

        if not risk_complete:
            vol_plan.update(scale_k=None, cut_amount=None, note="数据不足，不计算账户减仓目标")

        # ---- 单只风险贡献 ----
        rc_rows = []
        for p in sorted(pos_list, key=lambda x: -(rc.get(x["code"]) or -1)):
            c = p["code"]
            r = rc.get(c)
            row = {"code": c, "name": p.get("name"), "sector": p.get("sector"),
                   "bucket": p.get("bucket"), "mv": round(p.get("cur_mv") or 0, 2),
                   "weight_pct": round(w[c] * 100, 2),
                   "vol_pct": round(vols.get(c) or 0, 2) if vols.get(c) else None,
                   "rc_pct": round(r, 1) if r is not None else None,
                   "breach": bool(r is not None and r > rc_cap + rc_tol)}
            if row["breach"]:
                keep = _weight_for_rc(w, c, rc_cap, ok, cov, vols, approx)
                row["suggest_weight_pct"] = round(keep * 100, 2)
                row["trim_amount"] = round((w[c] - keep) * cap, 0)
            rc_rows.append(row)

        # ---- 止盈阶梯 ----
        tp_rows, tp_total = [], 0.0
        if tp_cfg.get("enabled", True):
            exempt = set(tp_cfg.get("exempt_sectors") or [])
            uplift = tp_cfg.get("index_threshold_uplift_pp", 0) or 0
            idx_sectors = set(tp_cfg.get("index_sectors") or [])
            for p in pos_list:
                ret = p.get("est_ret")
                if (ret is None or not math.isfinite(ret) or p.get("sector") in exempt
                        or pos.judgement_blockers(p)):
                    continue
                bump = uplift if p.get("sector") in idx_sectors else 0
                keep, hit = None, None
                for t in sorted(tp_cfg.get("tiers") or [], key=lambda x: x["ret_pct"]):
                    if ret >= t["ret_pct"] + bump:
                        keep, hit = t["keep_pct"], t
                if hit is None:
                    continue
                trim = (p.get("cur_mv") or 0) * (1 - keep / 100.0)
                tp_total += trim
                tp_rows.append({"code": p["code"], "name": p.get("name"),
                                "sector": p.get("sector"), "ret_pct": round(ret, 2),
                                "tier_ret_pct": hit["ret_pct"] + bump, "keep_pct": keep,
                                "trim_amount": round(trim, 0),
                                "destination": tp_cfg.get("destination", "债券")})

        # ---- 资金利用率：上限先定，缺口等交易后现金算出来再定 ----
        # （卖出会把现金推高，用快照现金算部署额会低估；见下方部署计划处的注释）
        cash_cap = acct_sg.get("cash_cap_pct") or dp_cfg.get("cash_cap_pct", 10)
        nb = dp_cfg.get("batches", 6)

        # ---- 品种纪律 ----
        max_n = pd_cfg.get("max_positions", 8)
        min_w = pd_cfg.get("min_weight_pct", 3.0)
        thin_exempt = set(pd_cfg.get("min_weight_exempt_sectors") or ["黄金", "债券"])
        disc = {"count": len(pos_list), "max_positions": max_n,
                "over_count": max(len(pos_list) - max_n, 0),
                "thin": [{"code": p["code"], "name": p.get("name"),
                          "weight_pct": round(w[p["code"]] * 100, 2),
                          "amount": round(p.get("cur_mv") or 0, 0)}
                         for p in pos_list if w[p["code"]] * 100 < min_w
                         and p.get("sector") not in thin_exempt],
                "scale": [], "duplicate": []}
        if not quick:
            for p in pos_list:
                try:
                    yi = (fs.fetch_scale(p["code"]) or {}).get("scale_yi")
                except Exception:                      # noqa: BLE001
                    yi = None
                if yi is not None and yi < min_scale:
                    # 坑：东财返回的 scale_yi 是**单个份额类别**的规模，
                    # 不是基金总规模。同一只基金 A/C 类分开报数，单看一个份额
                    # 会误判成规模不达标。所以分级放宽，并要求核对同基金
                    # 其他份额合计，不做「强制清仓」结论。
                    lv = "L2清盘风险" if yi < 1 else ("L1核对合计" if yi < 5 else "L1观察")
                    disc["scale"].append({"code": p["code"], "name": p.get("name"),
                                          "scale_yi": yi, "min_scale_yi": min_scale,
                                          "level": lv,
                                          "note": "单一份额口径，须核对同基金 A/C 合计再判定"})
            by_idx = {}
            for p in pos_list:
                try:
                    idx = (fs.fetch_detail(p["code"]) or {}).get("index_name") or ""
                except Exception:                      # noqa: BLE001
                    idx = ""
                if idx and idx != "--":
                    by_idx.setdefault(idx, []).append(
                        {"code": p["code"], "name": p.get("name"),
                         "amount": round(p.get("cur_mv") or 0, 0)})
            disc["duplicate"] = [{"index": k, "funds": v,
                                  "total": round(sum(x["amount"] for x in v), 0),
                                  "total_pct": round(sum(x["amount"] for x in v) / cap * 100, 2)}
                                 for k, v in by_idx.items() if len(v) > 1]

        # ---- 决策层：一次性生成不重叠的订单 ----
        over_vol = bool(vol_tgt and vol is not None and vol > vol_tgt)
        stop_loss = cfg["accounts"][acct]["limits"]["stop_loss"]
        exempt_stop = set(((cfg.get("accounts", {}).get(acct) or {})
                           .get("limits", {}).get("stop_loss_exempt_sectors") or []))
        # 单份额规模不等于全基金规模；核对 A/C 合计前仅提示，不自动清仓。
        force_exit = []
        # 最小交易额按本金比例浮动，不用固定金额。
        # 坑：固定 ¥500 在万元级的小账户上等于 3%+ 本金，小账户的每一处
        # 超限缺口（一两百元级）都过不了门槛，工具于是永远输出"本次不动" ——
        # 看起来是谨慎，实际是把决策权彻底让渡掉了。改成 max(¥150, 本金×1%)：
        # 既挡掉几十元的噪声单，又不至于让千元级的结构性修正无路可走。
        min_trade = max(float(rb_cfg.get("min_trade_floor_yuan", 150) or 150),
                        cap * (rb_cfg.get("min_trade_pct", 1.0) or 1.0) / 100.0)
        orders, plan_w, notes, blocked = _plan(
            w, pos_list, ok if risk_complete else [], cov, vols, approx, cap,
            stop_loss=stop_loss, exempt_stop=exempt_stop,
            rc_cap=rc_cap, hivol_cap=hivol_cap,
            hivol_thr=rb_cfg.get("high_vol_threshold_pct", HIVOL_THRESHOLD),
            tp_rows=tp_rows,
            thin_codes=[t["code"] for t in disc["thin"]],
            force_exit_codes=force_exit, vol_tgt=vol_tgt if risk_complete else None,
            bond_codes=frozenset(bond_codes), rc_tol=rc_tol, min_trade=min_trade)

        for order in orders:
            order["acct"] = acct
        sell_total = sum(o["amount"] for o in orders if o["side"] == "卖出")
        buy_total = sum(o["amount"] for o in orders if o["side"] == "买入")

        # 计划投入与现金均按当前持仓/固定本金计算，不能混入快照市值。
        plan_inv = sum(plan_w.values()) * 100
        plan_cash = 100 - plan_inv
        plan_vol = _pvol(plan_w, ok, cov, vols, approx)[0] if risk_complete else None

        # 执行后仍超目标：如实说残留多少，并给出「靠合并只数解决」的路径
        residual = round(plan_vol - vol_tgt, 2) if vol_tgt and plan_vol is not None else None
        if residual is not None and abs(residual) < 0.005:
            residual = 0.0
        resid_advice = None
        if residual is not None and residual > 0.05:
            resid_advice = (
                f"执行后波动 {plan_vol:.2f}%，仍超目标 {residual:.2f}pp。剩余缺口每只都低于 "
                f"¥{min_trade:,.0f} 门槛，继续拆小单不经济；一次解决只能靠合并同类 —— "
                f"只数 {disc.get('count')} → ≤{disc.get('max_positions')}")

        # 现金部署作为 P3 批次单（不进入 plan_w，因为它是多批次的时序动作）
        # 硬约束：风险贡献已超限的品种，绝不能用新钱去加 —— 高位小额补仓
        # 会把成本从浮盈拖成浮亏，这是「涨完才加」的典型教训。
        over_cap = [c for c in ok if (rc.get(c) or 0) > rc_cap + rc_tol]
        names = {p["code"]: p["name"] for p in pos_list}
        avoid_txt = (f"｜不加 {'、'.join(names[c] for c in over_cap)}（风险贡献已超 {rc_cap:.0f}%）"
                     if over_cap else "")
        # 部署额以「交易后现金」为基数。坑（2026-11-05）：用快照现金算缺口时，A 卖出
        # ¥919 后现金升到 45.44%，却仍只部署 ¥6,169，于是"现金归位到上限内"是假的
        # —— 实际留了 14.59% 现金，超 10% 上限。
        excess = max(plan_cash / 100.0 * cap - cap * cash_cap / 100.0, 0)
        split = dict(dp_cfg.get("default_split") or {"equity": 60, "bond": 40})
        split_note = None
        # 加权益必须留出波动余量。用「>目标」判定时，B 刚被压到 8.50% 就立刻按 60%
        # 加权益 —— 等于一边减仓一边加仓。要求至少低于目标 0.3pp 才允许权益批次。
        eq_buf = dp_cfg.get("equity_add_vol_buffer_pp", 0.3)
        if vol_tgt and plan_vol is not None and plan_vol > vol_tgt - eq_buf:
            split = {"equity": 0, "bond": 100}
            split_note = (f"交易后波动 {plan_vol:.2f}% 距目标 {vol_tgt}% 不足 {eq_buf}pp 余量，"
                          f"本批资金全部进债券腿，权益批次延后")
        # 风控减仓的卖出所得单独锁定进债券腿，不参与权益分配
        sell_to_bond = min(sell_total, excess)
        rest = max(excess - sell_to_bond, 0)
        eq_batch = rest * split["equity"] / 100.0 / nb if nb else 0
        bd_batch = ((rest * split["bond"] / 100.0) + sell_to_bond) / nb if nb else 0
        if sell_total > 0:
            split_note = ((split_note + "；") if split_note else "") + \
                f"卖出所得 ¥{sell_total:,.0f} 全额进债券腿"
        per = (excess / nb) if (excess > 0 and nb) else 0.0
        deploy = {"cash": round(cash, 2),
                  "cash_pct": round(cash / cap * 100, 2) if cap else None,
                  "plan_cash_pct": round(plan_cash, 2),
                  "cash_cap_pct": cash_cap, "excess": round(excess, 0),
                  "batches": nb,
                  "per_batch": round(per, 0),
                  "interval_days": dp_cfg.get("interval_days", 14),
                  "equity_per_batch": round(eq_batch, 0),
                  "bond_per_batch": round(bd_batch, 0),
                  "sell_to_bond": round(sell_to_bond, 0),
                  "split_note": split_note,
                  "accelerators": dp_cfg.get("accelerators") or [],
                  "status": "待复核测算" if risk_complete else "数据不足，暂停部署",
                  "executable": False,
                  "preconditions": ["现金为倒推值，待人工核对支付宝实际可用余额",
                                    "卖出方案须确认执行且赎回资金已到账",
                                    "核对账户回撤守卫、入场条件及已执行批次",
                                    "确认具体产品、申购限制与配置上限"]}
        if not risk_complete:
            for field in ("excess", "per_batch", "equity_per_batch", "bond_per_batch", "sell_to_bond"):
                deploy[field] = None
        deploy_orders = []
        if risk_complete and excess > 0 and nb:
            for i in range(int(nb)):
                gap_days = i * deploy["interval_days"]
                when = "本周内（第 1 批）" if i == 0 else f"第 {i + 1} 批：约 {gap_days} 天后"
                deploy_orders.append({
                    "acct": acct, "priority": "P3", "side": "买入",
                    "code": None,
                    "name": ("债券腿（具体产品待确认）" if eq_batch <= 1
                             else "按目标缺口：宽基/全球宽基 + 债券腿（具体产品待确认）"),
                    "status": "待复核测算", "executable": False,
                    "preconditions": deploy["preconditions"],
                    "amount": round(per, 0),
                    "weight_from_pct": None, "weight_to_pct": None,
                    "when": when,
                    "avoid": over_cap,
                    "reason": (f"第 {i + 1}/{nb} 批｜交易后现金 {plan_cash:.2f}% "
                               f"超上限 {cash_cap}%"
                               + (f"｜{split_note}" if split_note else "") + avoid_txt),
                    "equity_amount": round(eq_batch, 0),
                    "bond_amount": round(bd_batch, 0),
                })

        # ---- 一句话结论：由规则梯度生成，不是文案 ----
        p0 = [o for o in orders if o["priority"] == "P0"]
        p1 = [o for o in orders if o["priority"] == "P1"]
        p2 = [o for o in orders if o["priority"] == "P2"]
        dep_txt = (f"按 {nb} 批部署现金 ¥{excess:,.0f}（首批 ¥{per:,.0f}）"
                   if excess > 0 and nb else "")
        if p0:
            verdict = (f"先清破线 {len(p0)} 只（¥{sum(o['amount'] for o in p0):,.0f}），"
                       f"其余一律不动")
        elif p1:
            p1_tot = sum(o["amount"] for o in p1)
            others = len(orders) - len(p1)
            verdict = (f"先降风险：卖 {len(orders)} 笔共 ¥{sell_total:,.0f}"
                       f"（风控减仓 {len(p1)} 笔 ¥{p1_tot:,.0f}"
                       + (f"，归并/止盈 {others} 笔 ¥{sell_total - p1_tot:,.0f}" if others else "")
                       + "）")
            verdict += ("；所得与新增资金全进债券腿，不加权益"
                        if split["equity"] == 0
                        else f"；所得进债券腿，其余现金按 {nb} 批部署 ¥{excess:,.0f}")
        elif p2:
            verdict = f"止盈 {len(p2)} 笔共 ¥{sum(o['amount'] for o in p2):,.0f}，落袋后转债券腿"
        elif blocked:
            # 超限确实存在，但每一处缺口都小于最小交易门槛 —— 如实说，不粉饰成"结构健康"
            verdict = f"有 {blocked} 处超限，但缺口都 < ¥{min_trade:,.0f}，本次不动"
            if dep_txt:
                verdict += f"；{dep_txt}"
        elif excess > 0:
            verdict = f"无需减仓；{dep_txt}"
        else:
            verdict = "结构在预算内，只做季度再平衡"


        if not risk_complete:
            verdict = ((f"已确认止损 {len(p0)} 笔，核对执行记录后处理；" if p0 else "")
                       + "数据不足，暂停风险预算判断及现金部署；其他调整仅供复核")
        else:
            verdict = "待复核方案：" + verdict

        out["accounts"][acct] = {
            "capital": cap,
            "invested_pct": round(invested, 2) if invested is not None else None,
            "risk_data_complete": risk_complete,
            "missing_risk_funds": missing_risk,
            "risk_data_issues": risk_data_issues,
            "frozen_positions": frozen_positions,
            "vol_pct": round(vol, 2) if vol is not None else None,
            "vol_invested_pct": round(vol / invested * 100, 2) if invested and vol is not None else None,
            "vol_target_pct": vol_tgt,
            "vol_gap_pp": round(vol - vol_tgt, 2) if vol_tgt and vol is not None else None,
            "vol_over": bool(over_vol),
            "high_vol_weight_pct": round(hivol, 2) if risk_complete else None,
            "high_vol_cap_pct": hivol_cap,
            "high_vol_breach": risk_complete and hivol > hivol_cap,
            "approx_cov": approx,
            "vol_plan": vol_plan,
            "risk_contributions": rc_rows,
            "take_profit": tp_rows,
            "take_profit_total": round(tp_total, 0),
            "deployment": deploy,
            "discipline": disc,
            "verdict": verdict,
            "orders": orders,
            "orders_blocked": blocked,
            "min_trade": min_trade,
            "deploy_orders": deploy_orders,
            "sell_total": round(sell_total, 0),
            "buy_total": round(buy_total, 0),
            "plan_cash_pct": round(plan_cash, 2),
            "post_deploy_cash_pct": round(max(plan_cash - excess / cap * 100, 0), 2)
            if risk_complete and excess > 0 else None,
            "plan_vol_pct": round(plan_vol, 2) if plan_vol is not None else None,
            "residual_pct": residual,
            "residual_advice": resid_advice,
            "notes": notes,
        }
    return out


# ------------------------------------------------------------------ 渲染
def render(res):
    def pct(value):
        return f"{value}%" if value is not None else "数据不足"
    L = [f"⚖ 稳定增长检查 · {res['generated_at']}｜持仓快照 {res['as_of']}"
         f"｜净值至 {res.get('market_latest_nav')}"]
    for acct, a in res["accounts"].items():
        L.append("")
        vt = a.get("vol_target_pct")
        over = " ⚠超目标" if a["vol_over"] else ""
        L.append(f"【{acct} 账户】本金 ¥{a['capital']:,.0f}｜投入 {a['invested_pct']}%"
                 f"｜波动 {pct(a['vol_pct'])}（本金）/ {pct(a['vol_invested_pct'])}（投资部分）"
                 f"｜目标 {vt}%{over}")
        # ---- 决策放最前面：先给结论和订单，诊断放在后面 ----
        L.append(f"  ▶ 结论：{a['verdict']}")
        L.append(f"  现金 ¥{a['deployment']['cash']:,.2f}（倒推值，待人工核对）")
        if a.get("missing_risk_funds"):
            L.append("  历史净值不足或过期：" + "、".join(a["missing_risk_funds"]))
        for issue in a.get("risk_data_issues") or []:
            L.append(f"  {issue['name']}：{issue['reason']}")
        for p in a.get("frozen_positions") or []:
            L.append(f"  判定冻结 {p['name']}：{'；'.join(p['reasons'])}")
        orders = a.get("orders") or []
        dq = a.get("deploy_orders") or []
        if orders:
            L.append(f"  ▶ 卖单 {sum(1 for o in orders if o['side'] == '卖出')} 笔"
                     f"（合计 ¥{a['sell_total']:,.0f}）"
                     f"｜买单 {sum(1 for o in orders if o['side'] == '买入')} 笔"
                     f"（合计 ¥{a['buy_total']:,.0f}）")
            L.append("    序 | 优先级 | 动作 | 基金名称 | 金额 | 权重变化 | 净值日期 | 状态")
            for i, o in enumerate(orders, 1):
                wt = (f"{o['weight_from_pct']}%→{o['weight_to_pct']}%"
                      if o.get("weight_from_pct") is not None else "—")
                L.append(f"    {i} | {PRIORITY_LABEL.get(o['priority'], o['priority'])} | "
                         f"{o['side']} | {o['name']} | ¥{o['amount']:,.2f} | {wt} | "
                         f"{o.get('nav_date') or '未覆盖'} | {o.get('status', '待复核方案')}")
                L.append(f"       └ {o['reason']}；{'；'.join(o.get('preconditions') or [])}")
        elif not dq:
            L.append("  ▶ 本次未生成调整方案" if a.get("risk_data_complete")
                     else "  ▶ 数据不足，暂不形成完整调仓结论")
        if dq:
            L.append(f"  ▶ 现金部署测算（待复核）{len(dq)} 批，首批 ¥{dq[0]['amount']:,.0f}")
            L.append("    前提：" + "；".join(a["deployment"]["preconditions"]))
            for o in dq[:2]:
                L.append(f"    · {o['when']}｜¥{o['amount']:,.0f}"
                         f"（权益 ¥{o['equity_amount']:,.0f} + 债券 ¥{o['bond_amount']:,.0f}）")
            if len(dq) > 2:
                L.append(f"    · … 余 {len(dq) - 2} 批，每 {a['deployment']['interval_days']} 天一批")
        post = a.get("post_deploy_cash_pct")
        if post is not None:
            L.append(f"  ▶ 调仓后（未含部署）：投入 {round(100 - a['plan_cash_pct'], 2)}%"
                     f"｜波动 {pct(a['plan_vol_pct'])}（目标 {vt}%）")
            L.append(f"  ▶ 假设部署完成：投入 {round(100 - post, 2)}%"
                     f"｜现金归位到上限内")
        else:
            L.append(f"  ▶ 假设方案执行：投入 {round(100 - a['plan_cash_pct'], 2)}%"
                     f"｜波动 {pct(a['plan_vol_pct'])}（目标 {vt}%）")
        names = {r['code']: r['name'] for r in a['risk_contributions']}
        for n in a.get("notes") or []:
            L.append(f"    · {names.get(n['code'], '未命名基金')} 差额 ¥{n['gap']:,.0f} < ¥{a['min_trade']:,.0f} 门槛，"
                     f"不动（{n['reason']}）")
        if a.get("residual_advice"):
            L.append(f"    ⚠ {a['residual_advice']}")

        # ---- 诊断明细 ----
        hv = (f"高波动(>{HIVOL_THRESHOLD:.0f}%)权重 {pct(a['high_vol_weight_pct'])}"
              f" / 上限 {a['high_vol_cap_pct']}%")
        if a["high_vol_breach"]:
            hv += " ⚠"
        L.append("")
        L.append("  ── 诊断 ──")
        L.append("        " + hv)
        if a["approx_cov"] and a.get("risk_data_complete"):
            L.append("        ⚠ 协方差退化到对角近似（QDII 净值日不一致），分散效应未计入")
        vp = a.get("vol_plan") or {}
        if vp.get("cut_amount"):
            L.append(f"        降到目标需减非债券 ¥{vp['cut_amount']:,.0f}"
                     f"（非债券 ¥{vp['risk_mv']:,.0f} 缩到 {vp['scale_k'] * 100:.0f}%）")
        L.append("  基金名称 | 权重 | 波动 | 风险贡献 | 状态")
        for r in a["risk_contributions"]:
            st = "超限" if r["breach"] else "—"
            rcs = f"{r['rc_pct']:.1f}%" if r["rc_pct"] is not None else "—"
            vs = f"{r['vol_pct']:.2f}%" if r["vol_pct"] is not None else "—"
            L.append(f"  {r['name']} | {r['weight_pct']:.2f}% | {vs} | {rcs} | {st}")
        if a["take_profit"]:
            L.append(f"  止盈阶梯命中 {len(a['take_profit'])} 只，合计 ¥{a['take_profit_total']:,.0f}")
        dis = a["discipline"]
        bits = []
        if dis["over_count"]:
            bits.append(f"只数 {dis['count']}>{dis['max_positions']}")
        if dis["thin"]:
            bits.append("过薄 " + "、".join(f"{x['name']}¥{x['amount']:,.0f}" for x in dis["thin"]))
        if dis["scale"]:
            bits.append("规模待核 " + "、".join(f"{x['name']}{x['scale_yi']}亿" for x in dis["scale"]))
        if dis["duplicate"]:
            bits.append("同指数重复 " + "；".join(
                f"{x['index']}({'+'.join(f['name'] for f in x['funds'])})"
                for x in dis["duplicate"]))
        if bits:
            L.append("  品种纪律：" + "｜".join(bits))
    L.append("")
    L.append("口径：波动率用每只基金近 250 日累计净值日收益计算，分母为账户本金（现金 0 波动）。")
    L.append("订单由「约束逐层套用后的目标权重 − 当前权重」一次算出，每只基金最多一条，不存在重叠减仓；"
             "除硬止损外，差额低于最小交易门槛的约束回滚出计划权重。")
    L.append("所有方案须核对交易记录、冷却期和实际现金；部署仍需回撤守卫/入场/选品检查。")
    L.append("A股基金：交易日 15:00 前下单，逾期顺延次日；本工具不提交交易。")
    code_map = {o['code']: o['name'] for a in res['accounts'].values() for o in a['orders']}
    if code_map:
        L.append("下单用代码对照表（仅用于搜索）：" + "；".join(f"{n} {c}" for c, n in code_map.items()))
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="稳定增长曲线检查器（风险预算/止盈/资金利用率）")
    ap.add_argument("--date", default=None, help="持仓快照日期 YYYY-MM-DD")
    ap.add_argument("--vol", type=float, default=None, help="统一覆盖目标波动率（如 0.10 表示 10%%）")
    ap.add_argument("--quick", action="store_true", help="跳过规模与同指数检查（少 20+ 次网络请求）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    targets = None
    if args.vol:
        v = args.vol * 100 if args.vol < 1 else args.vol
        targets = {"A": v, "B": v}
    res = build(snapshot_date=args.date, targets=targets, quick=args.quick)
    print(json.dumps(res, ensure_ascii=False, indent=1) if args.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
