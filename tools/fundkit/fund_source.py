#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fund_source — 基金数据源统一层（天天基金 / 东方财富）

这是 fund-space 唯一的行情与基金基本面取数入口。所有取数都从这里走，
禁止在别处手写 URL —— 原因见 references/api-reference.md 的「三个坑」。

提供能力：
  1. 批量最新净值      FundMNFInfo      （一次请求拿全部基金）
  2. 历史净值序列      pingzhongdata    （累计净值口径，带本地缓存）
  3. 基金基础信息      FundMNBasicInformation（类型/区间涨幅/申购状态）
  4. 基金详情          FundMNDetailInformation（费率/经理/跟踪指数/公司）
  5. 规模变动          F10 gmbd         （亿元，用于清盘风险判定）
  6. 持有人结构        F10 cyrq         （机构占比）
  7. 赎回费率          F10 jjfl         （持有期档位）
  8. 重仓股            F10 jjcc         （基金 → 权重股，季报口径）
  9. 行业配置          F10 HYPZ         （证监会行业口径的行业分布）

CLI：
    python fund_source.py nav      --codes 123401,123402
    python fund_source.py profile  --codes 123401,123402
    python fund_source.py scale    --codes 123401,123402
    python fund_source.py history  --code 123401
    python fund_source.py compare  --codes 123401,123402
"""

import json
import math
import os
import re
import ssl
import statistics
import sys
import time
import urllib.request
from datetime import datetime, timedelta

from . import paths

# ------------------------------------------------------------------ 常量
API = {
    "nav_batch": "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNFInfo",
    "nav_history": "https://fund.eastmoney.com/pingzhongdata/{code}.js",
    "basic": "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNBasicInformation",
    "detail": "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNDetailInformation",
    "scale": "https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=gmbd&code={code}",
    "holders": "https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=cyrq&code={code}",
    "fee_page": "https://fundf10.eastmoney.com/jjfl_{code}.html",
    "holdings": "https://fundf10.eastmoney.com/FundArchivesDatas.aspx"
                "?type=jjcc&code={code}&topline={top}&year=&month=",
    "industry": "https://api.fund.eastmoney.com/f10/HYPZ/?fundCode={code}&year=",
    "rank": "https://fund.eastmoney.com/data/rankhandler.aspx?op=ph&dt=kf&ft={ft}"
            "&sc={sc}&st=desc&pi={pi}&pn={pn}&dx=1&fl=0&pr=&tp=0&sh=&fff=1&fsdm=0",
}
UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 15_0 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile")
UA_DESKTOP = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120 Safari/537.36")
REFERER = "https://fund.eastmoney.com/"

RATE_LIMIT = {"max_concurrency": 5, "min_interval_ms": 200, "retry": 3}
CACHE_DIR = str(paths.cache_dir())

_ctx = ssl.create_default_context()


# ------------------------------------------------------------------ 底层
def http_get(url, referer=REFERER, timeout=25, retry=None):
    retry = retry or RATE_LIMIT["retry"]
    headers = {"User-Agent": UA_MOBILE if "fundmobapi" in url else UA_DESKTOP,
               "Referer": referer}
    last = None
    for i in range(retry):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, context=_ctx, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            last = e
            if i < retry - 1:
                time.sleep(1.2 * (i + 1))
    raise last


def _ensure_cache_dir():
    os.makedirs(CACHE_DIR, exist_ok=True)


def cache_load(code):
    p = os.path.join(CACHE_DIR, f"{code}.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def cache_save(code, payload):
    _ensure_cache_dir()
    p = os.path.join(CACHE_DIR, f"{code}.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, p)


def throttle():
    time.sleep(RATE_LIMIT["min_interval_ms"] / 1000)


# ------------------------------------------------------------------ 1. 批量净值
def fetch_batch_nav(codes):
    """一次请求拿全部基金的最新净值。

    返回 {code: {nav_acc, nav_unit, date, chg}}

    ⚠️ 口径铁律：**nav_acc（累计净值 ACCNAV）才是与历史锚点同尺度的值**。
    nav_unit（单位净值 NAV）与累计净值混用会产生系统性偏差
    （实测会出现数个百分点、个别品种十几个百分点的偏差）。
    任何收益率滚动计算必须用 nav_acc。
    """
    if not codes:
        return {}
    url = (f"{API['nav_batch']}?pageIndex=1&pageSize={len(codes)}&plat=Android"
           f"&appType=ttjj&product=EFund&Version=1&deviceid=1&Fcodes={','.join(codes)}")
    data = json.loads(http_get(url))
    out = {}
    for d in data.get("Datas", []) or []:
        def _f(v):
            try:
                return float(v) if v not in (None, "", "--") else None
            except (TypeError, ValueError):
                return None
        out[d["FCODE"]] = {
            "nav_acc": _f(d.get("ACCNAV")),
            "nav_unit": _f(d.get("NAV")),
            "date": d.get("PDATE"),
            "chg": _f(d.get("NAVCHGRT")) or 0.0,
        }
    return out


# ------------------------------------------------------------------ 2. 历史净值
def fetch_history(code, use_cache=True, refresh=False):
    """累计净值序列 → {'series': [[date, nav], ...], 'chg': {date: pct}}，按净值日期缓存

    'chg' 是同日单日涨跌幅（单位净值口径的 equityReturn），用于数据质量模块
    做「两路日涨跌互验」。老缓存没有这个键时按缺失处理，不强制刷新。
    """
    if use_cache and not refresh:
        c = cache_load(code)
        if c and c.get("series"):
            return c
    raw = http_get(API["nav_history"].format(code=code))
    m = re.search(r"Data_ACWorthTrend = (\[.*?\]);", raw)
    if not m:
        return None
    pts = json.loads(m.group(1))
    ser = sorted((p[0], p[1]) for p in pts if p[1] is not None and p[1] > 0)
    payload = {"series": [[datetime.fromtimestamp(x / 1000).strftime("%Y-%m-%d"), y]
                          for x, y in ser]}
    # 单日涨跌（可选字段；解析失败不影响净值序列本身）
    chg = {}
    m2 = re.search(r"Data_netWorthTrend = (\[.*?\]);", raw)
    if m2:
        try:
            for p in json.loads(m2.group(1)):
                if p.get("equityReturn") is not None:
                    d = datetime.fromtimestamp(p["x"] / 1000).strftime("%Y-%m-%d")
                    chg[d] = round(float(p["equityReturn"]), 2)
        except (ValueError, KeyError, TypeError):
            chg = {}
    if chg:
        payload["chg"] = chg
    if payload["series"]:
        cache_save(code, payload)
    return payload


def nav_on_or_before(series, target_date):
    """取 <= target_date 的最后一个 (date, nav)"""
    best = None
    for d, v in series:
        if d <= target_date:
            best = (d, v)
        else:
            break
    return best


def nav_before(series, target_date):
    """取 < target_date 的最后一个 (date, nav) —— 快照锚点专用。

    为什么需要它：用户在交易时段/收盘后到傍晚之间录快照时，当日净值尚未发布
    （A 股约 20:00-22:00 才出），快照里记录的市值其实对应「严格早于快照日」的
    最后一个净值日。

    锚点若错用当日净值，ratio 恒等于 1，滚动计算静默失效，止损判定会一直读快照
    里的陈旧收益率。已用两个独立快照窗口实测验证（份额无变动）：
      严格早于快照日：锚点漂移 <0.1%；
      含当日净值：漂移可达 5%+，会直接改写止损结论。
    """
    best = None
    for d, v in series:
        if d < target_date:
            best = (d, v)
        else:
            break
    return best


# ------------------------------------------------------------------ 3. 基础信息
def fetch_basic(code):
    d = json.loads(http_get(f"{API['basic']}?FCODE={code}&deviceid=1&plat=Iphone"
                            f"&product=EFund&version=6.2.8"))
    x = d.get("Datas") or {}
    return {
        "code": code, "name": x.get("SHORTNAME"), "ftype": x.get("FTYPE"),
        "estab": x.get("ESTABDATE"), "jjgs": x.get("JJGS"),
        "r1w": x.get("SYL_Z"), "r1m": x.get("SYL_Y"), "r3m": x.get("SYL_3Y"),
        "r6m": x.get("SYL_6Y"), "r1y": x.get("SYL_1N"), "r2y": x.get("SYL_2N"),
        "r3y": x.get("SYL_3N"), "since": x.get("SYL_LN"),
        "sg": x.get("SGZT"), "buy_open": x.get("SGZT") == "开放申购",
    }


# ------------------------------------------------------------------ 4. 详情（费率/经理/指数）
def fetch_detail(code):
    d = json.loads(http_get(f"{API['detail']}?FCODE={code}&deviceid=1&plat=Iphone"
                            f"&product=EFund&version=6.2.8"))
    x = d.get("Datas") or {}
    return {
        "code": code, "name": x.get("SHORTNAME"), "fullname": x.get("FULLNAME"),
        "ftype": x.get("FTYPE"), "jjgs": x.get("JJGS"), "mgr": x.get("JJJL"),
        "mg_fee": x.get("MGREXP"), "trust_fee": x.get("TRUSTEXP"),
        "sale_fee": x.get("SALESEXP"), "index_name": x.get("INDEXNAME"),
        "bench": x.get("BENCH"), "risk_level": x.get("RISKLEVEL"),
        "estab": x.get("ESTABDATE"),
    }


# ------------------------------------------------------------------ 5. 规模（清盘风险）
def fetch_scale(code):
    """→ {'date': '2026-06-30', 'scale_yi': 42.74}"""
    raw = http_get(API["scale"].format(code=code), referer="https://fundf10.eastmoney.com/")
    m = re.search(r'content:"(.*?)"\s*[,}]', raw, re.S)
    if not m:
        return None
    for r in re.findall(r"<tr>(.*?)</tr>", m.group(1), re.S):
        tds = [re.sub(r"<[^>]+>", "", x).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
        if len(tds) >= 6 and re.match(r"^\d{4}-\d{2}-\d{2}$", tds[0]):
            try:
                return {"date": tds[0], "scale_yi": float(tds[4]),
                        "share_yi": float(tds[3]) if tds[3] else None,
                        "chg": tds[5]}
            except ValueError:
                return None
    return None


# ------------------------------------------------------------------ 6. 持有人结构
def fetch_holders(code):
    """→ {'date':..., 'inst':..., 'person':..., 'total':...}"""
    raw = http_get(API["holders"].format(code=code), referer="https://fundf10.eastmoney.com/")
    m = re.search(r'content:"(.*?)"\s*[,}]', raw, re.S)
    if not m:
        return None
    for r in re.findall(r"<tr>(.*?)</tr>", m.group(1), re.S):
        tds = [re.sub(r"<[^>]+>", "", x).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)]
        if len(tds) >= 4 and re.match(r"^\d{4}-\d{2}-\d{2}$", tds[0]):
            return {"date": tds[0], "inst": tds[1], "person": tds[2], "total": tds[3]}
    return None


# ------------------------------------------------------------------ 7. 赎回费率
def fetch_redemption_fee(code):
    raw = http_get(API["fee_page"].format(code=code), referer="https://fundf10.eastmoney.com/")
    m = re.search(r"赎回费率</th>(.*?)</table>", raw, re.S)
    if not m:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1))).strip()[:140]


# ------------------------------------------------------------------ 8. 重仓股 / 行业配置
def _strip_tags(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _num_text(s):
    try:
        return float(str(s).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def fetch_fund_holdings(code, top=10):
    """基金重仓股（季报口径）→ {'quarter','as_of','rows':[{stock_code,stock_name,weight_pct,mv_wan}]}

    只取最新一期（接口返回的第一个季度表）。取不到返回 None，由上层显式降级。
    """
    raw = http_get(API["holdings"].format(code=code, top=top),
                   referer=f"https://fundf10.eastmoney.com/ccmx_{code}.html")
    m = re.search(r'content:"(.*?)"\s*[,}]', raw, re.S)
    if not m:
        return None
    content = m.group(1)

    h = re.search(r"(\d{4})年(\d)季度股票投资明细", content)
    quarter = f"{h.group(1)}-{h.group(2)}" if h else None
    a = re.search(r"截止至：[^<]*<font[^>]*>(\d{4}-\d{2}-\d{2})</font>", content)
    as_of = a.group(1) if a else None

    # 列序以表头为准（不同基金/季度列数不完全一致）
    head = re.search(r"<thead>(.*?)</thead>", content, re.S)
    headers = [_strip_tags(x) for x in re.findall(r"<th[^>]*>(.*?)</th>", head.group(1), re.S)] \
        if head else []

    def col(*names, default=None):
        for i, title in enumerate(headers):
            for n in names:
                if n in title.replace(" ", ""):
                    return i
        return default

    i_code = col("股票代码", default=1)
    i_name = col("股票名称", default=2)
    i_w = col("占净值比例", default=6)
    i_mv = col("持仓市值", default=8)

    body_m = re.search(r"<tbody>(.*?)</tbody>", content, re.S)
    body = body_m.group(1) if body_m else content
    rows = []
    for tr in re.findall(r"<tr>(.*?)</tr>", body, re.S):
        tds = [_strip_tags(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(tds) <= max(i_code, i_name, i_w):
            continue
        mc = re.search(r"\d{6}", tds[i_code])
        w = _num_text(tds[i_w])
        if not tds[i_name] or w is None:
            continue
        rows.append({
            "stock_code": mc.group(0) if mc else tds[i_code],
            "stock_name": tds[i_name],
            "weight_pct": w,
            "mv_wan": _num_text(tds[i_mv]) if len(tds) > i_mv else None,
        })
    if not rows:
        return None
    return {"quarter": quarter, "as_of": as_of, "rows": rows}


def fetch_industry_alloc(code):
    """基金行业配置（证监会行业口径）→ {'quarter','as_of','rows':[{industry,weight_pct,mv_wan}]}

    数据来自天天基金 F10 HYPZ 接口；季报口径，非实时行业暴露。
    """
    raw = http_get(API["industry"].format(code=code),
                   referer=f"https://fundf10.eastmoney.com/hytz_{code}.html")
    data = json.loads(raw)
    quarters = ((data.get("Data") or {}).get("QuarterInfos") or [])
    if not quarters:
        return None
    q0 = quarters[0]
    rows = []
    for x in q0.get("HYPZInfo") or []:
        w = _num_text(x.get("ZJZBL"))
        if not x.get("HYMC") or w is None:
            continue
        rows.append({"industry": x.get("HYMC"), "weight_pct": w,
                     "mv_wan": _num_text(x.get("SZDesc"))})
    if not rows:
        return None
    rows.sort(key=lambda r: r["weight_pct"], reverse=True)
    return {"quarter": q0.get("Quarter"), "as_of": q0.get("JZRQ"), "rows": rows}


# ------------------------------------------------------------------ 9. 风险指标
def risk_metrics(code, years=(1, 3)):
    """基于累计净值自算：年化收益 / 最大回撤 / 年化波动 / 夏普 / Calmar"""
    hist = fetch_history(code)
    if not hist:
        return None
    ser = hist["series"]
    if len(ser) < 300:
        return None
    out = {}
    last_date, last_nav = ser[-1]
    for yrs in years:
        cut = (datetime.strptime(last_date, "%Y-%m-%d") - timedelta(days=365 * yrs)).strftime("%Y-%m-%d")
        sub = [(d, v) for d, v in ser if d >= cut]
        if len(sub) < 200:
            continue
        vals = [v for _, v in sub]
        days = (datetime.strptime(sub[-1][0], "%Y-%m-%d")
                - datetime.strptime(sub[0][0], "%Y-%m-%d")).days or 1
        ann = (vals[-1] / vals[0]) ** (365 / days) - 1
        rets = [vals[i] / vals[i - 1] - 1 for i in range(1, len(vals))]
        vol = statistics.pstdev(rets) * math.sqrt(250)
        peak, mdd = vals[0], 0.0
        for v in vals:
            peak = max(peak, v)
            mdd = min(mdd, v / peak - 1)
        out[f"{yrs}y"] = {
            "ann": round(ann * 100, 2), "vol": round(vol * 100, 2),
            "mdd": round(mdd * 100, 2),
            "sharpe": round((ann - 0.015) / vol, 2) if vol > 0 else 0,
            "calmar": round(ann / abs(mdd), 2) if mdd < 0 else 99.0,
        }
    out["years"] = round((datetime.strptime(last_date, "%Y-%m-%d")
                          - datetime.strptime(ser[0][0], "%Y-%m-%d")).days / 365, 2)
    out["nav_date"] = last_date
    out["nav"] = last_nav
    return out


# ------------------------------------------------------------------ 10. 排行池
def fetch_universe(ftypes=("zq", "zs"), sorts=("1nzf", "qjzf", "3nzf", "1yzf"),
                   per_sort=200, pages=1):
    """多排序取并集 → {code: name}"""
    pool = {}
    for ft in ftypes:
        for sc in sorts:
            for pi in range(1, pages + 1):
                try:
                    raw = http_get(API["rank"].format(ft=ft, sc=sc, pi=pi, pn=per_sort))
                    m = re.search(r"datas:\[(.*?)\]", raw, re.S)
                    if not m:
                        break
                    for row in re.findall(r'"(.*?)"', m.group(1)):
                        f = row.split(",")
                        if len(f) >= 17:
                            pool[f[0]] = f[1]
                except Exception as e:
                    print(f"[warn] 排行 {ft}/{sc}/p{pi} 失败: {e}", file=sys.stderr)
                throttle()
    return pool


# ------------------------------------------------------------------ CLI
def _codes_arg(s):
    return [c.strip() for c in (s or "").split(",") if c.strip()]


def main():
    import argparse
    ap = argparse.ArgumentParser(description="fund-source 基金数据源统一层")
    ap.add_argument("action", choices=["nav", "profile", "scale", "history", "compare",
                                        "holders", "fee", "universe", "holdings", "industry"])
    ap.add_argument("--codes", default="", help="逗号分隔的基金代码")
    ap.add_argument("--code", default="", help="单个基金代码")
    ap.add_argument("--type", default="zq", help="universe: 基金大类 zq=债券型 zs=指数型")
    ap.add_argument("--refresh", action="store_true", help="强制刷新缓存")
    ap.add_argument("--indent", type=int, default=1)
    args = ap.parse_args()

    codes = _codes_arg(args.codes) or ([args.code] if args.code else [])

    if args.action == "nav":
        out = fetch_batch_nav(codes)
    elif args.action == "profile":
        out = {}
        for c in codes:
            out[c] = fetch_basic(c)
            d = fetch_detail(c)
            out[c].update({"mg_fee": d["mg_fee"], "trust_fee": d["trust_fee"],
                           "sale_fee": d["sale_fee"], "mgr": d["mgr"],
                           "index_name": d["index_name"], "jjgs": d["jjgs"]})
            sc = fetch_scale(c)
            out[c]["scale"] = sc
            out[c]["redemption_fee"] = fetch_redemption_fee(c)
            throttle()
    elif args.action == "scale":
        out = {c: fetch_scale(c) for c in codes}
    elif args.action == "holders":
        out = {c: fetch_holders(c) for c in codes}
    elif args.action == "fee":
        out = {c: fetch_redemption_fee(c) for c in codes}
    elif args.action == "history":
        out = {c: fetch_history(c, refresh=args.refresh) for c in codes}
    elif args.action == "compare":
        out = {}
        for c in codes:
            out[c] = risk_metrics(c)
            throttle()
    elif args.action == "universe":
        out = fetch_universe(ftypes=(args.type,))
    elif args.action == "holdings":
        out = {c: fetch_fund_holdings(c) for c in codes}
    elif args.action == "industry":
        out = {c: fetch_industry_alloc(c) for c in codes}
    else:
        out = {}

    print(json.dumps(out, ensure_ascii=False, indent=args.indent))


if __name__ == "__main__":
    main()
