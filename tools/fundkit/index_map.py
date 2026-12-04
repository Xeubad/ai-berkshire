#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
index_map — 基金跟踪指数 → 板块/指数代码 → 权重股/行业分布

用途：持仓联动推算需要知道「这只基金跟踪哪个指数」。
用基金名关键词猜是粗糙做法（名字里只有「半导体设备」的基金，容易误配到
泛半导体板块，实测误差 0.6pp）。本模块用 **fetch_detail 返回的 index_name**
做精确匹配；profile() 再往下钻一层到重仓股与行业分布。

三层数据：
  1. 基金 → 跟踪指数 → 板块 secid（INDEX_TO_SECID / 名称兜底）
  2. 基金 → 最新季报重仓股（fund_source.fetch_fund_holdings，jjcc 口径）
  3. 基金 → 行业配置（fund_source.fetch_industry_alloc，证监会行业口径）

自动取不到时显式降级（`degraded` 留原因），并支持手动补丁
`04-研究参考/指数映射补丁.json`。补丁格式见 load_manual_patch() 文档。

CLI:
    python3 index_map.py --codes 123456,654321        # 查跟踪指数 + 对应板块
    python3 index_map.py --codes 123456 --profile     # 再钻到重仓股/行业分布
    python3 index_map.py --index 中证红利指数           # 反查：指数对应哪些板块代码
    python3 index_map.py --verify                     # 校验映射表与线上板块名是否一致
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from . import fund_source as fs  # noqa: E402
from . import paths  # noqa: E402

MANUAL_PATCH_NAME = "指数映射补丁.json"

# 跟踪指数名 → 板块代码（东财 BK / 交易所 secid）
# 键是「基金详情接口返回的 index_name」，值是可用于取行情的 secid。
# 多个板块对应同一指数时，取最具代表性的那个（能代表该基金实际暴露）。
INDEX_TO_SECID = {
    "中证半导体材料设备主题指数": "90.BK1326",   # 半导体设备（= 半导体材料设备）
    "中证半导体材料设备指数": "90.BK1326",
    "国证机器人产业指数": "90.BK1408",
    "中证机器人指数": "90.BK1408",
    "中证红利低波动指数": "2.930955",          # 红利低波100
    "中证红利指数": "1.000922",
    "中证A500指数": None,                      # A500 无对应东财板块，需人工指定（勿硬套红利）
    "中证800指数": None,
    "上证科创板芯片设计主题指数": "90.BK1331",  # 数字芯片设计
    "上证科创板50成份指数": "1.000688",        # 科创50
    "纳斯达克100指数": None,                   # 美股，走新浪 gb_ndx，不走东财板块
    "标普500指数": None,
    "中证香港银行投资人民币指数": "90.BK0475",
    "中证人工智能主题指数": "90.BK0800",
    "中证计算机主题指数": "90.BK0737",
    "中证通信设备主题指数": "90.BK0448",
    "中证光模块主题指数": "90.BK1134",
    "中证新能源主题指数": "90.BK0733",
    "中证军工指数": "90.BK0490",
    "中证银行指数": "90.BK0475",
    "中证全指证券公司指数": "90.BK0473",
    "中证白酒指数": "90.BK1277",
    "中证全指电力公用事业指数": "90.BK0428",
    "中证全指有色金属指数": "90.BK0478",
    "中证煤炭指数": "90.BK0437",
}

# 无法从 index_name 精确定位时的兜底（按基金名关键词）
# 用于主动基金（无跟踪指数，如 654321 某主动半导体基金）
NAME_FALLBACK = {
    "半导体": "90.BK1036",
    "芯片": "90.BK1036",
    "机器人": "90.BK1408",
    "红利": "1.000922",
    "低波": "2.930955",
    "科创": "1.000688",
    "创业板": "0.399006",
    "人工智能": "90.BK0800",
    "AI": "90.BK0800",
    "通信": "90.BK0448",
    "军工": "90.BK0490",
    "银行": "90.BK0475",
    "电力": "90.BK0428",
    "煤炭": "90.BK0437",
    "有色": "90.BK0478",
    "光伏": "90.BK0733",
}


def map_fund(code):
    """查单只基金的跟踪指数 → 板块 secid。"""
    try:
        d = fs.fetch_detail(code)
    except Exception as e:
        return {"code": code, "error": str(e)[:100]}
    idx = (d.get("index_name") or "").strip()
    secid, source = None, None
    if idx and idx != "--":
        for key, val in INDEX_TO_SECID.items():
            if key in idx or idx in key:
                secid, source = val, "index_name"
                break
    if not secid:
        name = d.get("name") or ""
        for key, val in NAME_FALLBACK.items():
            if key in name:
                secid, source = val, "name_fallback"
                break
    return {
        "code": code, "name": d.get("name"), "ftype": d.get("ftype"),
        "index_name": idx if idx and idx != "--" else None,
        "secid": secid, "match_source": source,
        "note": None if secid else "无跟踪指数且名称无法映射，需人工指定",
    }


def map_codes(codes):
    out = []
    for c in codes:
        out.append(map_fund(c))
        fs.throttle()
    return out


# ------------------------------------------------------------------ 手动补丁
def manual_patch_path():
    return paths.home() / "04-研究参考" / MANUAL_PATCH_NAME


def load_manual_patch(path=None):
    """读手动补丁。文件不存在不算错误，返回 exists=False。

    格式（`04-研究参考/指数映射补丁.json`）：
    {
      "schema_version": 1,
      "_说明": "自动取不到时才会用到；自动值优先，补丁只补缺口",
      "funds": {
        "000001": {
          "index_name": "某指数（可选，补 detail 缺失）",
          "secid": "1.000000（可选，补板块映射缺失）",
          "holdings": [
            {"stock_code": "600000", "stock_name": "示例股份", "weight_pct": 10.0}
          ],
          "industry": [
            {"industry": "示例行业", "weight_pct": 30.0}
          ],
          "note": "来源：某季报/某研报，2026-09-30"
        }
      }
    }
    权重按占基金净值百分比填写，行按需增减，不做总和校验（季报可能不满 100%）。
    """
    p = Path(path).expanduser() if path else manual_patch_path()
    base = {"path": str(p), "exists": p.exists(), "funds": {}}
    if not p.exists():
        return base
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        base["funds"] = data.get("funds") or {}
        base["schema_version"] = data.get("schema_version")
    except Exception as e:
        base["error"] = str(e)[:120]
    return base


def _manual_block(rows, kind):
    total = round(sum(float(r.get("weight_pct") or 0) for r in rows), 2)
    return {"status": "manual", "source": "manual", "quarter": None, "as_of": None,
            "rows": rows, "top_weight_pct": total, "kind": kind}


def _holdings_block(code, top, enabled, patch_fund, degraded):
    manual_rows = patch_fund.get("holdings") or []
    if enabled:
        try:
            h = fs.fetch_fund_holdings(code, top=top)
        except Exception as e:
            h, err = None, str(e)[:90]
        else:
            err = None
        if h:
            total = round(sum(float(r.get("weight_pct") or 0) for r in h["rows"]), 2)
            return {"status": "ok", "source": "jjcc", "quarter": h.get("quarter"),
                    "as_of": h.get("as_of"), "rows": h["rows"], "top_weight_pct": total}
        reason = f"重仓股自动取数失败：{err or '接口无数据'}"
        if manual_rows:
            return _manual_block(manual_rows, "holdings")
        degraded.append(reason)
        return {"status": "degraded", "reason": reason}
    if manual_rows:
        return _manual_block(manual_rows, "holdings")
    return {"status": "skipped", "reason": "未启用重仓股取数"}


def _industry_block(code, enabled, patch_fund, degraded):
    manual_rows = patch_fund.get("industry") or []
    if enabled:
        try:
            h = fs.fetch_industry_alloc(code)
        except Exception as e:
            h, err = None, str(e)[:90]
        else:
            err = None
        if h:
            total = round(sum(float(r.get("weight_pct") or 0) for r in h["rows"]), 2)
            return {"status": "ok", "source": "hytz", "quarter": h.get("quarter"),
                    "as_of": h.get("as_of"), "rows": h["rows"], "top_weight_pct": total}
        reason = f"行业配置自动取数失败：{err or '接口无数据'}"
        if manual_rows:
            return _manual_block(manual_rows, "industry")
        degraded.append(reason)
        return {"status": "degraded", "reason": reason}
    if manual_rows:
        return _manual_block(manual_rows, "industry")
    return {"status": "skipped", "reason": "未启用行业配置取数"}


def profile(codes, top=10, with_holdings=True, with_industry=True, patch_path=None):
    """基金 → 指数 → 权重股 / 行业分布（结构化，供研究流程直接消费）。

    自动路径优先（jjcc / hytz），失败时显式 degraded；两者都缺时读手动补丁。
    返回 schema_version=1 的字典，顶层字段：as_of / funds / manual_patch / notes。
    """
    patch = load_manual_patch(patch_path)
    patch_funds = patch.get("funds") or {}
    funds = []
    for code in codes:
        info = map_fund(code)
        pf = patch_funds.get(code) or {}
        degraded = []
        if not info.get("index_name") and pf.get("index_name"):
            info["index_name"] = pf["index_name"]
            info["match_source"] = "manual"
        if not info.get("secid") and pf.get("secid"):
            info["secid"] = pf["secid"]
            info["match_source"] = "manual"
        fund = dict(info)
        fund["holdings"] = _holdings_block(code, top, with_holdings, pf, degraded)
        fund["industry"] = _industry_block(code, with_industry, pf, degraded)
        fund["degraded"] = degraded
        fund["manual_patch_used"] = bool(pf) and (
            fund["holdings"].get("status") == "manual"
            or fund["industry"].get("status") == "manual"
            or info.get("match_source") == "manual")
        funds.append(fund)
        fs.throttle()
    return {
        "schema_version": 1,
        "as_of": datetime.now().strftime("%Y-%m-%dT%H:%M"),
        "funds": funds,
        "manual_patch": {"path": patch.get("path"), "exists": patch.get("exists"),
                         "error": patch.get("error")},
        "notes": [
            "重仓股为最新季报口径（jjcc），不是实时持仓；行业为证监会行业口径。",
            "自动取不到才用补丁；补丁文件缺失不报错。",
            "权重为占基金净值百分比，季报披露可能不合计 100%。",
        ],
    }


def verify():
    """校验 INDEX_TO_SECID 里的板块代码与线上名称是否对得上。"""
    try:
        from . import market_source as ms
        live = ms.fetch_sector_map()
    except Exception as e:
        return {"error": str(e)[:120]}

    # 反查每个 secid 对应的线上板块名
    rows = []
    for idx_name, secid in sorted(INDEX_TO_SECID.items()):
        if not secid:
            continue
        try:
            st = ms.stage_stats(secid, windows=(1,))
            rows.append({
                "index_name": idx_name, "secid": secid,
                "available": bool(st),
                "today_pct": (st or {}).get("today_pct"),
            })
        except Exception:
            rows.append({"index_name": idx_name, "secid": secid, "available": False})
    return {"index_map": rows, "sector_map_mismatched": live.get("mismatched", [])}


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="index-map 跟踪指数 → 板块代码映射")
    ap.add_argument("--codes", default="", help="基金代码，逗号分隔")
    ap.add_argument("--index", default="", help="按指数名反查板块")
    ap.add_argument("--verify", action="store_true", help="校验映射表")
    ap.add_argument("--profile", action="store_true",
                    help="输出基金→指数→重仓股/行业分布（结构化，研究流程用）")
    ap.add_argument("--top", type=int, default=10, help="重仓股条数（默认 10）")
    ap.add_argument("--no-holdings", action="store_true", help="profile 时跳过重仓股")
    ap.add_argument("--no-industry", action="store_true", help="profile 时跳过行业配置")
    ap.add_argument("--patch", default=None, help="手动补丁 JSON 路径（默认 04-研究参考/指数映射补丁.json）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    # --json 时 stdout 只留纯 JSON（供技能/脚本直接消费），人读视图写到 stderr
    def view(text):
        if not args.json:
            print(text)
        else:
            print(text, file=sys.stderr)

    if args.verify:
        res = verify()
    elif args.index:
        hits = [(k, v) for k, v in INDEX_TO_SECID.items() if args.index in k]
        res = {"index": args.index, "matches": [{"index_name": k, "secid": v} for k, v in hits]}
        view(f"{args.index} → {hits}")
    elif args.profile:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        res = profile(codes, top=args.top, with_holdings=not args.no_holdings,
                      with_industry=not args.no_industry, patch_path=args.patch)
        for f in res["funds"]:
            view(f"\n{f['code']} {(f.get('name') or '')[:24]} → "
                 f"{f.get('index_name') or '未映射'} [{f.get('secid') or '—'}]"
                 f"（{f.get('match_source') or f.get('note') or '—'}）")
            h = f.get("holdings") or {}
            if h.get("status") == "ok":
                view(f"  重仓股 {h.get('quarter') or '—'}（截至 {h.get('as_of') or '—'}，"
                     f"合计 {h.get('top_weight_pct')}%）")
                for r in h["rows"][:args.top]:
                    view(f"    {r['stock_code']} {r['stock_name'][:12]:<12} {r['weight_pct']:.2f}%")
            else:
                view(f"  重仓股 {h.get('status')}：{h.get('reason') or '手动补丁'}")
            ind = f.get("industry") or {}
            if ind.get("status") == "ok":
                top_ind = "｜".join(f"{r['industry'][:10]} {r['weight_pct']:.1f}%"
                                    for r in ind["rows"][:5])
                view(f"  行业 {ind.get('quarter') or '—'}：{top_ind}")
            else:
                view(f"  行业 {ind.get('status')}：{ind.get('reason') or '手动补丁'}")
            for d in f.get("degraded") or []:
                view(f"  ⚠ {d}")
    else:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        res = map_codes(codes)
        view(f"{'代码':<8}{'名称':<30}{'跟踪指数':<28}{'板块secid':<14}来源")
        for r in res:
            view(f"{r['code']:<8}{(r.get('name') or '')[:28]:<30}"
                 f"{(r.get('index_name') or '—')[:26]:<28}"
                 f"{str(r.get('secid') or '—'):<14}{r.get('match_source') or r.get('note','')}")
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
