#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fund_screen — 基金量化筛选（新建仓选品专用）

用途：当需要买一只「手上没有的」基金时，用它从全市场客观筛，而不是凭感觉或
      复用已有品种。

方法（全部自算，不采信平台现成字段）：
  1. 拉全市场候选池（多排序取并集）
  2. 按基金类型硬排除（混合二级/一级/信用债/可转债）
  3. 基于**累计净值复权序列**逐日计算：年化收益 / 最大回撤 / 年化波动 / 夏普 / Calmar
  4. 过门槛：满 N 年、年化 ≥ x%、回撤 ≤ y%、波动 ≤ z%
  5. 定性尽调：规模（及变动趋势）、费率、赎回费档位、申购状态、跟踪指数、经理
  6. 输出 ≥3 只候选对比表 + 在持同类基同口径对比，再给单一结论

CLI:
    python fund_screen.py --type 债券 --top 15
    python fund_screen.py --type 红利低波 --top 15
    python fund_screen.py --theme 机器人 --top 10       # 主题基金筛选（权益口径）
    python fund_screen.py --compare 123401,123402
"""

import json
import os
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from . import fund_source as fs  # noqa: E402

EXCLUDE_TYPES = ("债券型-混合二级", "债券型-混合一级", "债券型-信用债")
KEEP_TYPES = ("债券型-中短债", "债券型-利率债", "债券型-长债")

DEFAULT_GATES = {
    "min_years": 2.8,
    "min_annual_return_3y": 2.0,
    "max_drawdown_3y": 1.5,
    "max_vol_3y": 1.0,
    "min_scale_yi": 10.0,
}

# 权益主题口径 —— 与债券门槛完全不同，不能套用。
# 教训（2026-10-28）：机器人主题基金近 1 年年化 -14%~-18%、1 年回撤 -33%~-35%，
# 用债券门槛（年化≥2%、回撤≤1.5%）去筛会把全部主题基金筛掉，得出"没有候选"的错误结论。
# 权益主题的正确问题是「风险调整后收益是否值得承担」，所以门槛围绕
# 夏普/Calmar 与「1 年不能为负得太离谱」来定。
THEME_GATES = {
    "min_years": 2.0,
    "min_annual_return_3y": 0.0,      # 3 年年化不能为负
    "max_drawdown_3y": 60.0,          # 3 年最大回撤不超过 -60%（主题基金天然高波动）
    "max_vol_3y": 55.0,               # 3 年年化波动不超过 55%
    "min_scale_yi": 2.0,              # 主题基金规模门槛可以低些，但也不能是迷你基金
    "min_sharpe_3y": 0.0,             # 夏普必须为正
    "max_ann1y_worst": -30.0,         # 近 1 年年化不能差于 -30%
}

# 主题 → 名称关键词（用于从全市场搜索接口找同主题基金）
# 注意：搜索接口对关键词敏感 —— 搜「机器人」只返回 ETF 本身，
# 场外联接基金（名字是「XX机器人ETF联接A」）需要额外搜「联接」变体才能召回。
THEME_KEYWORDS = {
    "机器人": ["机器人", "机器人ETF联接", "中证机器人", "国证机器人", "具身", "人形"],
    "半导体": ["半导体", "半导体ETF联接", "芯片", "科创芯片"],
    "人工智能": ["人工智能", "人工智能ETF联接", "AI"],
    "算力": ["算力", "云计算"],
    "存储芯片": ["存储"],
    "红利": ["红利", "低波"],
    "军工": ["军工", "国防"],
    "光伏": ["光伏"],
    "创新药": ["创新药", "生物医药"],
    "港股科技": ["港股通科技", "恒生科技"],
}


def _looks_like_fund_code(code):
    """过滤掉搜索接口混入的股票/港股/其它。

    基金代码是 6 位数字；股票也是 6 位数字 —— 靠类型字段再过滤一层。
    非 6 位数字的（港股 5 位、字母代码）直接排除。
    """
    return bool(code) and len(code) == 6 and code.isdigit()


def type_ok(ftype, mode="债券"):
    if not ftype:
        return False
    if mode == "债券":
        if ftype in EXCLUDE_TYPES:
            return False
        if ftype in KEEP_TYPES:
            return True
        return ("债" in ftype or "固收" in ftype) and "可转" not in ftype and "转债" not in ftype
    if mode == "红利低波":
        return ("红利" in ftype) or ("低波" in ftype)
    if mode == "主题":
        # 主题基金：排除债券与货币，另排除 QDII（跨境额度限制）
        if "债" in ftype or "货币" in ftype or "QDII" in ftype:
            return False
        return True
    return True


def screen(mode="债券", top=15, gates=None, universe_pages=1, workers=5):
    g = dict(DEFAULT_GATES)
    g.update(gates or {})
    print(f"==> 筛选模式 {mode} | 门槛 年化≥{g['min_annual_return_3y']}% "
          f"回撤≤{g['max_drawdown_3y']}% 波动≤{g['max_vol_3y']}% 规模≥{g['min_scale_yi']}亿",
          file=sys.stderr)

    pool = fs.fetch_universe(ftypes=("zq", "zs"), pages=universe_pages)
    print(f"    候选池 {len(pool)} 只", file=sys.stderr)

    basics = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        def one(c):
            try:
                return c, fs.fetch_basic(c)
            except Exception:
                return c, None
        for c, v in ex.map(one, list(pool)):
            if v:
                basics[c] = v
    keep = [c for c, v in basics.items() if type_ok(v.get("ftype"), mode)]
    print(f"    类型过滤后 {len(keep)} 只", file=sys.stderr)

    metrics = {}
    for i in range(0, len(keep), 40):
        chunk = keep[i:i + 40]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            def one(c):
                try:
                    return c, fs.risk_metrics(c)
                except Exception:
                    return c, None
            for c, v in ex.map(one, chunk):
                if v:
                    metrics[c] = v
        time.sleep(0.6)
    print(f"    完成指标计算 {len(metrics)} 只", file=sys.stderr)

    rows = []
    for c, v in metrics.items():
        b = basics.get(c) or {}
        y3 = v.get("3y") or {}
        if not y3 or v.get("years", 0) < g["min_years"]:
            continue
        if y3["ann"] < g["min_annual_return_3y"]:
            continue
        if y3["mdd"] < -g["max_drawdown_3y"]:
            continue
        if y3["vol"] > g["max_vol_3y"]:
            continue
        rows.append({
            "code": c, "name": b.get("name"), "ftype": b.get("ftype"),
            "ann3": y3["ann"], "mdd3": y3["mdd"], "vol3": y3["vol"],
            "sharpe": y3["sharpe"], "calmar": y3["calmar"],
            "ann1": (v.get("1y") or {}).get("ann"), "years": v.get("years"),
            "sg": b.get("sg"), "jjgs": b.get("jjgs"),
        })
    rows.sort(key=lambda r: -r["calmar"])
    print(f"    通过初筛 {len(rows)} 只\n", file=sys.stderr)

    print(f"{'代码':<8}{'名称':<30}{'3年年化':>8}{'3年回撤':>9}{'波动':>7}{'夏普':>6}"
          f"{'Calmar':>8}{'1年':>7}  申购")
    for r in rows[:20]:
        print(f"{r['code']:<8}{(r['name'] or '')[:28]:<30}{r['ann3']:>7.2f}%{r['mdd3']:>8.2f}%"
              f"{r['vol3']:>6.2f}%{r['sharpe']:>6.2f}{r['calmar']:>8.2f}"
              f"{(r['ann1'] or 0):>6.2f}%  {r['sg'] or ''}")

    # 定性尽调
    finals = [r["code"] for r in rows[:top]]
    print(f"\n==> 终选 {len(finals)} 只定性尽调\n", file=sys.stderr)
    print(f"{'代码':<8}{'规模(亿)':>10}{'变动':>10}{'费率 管/托/销':<20}{'赎回费':<26}{'跟踪指数'}")
    detail_rows = []
    for c in finals:
        try:
            d = fs.fetch_detail(c)
        except Exception:
            d = {}
        try:
            sc = fs.fetch_scale(c)
        except Exception:
            sc = None
        try:
            rf = fs.fetch_redemption_fee(c)
        except Exception:
            rf = ""
        fee = f"{d.get('mg_fee')}/{d.get('trust_fee')}/{d.get('sale_fee')}"
        detail_rows.append({"code": c, "name": d.get("name"), "scale": sc, "fee": fee,
                            "redemption_fee": rf, "index": d.get("index_name"),
                            "mgr": d.get("mgr"), "jjgs": d.get("jjgs")})
        print(f"{c:<8}{str((sc or {}).get('scale_yi','?')):>10}{str((sc or {}).get('chg','?')):>10}"
              f"{fee:<20}{rf[:24]:<26}{(d.get('index_name') or '')[:24]}")
        fs.throttle()

    return {"gates": g, "rows": rows, "detail": detail_rows}


def search_theme_funds(theme):
    """按主题关键词从天天基金搜索接口找全市场同主题基金。

    为什么需要独立路径：主题基金通常规模不大、名字特征明显（"机器人ETF联接"），
    不会出现在债券/宽基的排行前列，用排行池会漏掉。
    """
    kws = THEME_KEYWORDS.get(theme, [theme])
    found = {}
    for kw in kws:
        q = urllib.parse.quote(kw)
        url = ("https://fundsuggest.eastmoney.com/FundSearch/api/"
               f"FundSearchAPI.ashx?m=1&key={q}")
        try:
            raw = fs.http_get(url, referer="https://fund.eastmoney.com/", timeout=20)
            items = (json.loads(raw).get("Datas") or [])
        except Exception:
            continue
        for it in items:
            code = it.get("CODE")
            if not _looks_like_fund_code(code):
                continue
            fb = it.get("FundBaseInfo") or {}
            found[code] = {
                "code": code, "name": it.get("NAME"), "ftype": fb.get("FTYPE"),
                "kw": kw,
            }
        time.sleep(0.4)
    return list(found.values())


def screen_theme(theme, top=10, workers=5):
    """主题基金筛选（权益口径）。

    流程：搜索接口找候选 → 类型过滤 → 自算风险指标 → 权益门槛 → 定性尽调。
    """
    g = dict(THEME_GATES)
    pool = search_theme_funds(theme)
    print(f"==> 主题 '{theme}' 搜索到 {len(pool)} 只候选", file=sys.stderr)
    if not pool:
        return {"theme": theme, "gates": g, "rows": [], "detail": []}

    basics = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        def one(item):
            try:
                return item["code"], fs.fetch_basic(item["code"])
            except Exception:
                return item["code"], None
        for c, v in ex.map(one, pool):
            if v:
                basics[c] = v
    keep = [c for c in basics if type_ok(basics[c].get("ftype"), "主题")]
    print(f"    类型过滤后 {len(keep)} 只", file=sys.stderr)

    metrics = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        def one(c):
            try:
                return c, fs.risk_metrics(c)
            except Exception:
                return c, None
        for c, v in ex.map(one, keep):
            if v:
                metrics[c] = v
    print(f"    完成指标计算 {len(metrics)} 只", file=sys.stderr)

    rows = []
    for c, v in metrics.items():
        b = basics.get(c) or {}
        y3 = v.get("3y") or {}
        y1 = v.get("1y") or {}
        if not y3 or v.get("years", 0) < g["min_years"]:
            continue
        if y3["ann"] < g["min_annual_return_3y"]:
            continue
        if y3["mdd"] < -g["max_drawdown_3y"]:
            continue
        if y3["vol"] > g["max_vol_3y"]:
            continue
        if y3["sharpe"] < g["min_sharpe_3y"]:
            continue
        if y1.get("ann") is not None and y1["ann"] < g["max_ann1y_worst"]:
            continue
        rows.append({
            "code": c, "name": b.get("name"), "ftype": b.get("ftype"),
            "ann3": y3["ann"], "mdd3": y3["mdd"], "vol3": y3["vol"],
            "sharpe": y3["sharpe"], "calmar": y3["calmar"],
            "ann1": y1.get("ann"), "mdd1": y1.get("mdd"), "vol1": y1.get("vol"),
            "years": v.get("years"), "sg": b.get("sg"), "jjgs": b.get("jjgs"),
        })
    rows.sort(key=lambda r: -r["sharpe"])
    print(f"    通过权益门槛 {len(rows)} 只", file=sys.stderr)

    # 场内/场外标记：ETF（15/51/56/58 开头）为场内，支付宝买不到；
    # 场外才是可买标的。A/C 类同指数时优先 A 类（无销服费）。
    def _venue(code, name):
        n = name or ""
        if "ETF" in n and "联接" not in n:
            return "场内"
        if "联接" in n or "发起" in n or "指数" in n or "ETF发起" in n:
            return "场外"
        if code.startswith(("15", "51", "56", "58")):
            return "场内"
        return "场外"

    def _share_class(name):
        n = name or ""
        if n.endswith("A") or "A类" in n:
            return "A"
        if n.endswith("C") or "C类" in n:
            return "C"
        return "E" if n.endswith("E") else "-"

    for r in rows:
        r["venue"] = _venue(r["code"], r["name"])
        r["share_class"] = _share_class(r["name"])

    off_exchange = [r for r in rows if r["venue"] == "场外"]
    print(f"    其中场外可买 {len(off_exchange)} 只 / 场内 {len(rows) - len(off_exchange)} 只", file=sys.stderr)

    print(f"\n{'代码':<8}{'名称':<28}{'场所':<5}{'类':<4}{'3年年化':>9}{'3年回撤':>9}"
          f"{'波动':>7}{'夏普':>7}{'Calmar':>8}{'1年年化':>9}{'1年回撤':>9}  申购")
    for r in rows[:20]:
        print(f"{r['code']:<8}{(r['name'] or '')[:26]:<28}{r['venue']:<5}{r['share_class']:<4}"
              f"{r['ann3']:>8.2f}%{r['mdd3']:>8.2f}%{r['vol3']:>6.2f}%{r['sharpe']:>7.2f}"
              f"{r['calmar']:>8.2f}{(r['ann1'] if r['ann1'] is not None else 0):>8.2f}%"
              f"{(r['mdd1'] if r['mdd1'] is not None else 0):>8.2f}%  {r['sg'] or ''}")

    if not rows:
        print("\n  ⚠ 无基金通过权益门槛 —— 这本身就是结论："
              "该主题当前风险收益比不达标，不应新建仓", file=sys.stderr)
    elif not off_exchange:
        print("\n  ⚠ 通过门槛的全是场内 ETF —— 支付宝买不到，"
              "该主题在场外无可执行标的", file=sys.stderr)

    finals = [r["code"] for r in rows[:top]]
    detail_rows = []
    if finals:
        print(f"\n==> 终选 {len(finals)} 只定性尽调\n", file=sys.stderr)
        print(f"{'代码':<8}{'规模(亿)':>10}{'变动':>10}{'费率 管/托/销':<20}{'赎回费':<26}{'跟踪指数'}")
        for c in finals:
            try:
                d = fs.fetch_detail(c)
            except Exception:
                d = {}
            try:
                sc = fs.fetch_scale(c)
            except Exception:
                sc = None
            try:
                rf = fs.fetch_redemption_fee(c)
            except Exception:
                rf = ""
            fee = f"{d.get('mg_fee')}/{d.get('trust_fee')}/{d.get('sale_fee')}"
            detail_rows.append({"code": c, "name": d.get("name"), "scale": sc, "fee": fee,
                                "redemption_fee": rf, "index": d.get("index_name"),
                                "mgr": d.get("mgr"), "jjgs": d.get("jjgs")})
            print(f"{c:<8}{str((sc or {}).get('scale_yi','?')):>10}{str((sc or {}).get('chg','?')):>10}"
                  f"{fee:<20}{rf[:24]:<26}{(d.get('index_name') or '')[:24]}")
            fs.throttle()

    return {"theme": theme, "gates": g, "candidates": pool,
            "rows": rows, "detail": detail_rows}


def compare(codes):
    """指定基金同口径对比（含在持基，便于判断换仓是否更优）"""
    out = {}
    print(f"{'代码':<8}{'名称':<26}{'3年年化':>8}{'3年回撤':>9}{'波动':>7}{'夏普':>6}"
          f"{'Calmar':>8}{'规模(亿)':>10}{'变动':>10}{'销售服务费'}")
    for c in codes:
        try:
            m = fs.risk_metrics(c)
        except Exception as e:
            m = None
        try:
            d = fs.fetch_detail(c)
        except Exception:
            d = {}
        try:
            sc = fs.fetch_scale(c)
        except Exception:
            sc = None
        y3 = (m or {}).get("3y") or {}
        out[c] = {"metrics": m, "detail": d, "scale": sc}
        print(f"{c:<8}{(d.get('name') or '')[:24]:<26}{y3.get('ann',0):>7.2f}%"
              f"{y3.get('mdd',0):>8.2f}%{y3.get('vol',0):>6.2f}%{y3.get('sharpe',0):>6.2f}"
              f"{y3.get('calmar',0):>8.2f}{str((sc or {}).get('scale_yi','?')):>10}"
              f"{str((sc or {}).get('chg','?')):>10}{(d.get('sale_fee') or '-'):>10}")
        fs.throttle()
    return out


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="fund-screen 基金量化筛选")
    ap.add_argument("--type", default="债券", choices=["债券", "红利低波"])
    ap.add_argument("--theme", default="", help="主题筛选（权益口径），如 机器人 / 半导体")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--pages", type=int, default=1, help="排行抓取页数，每页 200")
    ap.add_argument("--compare", default="", help="对比指定代码，逗号分隔")
    ap.add_argument("--json", action="store_true", help="额外输出 JSON")
    args = ap.parse_args()
    if args.compare:
        res = compare([c.strip() for c in args.compare.split(",") if c.strip()])
    elif args.theme:
        res = screen_theme(args.theme, top=args.top)
    else:
        res = screen(mode=args.type, top=args.top, universe_pages=args.pages)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
