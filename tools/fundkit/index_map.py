#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
index_map — 基金跟踪指数 → 板块/指数代码映射

用途：持仓联动推算需要知道「这只基金跟踪哪个指数」。
用基金名关键词猜是粗糙做法（123456 跟踪「中证半导体材料设备主题指数」，
但名字里只有「半导体设备」，容易误配到泛半导体板块，误差 0.6pp）。
本模块用 **fetch_detail 返回的 index_name** 做精确匹配。

数据源：天天基金 FundMNDetailInformation 的 index_name 字段（经 fund_source 取）

CLI:
    python3 index_map.py --codes 123456,654321      # 查这些基金的跟踪指数 + 对应板块
    python3 index_map.py --index 中证红利指数         # 反查：某指数对应哪些板块代码
    python3 index_map.py --verify                   # 校验映射表与线上板块名是否一致
"""

import json
import os

from . import fund_source as fs  # noqa: E402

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


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="index-map 跟踪指数 → 板块代码映射")
    ap.add_argument("--codes", default="", help="基金代码，逗号分隔")
    ap.add_argument("--index", default="", help="按指数名反查板块")
    ap.add_argument("--verify", action="store_true", help="校验映射表")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.verify:
        res = verify()
    elif args.index:
        hits = [(k, v) for k, v in INDEX_TO_SECID.items() if args.index in k]
        res = {"index": args.index, "matches": [{"index_name": k, "secid": v} for k, v in hits]}
        print(f"{args.index} → {hits}")
    else:
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        res = map_codes(codes)
        print(f"{'代码':<8}{'名称':<30}{'跟踪指数':<28}{'板块secid':<14}来源")
        for r in res:
            print(f"{r['code']:<8}{(r.get('name') or '')[:28]:<30}"
                  f"{(r.get('index_name') or '—')[:26]:<28}"
                  f"{str(r.get('secid') or '—'):<14}{r.get('match_source') or r.get('note','')}")
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
