#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
market_source — 市场信息源（确定性层）

只抓「数字」，不产文字结论、零 token。供 fund-space 每日操作建议流程使用；
解读层（fund-brief / Agent）拿本脚本的结构化 JSON 直接分析。

设计原则
--------
1) **把解读层需要的每一个数字都算好，不要留给人现查。**
   2026-10-28 那轮分析里，解读层手工补算了 8 类数字（阶段涨幅、距高点回撤、
   主力资金流、板块宽度、全市场涨跌家数、同口径成交额同比、板块代码映射、涨跌归因），
   本脚本现已全部内置。

2) **多源降级，绝不单点。**
   2026-10-28 实测：东财 push2/push2his 被限流时全域不可用（连续 15 分钟），
   而新浪 / 腾讯 / 天天基金全部正常 —— 单点依赖会让整条自动化链断掉。
   因此指数走「东财 → 腾讯 → 新浪」三级降级，日线走「东财 → 腾讯」两级降级。

数据源
------
  A 股指数 / 板块 / 成交额 / 资金流 / 宽度 —— 东方财富 push2（主）→ 腾讯 qt.gtimg.cn（备）
  A 股日线历史 / 分时成交额              —— 东方财富 push2his（主）→ 腾讯 ifzq（备）
  美股指数 / 恒生指数 / A 股指数备源      —— 新浪财经 hq.sinajs.cn（GBK，需 Referer）
  基金净值 / 基本面                       —— 天天基金 fundmobapi（见 fund-data skill）

CLI
---
    python3 market_source.py                    # 全部（默认）
    python3 market_source.py indices            # 核心指数 + 阶段涨幅
    python3 market_source.py sectors            # 板块涨跌 + 阶段涨幅
    python3 market_source.py turnover           # 两市成交额 + 同比
    python3 market_source.py breadth            # 全市场涨跌家数
    python3 market_source.py flow 机器人        # 指定板块资金流与宽度
    python3 market_source.py history 机器人     # 指定标的阶段统计
    python3 market_source.py map                # 板块代码速查（防 BK 代码记错）

开销边界（写死，不放开）
------------------------
  - 每次运行 ≤ 20 个 HTTP GET，全部轻量（几百字节 ~ 几十 KB），零 token
  - 不抓新闻全文、不接 LLM、不做长序列缓存
  - 阶段涨幅基于日线收盘，标明窗口长度；不与盘中「近 N 日」混用
"""

import json
import os
import ssl
import sys
import time
import urllib.request

from . import paths

# 本地快照缓存目录（与 fund-data skill 同一套思路：接口挂了用最近一次成功数据）
CACHE_DIR = str(paths.cache_dir())
CACHE_TTL_SECONDS = 6 * 3600  # 盘中 6 小时内可复用；超时则强制回源

# ---- 东财（主源）
EM_A_INDEX = "https://push2.eastmoney.com/api/qt/ulist.np/get"
EM_SECTORS = "https://push2.eastmoney.com/api/qt/clist/get"
EM_TURNOVER = "https://push2.eastmoney.com/api/qt/stock/get"
EM_HIS = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
EM_TRENDS = "https://push2his.eastmoney.com/api/qt/stock/trends2/get"

# ---- 新浪（备源 / 美股 / 港股）
SINA = "https://hq.sinajs.cn/list="
SINA_REFERER = "https://finance.sina.com.cn"

# ---- 腾讯（备源）
TX_QT = "https://qt.gtimg.cn/q="
TX_QT_REFERER = "https://gu.qq.com/"
TX_KLINE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"

# ---- 全球资产 / 地缘 / 避险（新浪外盘，2026-11-01 新增）
# 用途：补齐「全球资产」「战争导向（油价）」「情绪（避险资产）」三个分析维度。
# 字段位置因品种而异，故逐个写死映射，不做通用猜测。
#   hf_* 格式：0最新 4最高 5最低 6时间 7昨收 8今开 12日期 13名称
#   DINIW 格式：1最新 5昨收 6最高 7最低 9名称 10日期
GLOBAL_ASSETS = [
    # symbol, 名称, 分组, price_i, prev_i, high_i, low_i, name_i, date_i
    ("hf_CL",       "纽约原油WTI",      "能源",   0, 7, 4, 5, 13, 12),
    ("hf_OIL",      "布伦特原油",        "能源",   0, 7, 4, 5, 13, 12),
    ("hf_GC",       "纽约黄金",          "贵金属", 0, 7, 4, 5, 13, 12),
    ("hf_SI",       "纽约白银",          "贵金属", 0, 7, 4, 5, 13, 12),
    ("DINIW",       "美元指数",          "汇率",   1, 5, 6, 7, 9, 10),
    ("hf_CHA50CFD", "富时中国A50期货",   "A股预判", 0, 7, 4, 5, 13, 12),
    ("hf_ES",       "标普500期货",       "美股期货", 0, 7, 4, 5, 13, 12),
]

# ------------------------------------------------------------------ 指数与板块清单

# 核心指数（含持仓相关板块，用于判断"我的持仓今天受什么影响"）
A_INDICES = [
    ("1.000001", "上证指数", "sh000001", "s_sh000001"),
    ("0.399001", "深证成指", "sz399001", "s_sz399001"),
    ("0.399006", "创业板指", "sz399006", "s_sz399006"),
    ("1.000688", "科创50", "sh000688", "s_sh000688"),
    ("1.000922", "中证红利", None, None),
    ("2.930955", "红利低波100", None, None),
    ("90.BK1408", "机器人", None, None),
    ("90.BK1036", "半导体", None, None),
    ("90.BK1326", "半导体设备", None, None),
    ("90.BK1325", "半导体材料", None, None),
]

# 板块代码速查表 —— BK 编号极易记错，必须反查不得凭印象写
# 教训：BK0916 是「氮化镓」不是「半导体设备」；正确是 BK1326 半导体设备 / BK1325 半导体材料
SECTOR_CODE_MAP = {
    "机器人": "90.BK1408",
    "半导体": "90.BK1036",
    "半导体设备": "90.BK1326",
    "半导体材料": "90.BK1325",
    "模拟芯片设计": "90.BK1330",
    "数字芯片设计": "90.BK1331",
    "自动化设备": "90.BK1237",
    "工控设备": "90.BK1407",
    "专用设备": "90.BK0910",
    "氮化镓": "90.BK0916",
    "通信设备": "90.BK0448",
    "光刻机": "90.BK1053",
    "白酒": "90.BK1277",
    "银行": "90.BK0475",
    "证券": "90.BK0473",
    "保险": "90.BK0474",
    "煤炭": "90.BK0437",
    "电力": "90.BK0428",
    "有色金属": "90.BK0478",
    "国防军工": "90.BK0490",
    "光伏设备": "90.BK0733",
    "人工智能": "90.BK0800",
    "算力": "90.BK1156",
    "存储芯片": "90.BK1037",
    "CPO": "90.BK1134",
    "工程机械": "90.BK0545",
    "船舶制造": "90.BK0729",
    "电子元件": "90.BK0459",
    "消费电子": "90.BK0455",
    "汽车零部件": "90.BK0481",
    "传媒": "90.BK0486",
    "软件开发": "90.BK0737",
    "电池": "90.BK1033",
    "光伏": "90.BK0733",
    "创新药": "90.BK0465",
    "证券": "90.BK0473",
}

US_INDICES = [
    ("gb_ndx", "纳斯达克100"),
    ("gb_ixic", "纳斯达克"),
    ("gb_inx", "标普500"),
    ("gb_dji", "道琼斯"),
    ("gb_sox", "费城半导体"),
]
HK_INDICES = [("rt_hkHSI", "恒生指数")]

_ctx = ssl.create_default_context()


# ------------------------------------------------------------------ 基础工具
def _get(url, referer=None, encoding="utf-8", timeout=15, retry=2):
    last = None
    for i in range(retry):
        try:
            headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}
            if referer:
                headers["Referer"] = referer
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, context=_ctx, timeout=timeout) as r:
                return r.read().decode(encoding, errors="replace")
        except Exception as e:
            last = e
            if i < retry - 1:
                time.sleep(1.0 * (i + 1))
    raise last


def _num(v):
    try:
        if v is None or v == "-" or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _json_get(url, **kw):
    return json.loads(_get(url, **kw))


def _nocache(url):
    """给东财 URL 加毫秒时间戳，穿透 CDN 边缘缓存。

    坑（2026-11-04 实测）：东财 push2 的 clist 接口在没有 `_` 参数时，
    会直接返回 CDN 上的**前一日快照**，而且 HTTP 200、JSON 结构完整、
    _meta 也标 live —— 属于「假新鲜」。当天 14:19 用旧写法拿到的是 11-03 的
    板块数据（半导体设备显示 -6.95%），而当日实际 +14.26%，
    相差 21pp，足以让判断完全反过来。
    所有 clist/get 请求一律带 `_`。
    """
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}_={int(time.time() * 1000)}"


def _beijing_now(now=None):
    import datetime as dt
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("Asia/Shanghai")
    now = now or dt.datetime.fromtimestamp(time.time(), zone)
    return now.replace(tzinfo=zone) if now.tzinfo is None else now.astimezone(zone)


def _expected_trading_date(now=None):
    """当前应看到的最新数据日期。

    盘前（09:30 前）看到的是上一交易日；盘中/收盘后看到的是当日。
    周末顺延到周五。
    """
    import datetime as _dt
    now = _beijing_now(now)
    d = now.date()
    if now.weekday() >= 5:                      # 周六/周日 → 退到周五
        d -= _dt.timedelta(days=now.weekday() - 4)
        return d.strftime("%Y-%m-%d")
    if now.time() < _dt.time(9, 30):            # 盘前 → 上一交易日
        d -= _dt.timedelta(days=1)
        while d.weekday() >= 5:
            d -= _dt.timedelta(days=1)
    return d.strftime("%Y-%m-%d")


def _assert_fresh(rows, field="f124", max_lag_min=10, label="数据", now=None):
    """用东财自带的 f124 数据时间戳校验新鲜度，过期抛错。

    比「响应里有没有数据」可靠：过期数据一样有数据。

    坑（2026-11-04 晚修正）：最初一律按「滞后 >10 分钟即过期」，
    收盘后 19:46 跑 brief 时把 16:12 的**当日终值**判成过期（滞后 217 分钟），
    导致宽度直接缺失。收盘后数据不再更新，当日值就是终值 —— 不能按分钟卡。
    现在按交易时段分档：
      盘中       → 分钟滞后 ≤ max_lag_min
      收盘后     → 只要求日期 == 当日（终值可为数小时前）
      盘前/周末  → 只要求日期 == 最近一个应有交易日
    """
    import datetime as dt
    import math
    ts = [r.get(field) for r in rows if isinstance(r.get(field), (int, float))
          and math.isfinite(r[field]) and r[field] > 0]
    if not ts:
        return None  # 无时间戳仅表示无法核验，不能证明新鲜
    now = _beijing_now(now)
    newest = int(max(ts))
    data_time = dt.datetime.fromtimestamp(newest, now.tzinfo)
    if data_time > now:
        raise RuntimeError(f"{label}时间戳位于未来：{data_time.isoformat()}")
    d_data = data_time.strftime("%Y-%m-%d")
    expect = _expected_trading_date(now)
    if d_data != expect:
        raise RuntimeError(f"{label}快照非最新交易日：数据 {d_data}，应有 {expect}")

    # 周末无分钟门槛；午休只要求接近 11:30 的上午终值。
    hm = now.strftime("%H:%M")
    weekday = now.weekday() < 5
    intraday = weekday and ("09:30" <= hm <= "11:30" or "13:00" <= hm <= "15:00")
    lunch = weekday and "11:30" < hm < "13:00"
    if intraday or lunch:
        reference = now.replace(hour=11, minute=30, second=0, microsecond=0) if lunch else now
        lag_min = (reference.timestamp() - newest) / 60
        if lag_min > max_lag_min:
            d_show = data_time.strftime("%m-%d %H:%M")
            raise RuntimeError(f"{label}快照滞后 {lag_min:.0f} 分钟（数据 {d_show}，阈值 {max_lag_min} 分钟）")
    return newest


# ------------------------------------------------------------------ 快照缓存
def _cache_path(key):
    safe = "".join(ch for ch in str(key) if ch.isalnum() or ch in "._-")
    return os.path.join(CACHE_DIR, f"{safe}.json")


def cache_load(key, max_age=CACHE_TTL_SECONDS):
    """读快照缓存。返回 (payload, age_seconds) —— age 供调用方标注数据新鲜度。"""
    p = _cache_path(key)
    if not os.path.exists(p):
        return None, None
    try:
        st = os.stat(p)
        age = time.time() - st.st_mtime
        if age > max_age:
            return None, age
        with open(p, encoding="utf-8") as f:
            return json.load(f), age
    except Exception:
        return None, None


def cache_save(key, payload):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        p = _cache_path(key)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


def cached_fetch(key, fetcher, max_age=CACHE_TTL_SECONDS, allow_stale=True):
    """取数 + 缓存。fetcher 抛异常时回退到最近一次成功快照。

    返回 (data, meta)：
      meta = {"source": "live"|"cache", "age_seconds": int|None, "stale": bool}
    关键：回退到缓存时必须标记 stale=True 并给出数据时间，
    否则下游会把「10 分钟前的数据」当成「此刻的数据」用。
    """
    try:
        data = fetcher()
        cache_save(key, data)
        return data, {"source": "live", "age_seconds": 0, "stale": False}
    except Exception as e:
        payload, age = cache_load(key, max_age=max_age)
        if payload is not None:
            return payload, {"source": "cache", "age_seconds": int(age or 0),
                             "stale": True, "reason": str(e)[:120]}
        if allow_stale:
            payload, age = cache_load(key, max_age=10 ** 9)
            if payload is not None:
                return payload, {"source": "cache_stale", "age_seconds": int(age or 0),
                                 "stale": True, "reason": str(e)[:120]}
        raise


# ------------------------------------------------------------------ 日线历史
KLINE_CACHE_LEN = 130   # 缓存存 130 根全量，任意窗口都能从缓存切出来


def fetch_kline(secid, limit=60):
    """日线历史（东财主源 → 腾讯备源 → 本地缓存）。

    返回 [{date, close, pct, amount_yi}]，正序，最多 limit 根。

    字段顺序（踩坑记录）：东财 kline 返回 f51日期,f52开,f53收,f54高,f55低,f56量,f57额,f59涨跌幅。
    f58（振幅）本接口未请求，因此涨跌幅在下标 7 而不是 8。

    缓存设计要点：缓存存**全量 130 根**，不是按请求的 limit 存 ——
    否则先请求 limit=5 会把缓存写成 5 根，之后请求 20 日窗口就取不到基准日，
    导致 cum_20d 静默变成 None（实测踩过）。

    坑（已修，2026-11-04）：以前无论 limit 传多大，都只向东财要 KLINE_CACHE_LEN=130 根，
    于是 fetch_kline(secid, 500) 静默返回 130 根，MA250 实际算成了 MA130。
    现在取 max(KLINE_CACHE_LEN, limit)，请求多少就拉多少。
    """
    key = f"kline_{secid.replace('.', '_')}"
    want = max(KLINE_CACHE_LEN, limit)
    rows, source = _kline_em(secid, want)
    if rows:
        cache_save(key, rows)
        return rows[-limit:]
    rows = _kline_tx(secid, limit)
    if rows:
        # 腾讯源无成交额；与缓存里的东财数据拼接（东财在前，腾讯补最新）
        cached, _ = cache_load(key, max_age=10 ** 9)
        merged = list(cached or [])
        if merged:
            have = {r["date"] for r in merged}
            for r in rows:
                if r["date"] not in have:
                    merged.append(r)
            merged.sort(key=lambda r: r["date"])
            cap = max(KLINE_CACHE_LEN, limit)
            if len(merged) > cap:
                merged = merged[-cap:]
            cache_save(key, merged)
            return merged[-limit:]
        cache_save(key, rows)
        return rows
    cached, _ = cache_load(key, max_age=10 ** 9)
    return (cached or [])[-limit:]


def _kline_em(secid, limit):
    try:
        url = (f"{EM_HIS}?secid={secid}&fields1=f1,f2,f3"
               f"&fields2=f51,f52,f53,f54,f55,f56,f57,f59"
               f"&klt=101&fqt=0&end=20500101&lmt={limit}")
        data = _json_get(url, timeout=25)
        dd = data.get("data")
        if not dd or not dd.get("klines"):
            return [], None
        out = []
        for line in dd["klines"]:
            p = line.split(",")
            if len(p) < 8:
                continue
            out.append({
                "date": p[0], "close": _num(p[2]),
                "amount_yi": round(_num(p[6]) / 1e8, 1) if _num(p[6]) is not None else None,
                "pct": _num(p[7]),
            })
        return out, "eastmoney"
    except Exception:
        return [], None


def _kline_tx(secid, limit):
    """腾讯日 K 备源。仅支持沪深指数（sh/sz + 6 位代码），板块（90.BKxxxx）不支持。

    注意：腾讯 K 线返回的是 [日期,开,收,高,低,成交量]（复权），
    没有成交额字段，所以 amount_yi 为 None；涨跌幅由收盘价自算。
    """
    code = secid.split(".")[-1]
    if secid.startswith("90.") or not code.isdigit() or len(code) != 6:
        return []
    prefix = "sh" if code.startswith(("000", "001", "688")) else "sz"
    sym = f"{prefix}{code}"
    try:
        url = f"{TX_KLINE}?param={sym},day,,,{limit},qfq"
        data = _json_get(url, referer=TX_QT_REFERER, timeout=25)
        node = (data.get("data") or {}).get(sym) or {}
        series = node.get("qfqday") or node.get("day") or []
        out = []
        prev = None
        for row in series:
            if len(row) < 6:
                continue
            close = _num(row[2])
            pct = round((close / prev - 1) * 100, 2) if (close and prev) else None
            out.append({"date": row[0], "close": close, "amount_yi": None, "pct": pct})
            prev = close
        return out
    except Exception:
        return []


def stage_stats(secid, windows=(1, 5, 20, 60)):
    """阶段统计：N 日累计涨幅、距 N 日高点回撤、区间成交额均值。

    这是判断「急涨 vs 趋势」的核心：单日 +6% 但近 20 日只有 +1% → 急涨；
    近 20 日 +30% 且持续新高 → 趋势。解读层不该自己拉历史算。

    能力边界：板块指数（90.BKxxxx）的历史**只有东财一个源**，
    腾讯/新浪都不提供板块 K 线。东财被限流时，板块阶段数据不可得 ——
    此时靠本地缓存兜底（东财正常时已落盘），并标记 stale。
    """
    try:
        rows = fetch_kline(secid, limit=max(windows) + 5)
    except Exception:
        rows = []
    if len(rows) < 2:
        rows = []
    if not rows:
        cached, age = cache_load(f"kline_{secid.replace('.', '_')}", max_age=10 ** 9)
        if cached:
            rows = cached
        else:
            return None
    if not rows:
        return None
    last = rows[-1]
    out = {"secid": secid, "date": last["date"], "close": last["close"],
           "today_pct": last["pct"], "windows": {}}
    for w in windows:
        if len(rows) < w + 1:
            continue
        base = rows[-w - 1]["close"]
        if not base:
            continue
        seg = rows[-(w + 1):]
        highs = [r["close"] for r in seg if r["close"] is not None]
        amounts = [r["amount_yi"] for r in seg if r["amount_yi"] is not None]
        peak = max(highs) if highs else None
        dd = (last["close"] / peak - 1) * 100 if peak and last["close"] else None
        out["windows"][f"{w}d"] = {
            "cum_pct": round((last["close"] / base - 1) * 100, 2) if base else None,
            "peak": round(peak, 2) if peak else None,
            "dd_from_peak_pct": round(dd, 2) if dd is not None else None,
            "avg_amount_yi": round(sum(amounts) / len(amounts), 1) if amounts else None,
        }
    return out


# ------------------------------------------------------------------ A 股指数
def fetch_a_indices(with_stage=True):
    """A 股指数 + 阶段涨幅。三级降级：东财 → 腾讯 → 新浪。

    坑：东财 ulist 接口在 secids 较多时会**静默返回空 diff**（HTTP 200 但 data 为空），
    且脚本仍会报 ok:true —— 数据缺失被伪装成正常输出。
    对策：分批（3 个一批）+ 重试 3 次 + 失败批次点名 + 主源整体不可用时切备源，
    最终列表为空则强制 ok=false，绝不让「缺数据」伪装成「正常但全零」。
    """
    out, errors = _a_indices_em()
    if out:
        return out, errors
    errors.append("东财主源不可用（限流或静默失败），切换备源")
    out, e2 = _a_indices_tx()
    if out:
        errors += e2
        errors.append("已降级到腾讯行情源")
        for row in out:
            _attach_stage(row, errors)
        return out, errors
    errors += e2
    out, e3 = _a_indices_sina()
    if out:
        errors += e3
        errors.append("已降级到新浪行情源")
        return out, errors
    errors += e3
    return [], errors


def _a_indices_em():
    out, errors = [], []
    BATCH = 3
    for i in range(0, len(A_INDICES), BATCH):
        chunk = A_INDICES[i:i + BATCH]
        secids = ",".join(c for c, _, _, _ in chunk)
        url = _nocache(f"{EM_A_INDEX}?secids={secids}&fields=f2,f3,f4,f12,f14,f124&fltt=2&invt=2")
        got = []
        for attempt in range(3):
            try:
                data = _json_get(url)
                diff = (data.get("data") or {}).get("diff") or []
                if diff:
                    got = diff
                    break
            except Exception as e:
                errors.append(f"{secids} 请求异常: {e}")
            time.sleep(1.0 * (attempt + 1))
        if not got:
            errors.append(f"批次无数据({secids})，该批指数缺失")
            continue
        name = {c: n for c, n, _, _ in chunk}
        for d in got:
            secid = d.get("f12")
            row = {
                "market": "A", "source": "eastmoney",
                "name": d.get("f14") or name.get(secid, secid),
                "code": secid,
                "price": _num(d.get("f2")),
                "chg_pct": _num(d.get("f3")),
                "chg": _num(d.get("f4")),
                "secid": _full_secid(secid),
            }
            _attach_stage(row, errors)
            out.append(row)
    local = {c: n for c, n, _, _ in A_INDICES}
    for row in out:
        if not row["name"]:
            row["name"] = local.get(row["code"], row["code"])
    return out, errors


def _attach_stage(row, errors):
    if not row.get("secid"):
        return
    try:
        st = stage_stats(row["secid"], windows=(5, 20))
        if st:
            row["stage"] = st["windows"]
            row["stage_date"] = st["date"]
    except Exception as e:
        errors.append(f"{row['name']} 阶段涨幅获取失败: {e}")


def _a_indices_tx():
    """腾讯备源：一次请求多标的。字段：v_code="1~名称~代码~现价~昨收~今开~...~涨跌~涨跌幅~..."。"""
    pairs = [(c, n, tx) for c, n, tx, _ in A_INDICES if tx]
    if not pairs:
        return [], []
    syms = [tx for _, _, tx in pairs]
    try:
        raw = _get(TX_QT + ",".join(syms), referer=TX_QT_REFERER, encoding="gbk")
    except Exception as e:
        return [], [f"腾讯备源请求失败: {e}"]
    out = []
    for line in raw.strip().split(";"):
        line = line.strip()
        if "=" not in line or "pv_none_match" in line:
            continue
        key = line.split("=", 1)[0].strip().replace("v_", "")
        body = line.split('="', 1)[1].rstrip('"')
        p = body.split("~")
        if len(p) < 33:
            continue
        meta = next((m for m in pairs if m[2] == key), None)
        out.append({
            "market": "A", "source": "tencent",
            "name": p[1] or (meta[1] if meta else key),
            "code": p[2], "price": _num(p[3]), "prev_close": _num(p[4]),
            "chg": _num(p[31]), "chg_pct": _num(p[32]),
            "secid": f"{'1' if key.startswith('sh') else '0'}.{p[2]}",
        })
    return out, []


def _a_indices_sina():
    """新浪备源：s_ 前缀精简格式「名称,现价,涨跌额,涨跌幅,成交量,成交额」。"""
    syms = [s for _, _, _, s in A_INDICES if s]
    if not syms:
        return [], []
    try:
        raw = _get(SINA + ",".join(syms), referer=SINA_REFERER, encoding="gbk")
    except Exception as e:
        return [], [f"新浪备源请求失败: {e}"]
    out = []
    for line in raw.strip().split(";"):
        line = line.strip()
        if "=" not in line:
            continue
        key = line.split("=", 1)[0].strip().replace("var hq_str_", "")
        body = line.split('="', 1)[1].rstrip('"')
        p = body.split(",")
        if len(p) < 4:
            continue
        out.append({
            "market": "A", "source": "sina",
            "name": p[0], "code": key.replace("s_", ""),
            "price": _num(p[1]), "chg": _num(p[2]), "chg_pct": _num(p[3]),
            "secid": None,
        })
    return out, []


def _full_secid(code):
    """把 f12 纯代码还原成带市场前缀的 secid（板块 90. / 沪 1. / 深 0. / 中证 2.）。"""
    if not code:
        return None
    if code.startswith("BK"):
        return f"90.{code}"
    if code.startswith(("399", "00", "30")):
        return f"0.{code}"
    if code.startswith("H") or code.startswith("9"):
        return f"2.{code}"
    return f"1.{code}"


# ------------------------------------------------------------------ A 股行业板块
def fetch_sectors(top_n=8):
    """板块涨跌前 N（涨/跌）+ 每个板块的阶段涨幅。"""
    def _sectors(po):
        url = _nocache(
            f"{EM_SECTORS}?pn=1&pz={top_n}&po={po}&np=1&fltt=2&invt=2"
            f"&fid=f3&fs=m:90+t:2&fields=f2,f3,f12,f14,f124")
        data = _json_get(url)
        diff = (data.get("data") or {}).get("diff") or []
        if not diff:
            raise RuntimeError("板块返回空")
        _assert_fresh(diff, label="板块")
        return [{"name": d.get("f14"), "code": d.get("f12"),
                 "chg_pct": _num(d.get("f3")), "pt": _num(d.get("f2")),
                 "secid": f"90.{d.get('f12')}"}
                for d in diff]

    def _attach(rows):
        for r in rows:
            try:
                st = stage_stats(r["secid"], windows=(5, 20))
                if st:
                    r["stage"] = st["windows"]
            except Exception:
                pass
        return rows

    def _fetch():
        return {"gainers": _attach(_sectors(1)), "losers": _attach(_sectors(0))}

    data, meta = cached_fetch("sectors", _fetch)
    data["_meta"] = meta
    return data


# ------------------------------------------------------------------ 板块资金流与宽度
def fetch_sector_flow(secid, top_n=12, label=None):
    """板块成分股：主力净流入 + 上涨家数占比 + 涨停家数 + 领涨股。

    「热度空前高」需要三个证据：涨得全（全涨家数占比）、涨得猛（主力净流入）、
    有票涨停（涨停家数）。只看板块涨幅是不够的。

    坑（2026-11-04 修）：以前 name 取 rows[0]["f14"]，那是**第一只成分股**的名字，
    于是输出「京仪装备 净流入 162 亿」被当成板块名；且 pz=100 只取 100 只成分股，
    涨停家数被硬截断为 100。现在：
      - name 用传入的 label（板块名），取不到再退回 secid
      - 返回 truncated 标记；涨停家数在截断时写 "≥N"
    """
    PZ = 100

    def _fetch():
        code = secid.split(".")[-1]
        url = _nocache(
            f"{EM_SECTORS}?pn=1&pz={PZ}&po=1&np=1&fltt=2&invt=2"
            f"&fid=f3&fs=b:{code}&fields=f2,f3,f12,f14,f62,f124")
        data = _json_get(url, timeout=25)
        diff = (data.get("data") or {}).get("diff") or []
        if not diff:
            raise RuntimeError("板块成分股返回空")
        _assert_fresh(diff, label="板块成分股")
        total = (data.get("data") or {}).get("total")
        truncated = bool(total and total > len(diff))
        up = [d for d in diff if (_num(d.get("f3")) or 0) > 0]
        limit_up = [d for d in diff if (_num(d.get("f3")) or 0) >= 9.8]
        inflow = sum(_num(d.get("f62")) or 0 for d in diff) / 1e8
        rows = sorted(diff, key=lambda d: -(_num(d.get("f3")) or 0))
        return {
            "secid": secid,
            "name": label or secid,
            "constituents": total or len(diff),
            "sampled": len(diff),
            "truncated": truncated,
            "up_count": len(up),
            "up_ratio_pct": round(len(up) / len(diff) * 100, 1) if diff else None,
            "limit_up_count": len(limit_up),
            "limit_up_display": (f"≥{len(limit_up)} 家（仅取样 {len(diff)} 只）"
                                 if truncated else f"{len(limit_up)} 家"),
            "main_inflow_yi": round(inflow, 2),
            "top_gainers": [{"name": d.get("f14"), "chg_pct": _num(d.get("f3")),
                             "main_yi": round((_num(d.get("f62")) or 0) / 1e8, 2)}
                            for d in rows[:top_n]],
        }

    data, meta = cached_fetch(f"flow_{secid.replace('.', '_')}", _fetch)
    data["_meta"] = meta
    return data


def fetch_breadth():
    """全市场涨跌家数（普涨 vs 分化 的判据）。

    必须同时取沪市与深市再合并 —— 只取上证会把样本砍掉一半，
    2026-10-30 实测：沪市 455涨/1855跌，深市 425涨/2475跌；
    只看沪市得出上涨占比 19.7%，合并后为 16.9%，低估恐慌程度约 3pp。
    """
    def _fetch():
        url = _nocache(
            f"{EM_A_INDEX}?secids=1.000001,0.399001"
            f"&fields=f2,f3,f12,f14,f104,f105,f106,f124&fltt=2&invt=2")
        data = _json_get(url)
        diff = (data.get("data") or {}).get("diff") or []
        if not diff:
            raise RuntimeError("涨跌家数返回空")
        _assert_fresh(diff, label="涨跌家数")
        up = down = flat = 0
        detail = {}
        for d in diff:
            u, dn, fl = _num(d.get("f104")), _num(d.get("f105")), _num(d.get("f106"))
            if u is None or dn is None:
                continue
            up += int(u); down += int(dn); flat += int(fl or 0)
            detail[d.get("f14") or d.get("f12")] = {
                "up": int(u), "down": int(dn), "flat": int(fl or 0)}
        if not detail:
            raise RuntimeError("涨跌家数无有效字段")
        return {
            "up": up, "down": down, "flat": flat,
            "advance_ratio_pct": round(up / (up + down) * 100, 1) if (up + down) else None,
            "by_market": detail,
            "note": "沪市 + 深市合并口径；advance_ratio = 上涨 / (上涨+下跌)",
        }

    data, meta = cached_fetch("breadth", _fetch)
    data["_meta"] = meta
    return data


# ------------------------------------------------------------------ 成交额
def _turnover_em_pair():
    """东财快照：f48=成交额（元）。sh=上证指数口径，sz=深证成指口径。"""
    def _one(secid):
        url = _nocache(f"{EM_TURNOVER}?secid={secid}&fltt=2&invt=2&fields=f43,f44,f45,f46,f47,f48,f57,f58")
        data = _json_get(url)
        diff = (data.get("data") or {}).get("diff") or []
        return diff[0] if diff else None

    def _yi(d):
        if not d:
            return None
        v = _num(d.get("f48"))
        return round(v / 1e8, 2) if v else None

    sh_yi = _yi(_one("1.000001"))
    sz_yi = _yi(_one("0.399001"))
    if not sh_yi and not sz_yi:
        raise RuntimeError("东财成交额返回空")
    return sh_yi, sz_yi


def _turnover_tx_pair():
    """腾讯备源：qt.gtimg.cn 第 37 项为成交额（万元），/1e4 得亿元。

    实测 sh000001 + sz399001 两项相加即两市成交额，与东财日线口径一致，
    无需再乘任何系数（2026-11-04 交叉验证：腾讯 7815.4+8968.3=16783.7亿
    vs 日线 11-04 合计 16747.3亿，差异仅来自快照时点）。
    """
    raw = _get(TX_QT + "sh000001,sz399001", referer=TX_QT_REFERER, encoding="gbk")
    got = {}
    for line in raw.strip().split(";"):
        line = line.strip()
        if "=" not in line or "pv_none_match" in line:
            continue
        key = line.split("=", 1)[0].strip().replace("v_", "")
        body = line.split('="', 1)[1].rstrip('"')
        p = body.split("~")
        if len(p) < 38:
            continue
        amt = _num(p[37])
        if amt:
            got[key] = round(amt / 1e4, 2)
    if not got:
        raise RuntimeError("腾讯成交额返回空")
    return got.get("sh000001"), got.get("sz399001")


def fetch_turnover():
    """两市成交额：东财快照 → 腾讯实时 → 当日日线，三级回退。

    坑（已修，2026-11-04）：旧实现只有东财一源，东财限流时 cached_fetch 会回退到
    「allow_stale 的任意旧快照」，实测把 2026-10-28 11:00 手工预热的基线
    8651.71 亿当成当日值返回，只在 _meta 里埋一句 cache_stale —— 下游拿到的
    是一个看起来完全正常、实际过期 7 天的数字。现在：
      1. 三级回退，任一源拿到就标 source，读数可信；
      2. 全失败直接抛错（allow_stale=False），宁可报错也不给旧数。
    """
    def _fetch():
        errors = []
        for name, fn in (("eastmoney", _turnover_em_pair), ("tencent", _turnover_tx_pair)):
            try:
                sh_yi, sz_yi = fn()
                if sh_yi or sz_yi:
                    total = round((sh_yi or 0) + (sz_yi or 0), 2) if (sh_yi and sz_yi) else None
                    return {
                        "sh_turnover_yi": sh_yi, "sz_turnover_yi": sz_yi,
                        "total_turnover_yi": total, "source": name,
                        "note": "沪市=上证指数口径，深市=深证成指口径",
                    }
            except Exception as e:
                errors.append(f"{name}:{str(e)[:60]}")
        # 兜底：当日日线（收盘后与快照等价；盘中为最近一次落库分钟值）
        try:
            rows = fetch_turnover_yoy(2)["daily"]
            if rows:
                last = rows[-1]
                expected = _expected_trading_date()
                if last.get("date") != expected:
                    raise RuntimeError(f"日线非最新交易日：数据 {last.get('date')}，应有 {expected}")
                return {
                    "sh_turnover_yi": last["sh_yi"], "sz_turnover_yi": last["sz_yi"],
                    "total_turnover_yi": last["total_yi"], "source": "kline",
                    "note": f"快照源均失败，退回日线 {last['date']}；盘中可能略滞后",
                }
        except Exception as e:
            errors.append(f"kline:{str(e)[:60]}")
        raise RuntimeError("成交额三源均失败: " + "; ".join(errors))

    data, meta = cached_fetch("turnover", _fetch, max_age=600, allow_stale=False)
    data["_meta"] = meta
    now = _beijing_now()
    hm = now.strftime("%H:%M")
    data["is_intraday"] = now.weekday() < 5 and "09:30" <= hm <= "15:00"
    if data["is_intraday"]:
        data["note"] = data.get("note", "") + "；当前为盘中快照，不可与昨日全天直接比较"
    return data


def fetch_turnover_yoy(days=5):
    """两市成交额近 N 日（沪深口径，来自日线，非当前快照）。

    坑：trends2 分时接口返回的是**每分钟增量**，比较「今日 vs 昨日同一时点」
    必须先按分钟累加，直接取最后一条会得到荒谬值。
    """
    agg = {}
    for secid, key in (("1.000001", "沪"), ("0.399001", "深")):
        try:
            for r in fetch_kline(secid, limit=days):
                agg.setdefault(r["date"], {})[key] = r["amount_yi"]
        except Exception:
            continue
    rows = []
    for dt in sorted(agg):
        sh = agg[dt].get("沪")
        sz = agg[dt].get("深")
        total = round(sh + sz, 1) if (sh is not None and sz is not None) else None
        rows.append({"date": dt, "sh_yi": sh, "sz_yi": sz, "total_yi": total})
    yoy = None
    if len(rows) >= 2 and rows[-1]["total_yi"] and rows[-2]["total_yi"]:
        yoy = round((rows[-1]["total_yi"] / rows[-2]["total_yi"] - 1) * 100, 1)
    intraday = "09:30" <= time.strftime("%H:%M") <= "15:00"
    return {
        "daily": rows,
        "latest_vs_prev_pct": yoy,
        "comparable": not intraday,
        "note": ("当日为盘中快照（半天 vs 全天），此同比不可直接解读；"
                 "盘中判断量能请用 intraday_same_time 的同时点口径"
                 if intraday else "当日已收盘，全日同比可用"),
    }


def fetch_intraday_same_time(secid="1.000001", hm="11:00"):
    """同一时点累计成交额对比（今日 vs 昨日）—— 盘中判断「放量/缩量」的正确口径。

    坑：trends2 每条是**该分钟成交额**，必须累加；且 p[6]=成交额、p[5]=成交量(手)。
    """
    url = (f"{EM_TRENDS}?secid={secid}&fields1=f1,f2,f3,f4,f5,f6,f7,f8"
           f"&fields2=f51,f52,f53,f54,f55,f56,f57,f58&iscr=0&ndays=5")
    try:
        data = _json_get(url, timeout=25)
    except Exception:
        return None
    tr = (data.get("data") or {}).get("trends") or []
    byday = {}
    for it in tr:
        p = it.split(",")
        if len(p) < 7:
            continue
        byday.setdefault(p[0][:10], []).append((p[0][11:], _num(p[6]) or 0))
    res = {}
    for dt, series in byday.items():
        def cum(target, s=series):
            return round(sum(a for t, a in s if t <= target) / 1e8, 1)
        res[dt] = {"cum_to_%s_yi" % hm: cum(hm),
                   "full_day_yi": round(sum(a for _, a in series) / 1e8, 1)}
    dates = sorted(res)
    yoy = None
    if len(dates) >= 2:
        a, b = res[dates[-1]], res[dates[-2]]
        ka = "cum_to_%s_yi" % hm
        if a.get(ka) and b.get(ka):
            yoy = round((a[ka] / b[ka] - 1) * 100, 1)
    return {"as_of_hm": hm, "by_day": res, "today_vs_prev_same_time_pct": yoy}


# ------------------------------------------------------------------ 美股 + 港股
def fetch_us_hk():
    codes = US_INDICES + HK_INDICES
    url = SINA + ",".join(c for c, _ in codes)
    raw = _get(url, referer=SINA_REFERER, encoding="gbk")
    name = {c: n for c, n in codes}
    out = []
    for line in raw.strip().split(";"):
        line = line.strip()
        if "=" not in line:
            continue
        key = line.split("=", 1)[0].strip().replace("var hq_str_", "")
        body = line.split('="', 1)[1].rstrip('"')
        parts = body.split(",")
        if not parts or not parts[0]:
            continue
        if key.startswith("gb_"):
            out.append({
                "market": "US", "name": name.get(key, parts[0]), "code": key,
                "price": _num(parts[1]), "chg_pct": _num(parts[2]),
            })
        elif key.startswith("rt_hk"):
            out.append({
                "market": "HK", "name": parts[1] if len(parts) > 1 else name.get(key),
                "code": key,
                "price": _num(parts[6]) if len(parts) > 6 else None,
                "chg_pct": _num(parts[8]) if len(parts) > 8 else None,
            })
    return out


# ------------------------------------------------------------------ 全球资产 / 地缘
def fetch_global():
    """全球资产与地缘价格：原油 / 贵金属 / 美元 / A50期货 / 美股期货。

    为什么需要这一层：
    - 油价是本轮通胀→加息的传导起点，也是地缘冲突的直接定价（「战争导向」维度）
    - 黄金/白银是避险偏好的反向指标：避险资产与风险资产同跌 = 流动性挤兑而非普通避险
    - A50 期货是 A 股次日开盘方向的最直接前瞻（比隔夜美股更相关）
    - 美元指数决定人民币与外资流向
    """
    codes = [g[0] for g in GLOBAL_ASSETS]
    url = SINA + ",".join(codes)
    raw = _get(url, referer=SINA_REFERER, encoding="gbk")

    out = []
    for line in raw.strip().split(";"):
        line = line.strip()
        if "=" not in line or '="' not in line:
            continue
        key = line.split("=", 1)[0].strip().replace("var hq_str_", "")
        body = line.split('="', 1)[1].rstrip('"')
        if not body:
            continue
        p = body.split(",")
        meta = next((g for g in GLOBAL_ASSETS if g[0] == key), None)
        if not meta:
            continue
        _, name, group, i_price, i_prev, i_high, i_low, i_name, i_date = meta
        price = _num(p[i_price]) if len(p) > i_price else None
        prev = _num(p[i_prev]) if len(p) > i_prev else None
        chg = round((price / prev - 1) * 100, 2) if price and prev else None
        out.append({
            "group": group,
            "name": (p[i_name] if len(p) > i_name and p[i_name] else name),
            "code": key,
            "price": price,
            "chg_pct": chg,
            "high": _num(p[i_high]) if len(p) > i_high else None,
            "low": _num(p[i_low]) if len(p) > i_low else None,
            "date": p[i_date] if len(p) > i_date else None,
        })

    # 派生判断：单日方向组合（避免解读层每次自己推）
    def _get_chg(code):
        for r in out:
            if r["code"] == code:
                return r["chg_pct"]
        return None

    oil = _get_chg("hf_OIL") or _get_chg("hf_CL")
    gold = _get_chg("hf_GC")
    dxy = _get_chg("DINIW")
    a50 = _get_chg("hf_CHA50CFD")
    signals = {
        "oil_up_5pct": (oil is not None and oil >= 5),
        "gold_down_2pct": (gold is not None and gold <= -2),
        "dollar_up_0_5pct": (dxy is not None and dxy >= 0.5),
        "a50_down_1pct": (a50 is not None and a50 <= -1),
        # 风险资产与避险资产同跌 = 流动性挤兑（黄金避险功能失效）
        "safehaven_failure": (gold is not None and gold <= -1.5),
    }
    return {"assets": out, "signals": signals,
            "note": "油价↑=通胀↑→加息压力↑；黄金↓同时风险资产↓=流动性挤兑；A50期货为A股次日方向前瞻"}


# ------------------------------------------------------------------ 板块代码速查
def fetch_sector_map():
    """按名称反查板块代码（防 BK 编号记错）。

    教训：BK0916 是「氮化镓」不是「半导体设备」；必须用接口反查，不得凭印象写。
    """
    url = (f"{EM_SECTORS}?pn=1&pz=500&po=1&np=1&fltt=2&invt=2"
           f"&fid=f3&fs=m:90+t:2&fields=f3,f12,f14")
    try:
        data = _json_get(url, timeout=25)
        diff = (data.get("data") or {}).get("diff") or []
        live = {d.get("f14"): d.get("f12") for d in diff if d.get("f14")}
        out = []
        for name, code in sorted(SECTOR_CODE_MAP.items()):
            real = live.get(name)
            out.append({
                "name": name, "mapped_code": code, "live_code": real,
                "match": (real == code.split(".")[-1]) if real else None,
            })
        mismatched = [o for o in out if o["match"] is False]
        return {"map": out, "mismatched": mismatched,
                "note": "mismatched 非空表示本地速查表与线上板块名对不上，需更新 SECTOR_CODE_MAP"}
    except Exception as e:
        return {"error": str(e), "map": [{"name": k, "mapped_code": v}
                                        for k, v in sorted(SECTOR_CODE_MAP.items())]}


# ------------------------------------------------------------------ 主流程
def run(scope=None, sector=None):
    out = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "as_of": time.strftime("%Y-%m-%d %H:%M"),
        "is_trading_hours": "09:30" <= time.strftime("%H:%M") <= "15:00",
        "ok": True,
    }
    if scope in (None, "indices", "all"):
        out["indices"] = {"a": [], "us_hk": []}
        try:
            a_rows, a_errors = fetch_a_indices()
            out["indices"]["a"] = a_rows
            if a_errors:
                out.setdefault("errors", {})["a_indices"] = a_errors
            if not a_rows:
                out["ok"] = False
                out.setdefault("errors", {})["a_indices_empty"] = (
                    "A 股指数全部数据源均不可用，本轮 A 股数据缺失")
        except Exception as e:
            out["ok"] = False
            out.setdefault("errors", {})["a_indices"] = str(e)
        try:
            out["indices"]["us_hk"] = fetch_us_hk()
        except Exception as e:
            out.setdefault("errors", {})["us_hk"] = str(e)

    if scope in (None, "sectors", "all"):
        try:
            out["sectors"] = fetch_sectors()
        except Exception as e:
            out.setdefault("errors", {})["sectors"] = str(e)

    if scope in (None, "turnover", "all"):
        try:
            out["turnover"] = fetch_turnover()
        except Exception as e:
            out.setdefault("errors", {})["turnover"] = str(e)
        try:
            out["turnover_yoy"] = fetch_turnover_yoy()
        except Exception as e:
            out.setdefault("errors", {})["turnover_yoy"] = str(e)
        try:
            out["intraday_same_time"] = fetch_intraday_same_time()
        except Exception as e:
            out.setdefault("errors", {})["intraday_same_time"] = str(e)

    if scope in (None, "breadth", "all"):
        try:
            out["breadth"] = fetch_breadth()
        except Exception as e:
            out.setdefault("errors", {})["breadth"] = str(e)

    if scope == "flow":
        secid = sector or SECTOR_CODE_MAP["机器人"]
        try:
            out["flow"] = fetch_sector_flow(secid)
            st = stage_stats(secid, windows=(5, 20))
            if st:
                out["flow"]["stage"] = st["windows"]
        except Exception as e:
            out.setdefault("errors", {})["flow"] = str(e)

    if scope == "history":
        secid = sector or SECTOR_CODE_MAP["机器人"]
        try:
            out["history"] = stage_stats(secid, windows=(1, 5, 20, 60))
        except Exception as e:
            out.setdefault("errors", {})["history"] = str(e)

    if scope in (None, "global", "all"):
        try:
            out["global_assets"] = fetch_global()
        except Exception as e:
            out.setdefault("errors", {})["global_assets"] = str(e)

    if scope == "map":
        try:
            out["sector_map"] = fetch_sector_map()
        except Exception as e:
            out.setdefault("errors", {})["sector_map"] = str(e)

    # 末检：任何一块数据退回缓存，都必须显式汇总，不能埋在各自 _meta 里
    stale = []

    def _scan(node, path=""):
        if isinstance(node, dict):
            m = node.get("_meta")
            if isinstance(m, dict) and m.get("stale"):
                stale.append({
                    "block": path or "root",
                    "age_seconds": m.get("age_seconds"),
                    "reason": m.get("reason"),
                })
            for k, v in node.items():
                if k != "_meta":
                    _scan(v, f"{path}.{k}" if path else k)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                _scan(v, f"{path}[{i}]")

    _scan(out)
    if stale:
        out["stale_warnings"] = stale
        out["ok"] = False

    return out


if __name__ == "__main__":
    scope = sys.argv[1] if len(sys.argv) > 1 else None
    sector = None
    if scope in ("flow", "history") and len(sys.argv) > 2:
        arg = sys.argv[2]
        sector = arg if arg.startswith(("0.", "1.", "2.", "90.")) else SECTOR_CODE_MAP.get(arg, arg)
    _res = run(scope, sector)
    for _w in _res.get("stale_warnings") or []:
        _age_h = (_w.get("age_seconds") or 0) / 3600
        print(f"⚠ 数据过期 [{_w['block']}] {_age_h:.1f} 小时未更新"
              f"（{_w.get('reason') or '原因未知'}）—— 不可当作实时值使用",
              file=sys.stderr)
    print(json.dumps(_res, ensure_ascii=False, indent=1))
