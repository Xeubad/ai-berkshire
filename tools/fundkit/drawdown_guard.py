#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
drawdown_guard — 账户级回撤控制（策略.json 的可执行判定层）

背景：
原策略只有「单基金 -20% 止损」，没有账户级回撤线，导致账户整体
从浮盈一路跌到浮亏、回撤二十多个百分点，全程没有任何机制提醒降仓。
本脚本补上这一层。

设计要点：
1. **按账户独立**判定，绝不合并多个账户。
2. **不追溯执行**：启用时账户处于亏损区间，规则先不激活（armed=false）。
   只有收益率回到 ≥0% 才建立 active_peak 并开始执法 —— 否则等于在低位补刀。
3. 阈值、激活条件全部从 策略.json 读取，脚本不硬编码。
4. 只判定，不做解读；命中后给「动作」而不是「情绪」。

用法：
    python3 tools/fundkit/run.py guard                     # 人类可读
    python3 tools/fundkit/run.py guard --json              # 机器可读
    python3 tools/fundkit/run.py guard --apply             # 写回状态文件
    python3 tools/fundkit/run.py guard --daily-json /tmp/x.json   # 复用已有持仓 JSON，跳过重复取数
"""

import argparse
import datetime
import json
import os
import subprocess
import sys

from . import paths

ROOT = str(paths.home())
STRATEGY = str(paths.strategy_path())
DAILY = str(paths.home() / "05-工具开发" / "fund_daily.py")


def load_daily(path=None):
    if path:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    out = subprocess.check_output(
        [sys.executable, DAILY, "--json"], cwd=ROOT, timeout=180
    )
    return json.loads(out.decode("utf-8"))


def build_state(cfg, accts):
    """状态文件不存在时，按当前收益率初始化（不激活）。"""
    return {
        "version": "1.0",
        "created_at": datetime.date.today().isoformat(),
        "note": "账户级回撤控制状态文件，由 drawdown_guard.py 维护。",
        "accounts": {
            k: {
                "armed": False,
                "active_peak": None,
                "armed_at": None,
                "last_ret": None,
                "last_risk_pct": None,
                "last_checked": None,
            }
            for k in accts
        },
    }


def highest_threshold(cfg, dd):
    """取已命中的最高档阈值。"""
    hit = None
    for t in sorted(cfg["thresholds"], key=lambda x: x["drawdown_pp"]):
        if dd >= t["drawdown_pp"]:
            hit = t
    return hit


def evaluate(cfg, state, daily, now):
    act = cfg["activation"]
    trigger = act["trigger_ret_pp"]
    exclude = set(cfg.get("reduce_exclude_sectors", []))
    out = []

    for acc_key, acc in daily["accounts"].items():
        if acc_key not in state["accounts"]:
            state["accounts"][acc_key] = build_state(cfg, [acc_key])["accounts"][acc_key]

        s = state["accounts"][acc_key]
        ret = acc.get("weighted_ret")
        capital = acc.get("capital") or 0
        positions = acc.get("positions") or []
        risk_mv = sum(p.get("cur_mv", 0) for p in positions
                      if p.get("sector") not in ("债券",))
        risk_pct = round(risk_mv / capital * 100, 2) if capital else None

        s["last_ret"] = ret
        s["last_risk_pct"] = risk_pct
        s["last_checked"] = now

        rec = {
            "account": acc_key,
            "weighted_ret": ret,
            "risk_pct": risk_pct,
            "armed": s.get("armed", False),
            "active_peak": s.get("active_peak"),
            "drawdown_pp": None,
            "triggered": None,
            "events": [],
        }

        if ret is None:
            rec["events"].append({"level": "L1", "type": "数据缺失",
                                  "detail": "加权收益率不可用，本账户跳过判定"})
            out.append(rec)
            continue

        # ---- 激活判定 ----
        if not s.get("armed"):
            if ret >= trigger:
                s["armed"] = True
                s["active_peak"] = ret
                s["armed_at"] = now
                rec["armed"] = True
                rec["active_peak"] = ret
                rec["events"].append({
                    "level": "L2", "type": "回撤控制激活",
                    "detail": f"加权收益率 {ret:+.2f}% 已回到激活线 {trigger:+.1f}%，"
                              f"以该点为 active_peak 开始执法"})
            else:
                rec["events"].append({
                    "level": "L0", "type": "未激活",
                    "detail": f"当前 {ret:+.2f}%，距激活线 {trigger:+.1f}% 还差 "
                              f"{trigger - ret:.2f}pp；本轮不追溯执行，仅记录"})
            out.append(rec)
            continue

        # ---- 已激活：更新峰值并判定 ----
        s["active_peak"] = max(s.get("active_peak", ret), ret)
        peak = s["active_peak"]
        dd = round(peak - ret, 2)
        rec["active_peak"] = round(peak, 2)
        rec["drawdown_pp"] = dd

        hit = highest_threshold(cfg, dd)
        if hit:
            rec["triggered"] = hit
            detail = (f"从峰值 {peak:+.2f}% 回撤 {dd:.2f}pp ≥ {hit['drawdown_pp']}pp｜"
                      f"{hit['note']}")
            if hit["action"] == "cap_risk_exposure" and risk_pct is not None:
                over = round(risk_pct - hit["cap_pct"], 2)
                if over > 0:
                    detail += (f"｜当前权益 {risk_pct:.2f}% > 上限 {hit['cap_pct']}%，"
                               f"需减约 ¥{over / 100 * capital:.0f}"
                               f"（不含 {', '.join(sorted(exclude))}）")
                else:
                    detail += f"｜当前权益 {risk_pct:.2f}% 已在上限内，无需减仓"
            rec["events"].append({"level": hit["level"], "type": "回撤阈值命中",
                                  "action": hit["action"], "detail": detail})
        else:
            nxt = min((t["drawdown_pp"] for t in cfg["thresholds"]
                       if t["drawdown_pp"] > dd), default=None)
            rec["events"].append({
                "level": "L0", "type": "未命中",
                "detail": f"回撤 {dd:.2f}pp" +
                          (f"，距下一档 {nxt}pp 还差 {nxt - dd:.2f}pp" if nxt else "，已无更高档")})

        out.append(rec)
    return out


def fmt(cfg, rows, now):
    lines = [f"🛡 账户级回撤控制 · {now}",
             f"峰值口径 {cfg['peak_metric']}｜权益口径 {cfg['risk_exposure_definition']}",
             f"激活条件 收益率 ≥ {cfg['activation']['trigger_ret_pp']:+.1f}%（不追溯执行）",
             ""]
    for r in rows:
        lines.append(f"【{r['account']} 账户】加权 {r['weighted_ret']:+.2f}%｜"
                     f"权益 {r['risk_pct']:.2f}%｜"
                     f"状态 {'已激活' if r['armed'] else '未激活'}"
                     + (f"｜峰值 {r['active_peak']:+.2f}%｜回撤 {r['drawdown_pp']:.2f}pp"
                        if r['drawdown_pp'] is not None else ""))
        for e in r["events"]:
            lines.append(f"   [{e['level']}] {e['type']}：{e['detail']}")
        lines.append("")
    return "\n".join(lines).rstrip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--apply", action="store_true", help="写回状态文件")
    ap.add_argument("--daily-json", help="复用已有 fund_daily --json 输出")
    args = ap.parse_args()

    with open(STRATEGY, encoding="utf-8") as f:
        strategy = json.load(f)
    cfg = strategy.get("account_drawdown_control")
    if not cfg or not cfg.get("enabled"):
        print("策略.json 未启用 account_drawdown_control")
        return 1

    state_path = os.path.join(ROOT, cfg["state_file"])
    daily = load_daily(args.daily_json)
    if os.path.exists(state_path):
        with open(state_path, encoding="utf-8") as f:
            state = json.load(f)
    else:
        state = build_state(cfg, list(daily["accounts"].keys()))

    now = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M")
    rows = evaluate(cfg, state, daily, now)

    if args.apply:
        state["updated_at"] = now
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)

    if args.json:
        print(json.dumps({"as_of": now, "config_version": cfg["version"],
                          "accounts": rows, "applied": args.apply},
                         ensure_ascii=False, indent=1))
    else:
        print(fmt(cfg, rows, now))
    return 0


if __name__ == "__main__":
    sys.exit(main())
