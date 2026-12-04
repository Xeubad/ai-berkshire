#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
news_source — 基金相关「新闻 / 宏观事件」确定性层

目的：把「限量 web 搜索」从 prompt 里的软约束，变成脚本里的硬机制。
      脚本负责抓取 → 按持仓相关性过滤 → 去重 → 硬性截断 → 只输出标题+摘要。
      解读层（Agent）只负责解读脚本的产出，不再自己翻新闻。

三类产出：
  1. macro  宏观确定性数据：美债收益率曲线、FOMC 日历、美联储公告
  2. flash  快讯流：东方财富 7x24 + 金十数据，按关键词相关性过滤
  3. keys   持仓相关性关键词（从记录本快照自动生成）

CLI:
    python3 news_source.py macro                # 宏观数据
    python3 news_source.py flash --max 8         # 持仓相关快讯（硬上限）
    python3 news_source.py keys                  # 生成的关键词
    python3 news_source.py all --max 8           # 全部
"""

import argparse
import datetime
import html
import json
import os
import re
import ssl
import sys
import time
import urllib.request
import zipfile
from xml.etree import ElementTree as ET

from . import paths

LEDGER = str(paths.holdings_path())
SS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
EPOCH = datetime.datetime(1899, 12, 30)

_ctx = ssl.create_default_context()

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120 Safari/537.36")

# ---------------------------------------------------------------- 源定义
SRC = {
    "em_fast": {
        "url": "https://np-listapi.eastmoney.com/comm/web/getFastNewsList?client=web"
               "&biz=web_news_col&fastColumn=102&sortEnd=&pageSize=60&req_trace=1",
        "headers": {"Referer": "https://kuaixun.eastmoney.com/"},
    },
    "jin10": {
        "url": "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1&max_time=&limit=60",
        "headers": {"Referer": "https://www.jin10.com/",
                    "x-app-id": "bVBF4FyRTn5NJF5n", "x-version": "1.0.0"},
    },
    "fed_press": {
        "url": "https://www.federalreserve.gov/feeds/press_all.xml",
        "headers": {},
    },
    "treasury_yield": {
        "url": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"
               "/pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value=2026",
        "headers": {},
    },
    "fomc_calendar": {
        "url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
        "headers": {},
    },
}

# ---------------------------------------------------------------- 关键词库
# 宏观（对全组合普遍相关）
MACRO_KEYWORDS = [
    "美联储", "联储", "FOMC", "鲍威尔", "降息", "加息", "利率", "议息",
    "CPI", "PPI", "非农", "失业率", "GDP", "PMI", "社融", "LPR", "降准",
    "关税", "制裁", "地缘", "战争", "汇率", "人民币", "美元", "美债", "国债",
    "特朗普", "白宫", "国务院", "央行", "财政部", "政策", "刺激", "流动性",
    "AI", "人工智能", "算力", "英伟达", "半导体", "芯片", "光刻", "存储",
    "稀土", "黄金", "原油", "OPEC",
]

# 板块 → 关键词（按 AGENTS.md 板块分类）
SECTOR_KEYWORDS = {
    "科技成长": ["半导体", "芯片", "晶圆", "光刻", "存储", "算力", "AI", "人工智能",
                 "科技", "创新药", "新能源", "光伏", "锂电", "军工", "科创", "创业板",
                 "设备", "材料", "机器人", "英伟达", "台积电", "中芯", "寒武纪"],
    "全球海外": ["纳斯达克", "纳指", "标普", "道琼斯", "费城半导体", "美股", "日经",
                 "恒生", "港股", "亚太", "新兴市场", "越南", "印度", "巴西", "加息",
                 "降息", "美元", "美债", "欧洲", "德国", "法国"],
    "宽基指数": ["沪深300", "中证800", "A500", "上证", "深证", "创业板", "科创50",
                 "中证红利", "宽基", "ETF", "指数"],
    "红利防御": ["红利", "高股息", "低波", "银行", "保险", "煤炭", "电力", "水务",
                 "运营商", "央企", "分红", "股息率"],
    "债券": ["国债", "政金债", "利率债", "短债", "纯债", "信用债", "债券", "收益率",
             "降息", "央行", "流动性"],
    "主动混合": ["基金", "基金经理", "调仓", "任职", "规模", "限购", "清盘", "净值"],
    "黄金": ["黄金", "金价", "COMEX"],
}

# 停用词（从基金名提取关键词时剔除，避免"混合""指数"这类噪音）
STOPWORDS = {"混合", "指数", "基金", "股票", "债券", "联接", "发起", "股票型",
             "增强", "灵活配置", "主题", "优选", "精选", "成长", "价值", "行业",
             "中短债", "纯债", "政金债", "国开债", "低波", "红利", "多指", "全指"}


def http_get(url, headers=None, timeout=15, retry=2):
    hd = {"User-Agent": UA}
    hd.update(headers or {})
    last = None
    for i in range(retry):
        try:
            req = urllib.request.Request(url, headers=hd)
            with urllib.request.urlopen(req, context=_ctx, timeout=timeout) as r:
                return r.read().decode("utf-8", errors="replace")
        except Exception as e:
            last = e
            if i < retry - 1:
                time.sleep(1.0)
    raise last


def clean(t, limit=90):
    if not t:
        return ""
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t).replace("\n", " ").strip()
    t = re.sub(r"\s+", " ", t)
    return t[:limit] + ("…" if len(t) > limit else "")


# ================================================================ 持仓关键词
def read_holdings(path=LEDGER):
    """读记录本最新快照 → [{code,name,sector,acct}]"""
    with zipfile.ZipFile(path) as z:
        try:
            ssr = ET.fromstring(z.read("xl/sharedStrings.xml"))
            shared = ["".join(t.text or "" for t in si.iter(SS + "t")) for si in ssr]
        except KeyError:
            shared = []
        root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        rows = {}
        for c in root.iter(SS + "c"):
            ref = c.get("r")
            if not ref:
                continue
            m = re.match(r"([A-Z]+)(\d+)", ref)
            col, rw = m.group(1), int(m.group(2))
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
            rows.setdefault(rw, {})[col] = val

    latest, items = None, []
    for rw, d in rows.items():
        if rw < 2 or not d.get("C"):
            continue
        try:
            date = (EPOCH + datetime.timedelta(days=int(float(d.get("A"))))).strftime("%Y-%m-%d")
        except Exception:
            continue
        if latest is None or date > latest:
            latest, items = date, []
        if date == latest:
            code = str(d.get("C")).strip()
            if code.endswith(".0"):
                code = code[:-2]
            items.append({"code": code, "name": d.get("D") or "",
                          "sector": d.get("J") or "", "acct": d.get("B") or ""})
    return latest, items


def build_keywords(extra_sectors=None):
    """从持仓自动生成相关性关键词（持仓驱动，不是全市场）

    extra_sectors: 额外关注的板块名列表（如今日盘面热点）。
      动机（2026-10-28）：持仓外的热点（如「机器人」）当天可能正是操作相关信号 ——
      但持仓驱动的关键词表完全抓不到它。加这个参数后，
      热点板块的关键词会被并入，相关快讯就能被抓到。
    """
    date, holdings = read_holdings()
    kws = set(MACRO_KEYWORDS)
    for h in holdings:
        for k in SECTOR_KEYWORDS.get(h["sector"], []):
            kws.add(k)
        # 从基金名提取实体（去掉通用后缀）
        name = h["name"]
        for suffix in ["混合型证券投资基金", "证券投资基金", "交易型开放式指数证券投资基金",
                       "联接型证券投资基金", "发起式证券投资基金", "股票型证券投资基金",
                       "债券型证券投资基金", "混合型证券投资基金"]:
            name = name.replace(suffix, "")
        for token in re.split(r"[\s（）()A-Za-z0-9\-·]+", name):
            token = token.strip()
            if len(token) >= 2 and token not in STOPWORDS and not token.isdigit():
                kws.add(token)

    extra_added = []
    for sec in (extra_sectors or []):
        for k in SECTOR_KEYWORDS.get(sec, []):
            if k not in kws:
                kws.add(k)
                extra_added.append(k)
        if sec and len(sec) >= 2 and sec not in STOPWORDS:
            kws.add(sec)
            extra_added.append(sec)

    return {
        "snapshot_date": date,
        "n_holdings": len(holdings),
        "keywords": sorted(kws),
        "sector_map": sorted({h["sector"] for h in holdings}),
        "extra_sectors": list(extra_sectors or []),
        "extra_keywords_added": sorted(set(extra_added)),
        "holdings": holdings,
    }


# ================================================================ 宏观
def fetch_treasury_yield():
    """美债收益率曲线：最新值 + 近 5 个交易日变化（驱动纳指/全球资产）"""
    try:
        x = http_get(SRC["treasury_yield"]["url"], SRC["treasury_yield"]["headers"], timeout=20)
    except Exception as e:
        return {"error": str(e)}
    rows = re.findall(
        r'<d:NEW_DATE[^>]*>(.*?)</d:NEW_DATE>.*?'
        r'<d:BC_3MONTH[^>]*>(.*?)</d:BC_3MONTH>.*?'
        r'<d:BC_1YEAR[^>]*>(.*?)</d:BC_1YEAR>.*?'
        r'<d:BC_2YEAR[^>]*>(.*?)</d:BC_2YEAR>.*?'
        r'<d:BC_5YEAR[^>]*>(.*?)</d:BC_5YEAR>.*?'
        r'<d:BC_10YEAR[^>]*>(.*?)</d:BC_10YEAR>.*?'
        r'<d:BC_30YEAR[^>]*>(.*?)</d:BC_30YEAR>', x, re.S)

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    out = []
    for r in rows:
        d = r[0][:10]
        out.append({"date": d, "y3m": num(r[1]), "y1y": num(r[2]), "y2y": num(r[3]),
                    "y5y": num(r[4]), "y10y": num(r[5]), "y30y": num(r[6])})
    if not out:
        return {"error": "解析失败"}
    latest = out[-1]
    prev = out[-6] if len(out) >= 6 else out[0]
    chg = {}
    for k in ("y2y", "y10y", "y30y"):
        if latest[k] is not None and prev[k] is not None:
            chg[k] = round(latest[k] - prev[k], 3)
    return {
        "latest": latest,
        "chg_vs_5d_ago_pp": chg,
        "spread_10y_2y_pp": round(latest["y10y"] - latest["y2y"], 3)
                           if latest["y10y"] and latest["y2y"] else None,
        "n_observations": len(out),
        "recent": out[-5:],
    }


def fetch_fomc_calendar():
    """FOMC 会议日程：解析出各年会议月日，并排出未来 120 天内的会议"""
    try:
        h = http_get(SRC["fomc_calendar"]["url"], SRC["fomc_calendar"]["headers"], timeout=20)
    except Exception as e:
        return {"error": str(e)}

    # 年份锚点位置：<a id="...">2026 FOMC Meetings</a>
    year_marks = [(m.start(), int(m.group(1)))
                  for m in re.finditer(r'(\d{4})\s*FOMC Meetings', h)]

    meetings = []
    for m in re.finditer(r'<div class="row fomc-meeting', h):
        start = m.start()
        # 往前找最近的年份锚点
        year = None
        for pos, y in year_marks:
            if pos < start:
                year = y
            else:
                break
        end = h.find('<div class="row fomc-meeting', start + 10)
        block = h[start:end if end > 0 else start + 4000]
        ym = re.search(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>', block)
        dd = re.search(r'fomc-meeting__date[^>]*>\s*([0-9\-–/\s]+?)\s*</div>', block)
        if not (ym and dd or year is None):
            continue
        if not (ym and dd):
            continue
        meetings.append({
            "year": year,
            "month": ym.group(1).strip(),
            "day": dd.group(1).strip(),
            "has_statement": "Statement:" in block,
            "has_presser": "Press Conference" in block,
        })

    today = datetime.date.today()
    for m in meetings:
        if not m["year"]:
            continue
        try:
            mon = datetime.datetime.strptime(m["month"], "%B").month
            days = [int(x) for x in re.split(r"[-–]", m["day"]) if x.strip().isdigit()]
        except Exception:
            continue
        if not days:
            continue
        # 会议是跨日区间（如 10 月 27-28 日）：
        #   起始日 = 首日；结束日 = 末日。
        #   判定"距今天数"必须用结束日 —— 否则正在进行的会议（今天就是末日）
        #   会被算成负数而误判为"已过会议"而漏掉。
        try:
            start_d = datetime.date(m["year"], mon, days[0])
            end_d = datetime.date(m["year"], mon, days[-1])
        except Exception:
            continue
        m["start_date"] = start_d.isoformat()
        m["end_date"] = end_d.isoformat()
        m["date"] = end_d.isoformat()          # 排序与展示用结束日
        m["days_ahead"] = (end_d - today).days  # 距今天数用结束日
        if start_d <= today <= end_d:
            m["status"] = "进行中"
        elif end_d < today:
            m["status"] = "已结束"
        else:
            m["status"] = "未开始"
    meetings.sort(key=lambda x: x.get("date", ""))
    upcoming = [m for m in meetings if -3 <= m.get("days_ahead", -9999) <= 120]
    # 进行中的会议永远置顶（决议公布窗口，最需要预警）
    upcoming.sort(key=lambda x: (0 if x.get("status") == "进行中" else 1, x.get("date", "")))
    return {"next_meetings": upcoming[:5], "total_parsed": len(meetings),
            "all": meetings[-12:]}


def fetch_fed_press(max_items=5):
    """美联储官方公告 RSS（标题+日期）"""
    try:
        x = http_get(SRC["fed_press"]["url"], SRC["fed_press"]["headers"], timeout=20)
    except Exception as e:
        return {"error": str(e)}
    items = []
    for m in re.finditer(r"<item>(.*?)</item>", x, re.S):
        b = m.group(1)
        t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", b, re.S)
        d = re.search(r"<pubDate>(.*?)</pubDate>", b, re.S)
        if t:
            items.append({"title": clean(t.group(1), 120),
                          "date": clean(d.group(1), 40) if d else ""})
    return items[:max_items]


def macro():
    return {
        "treasury_yield": fetch_treasury_yield(),
        "fomc_calendar": fetch_fomc_calendar(),
        "fed_press": fetch_fed_press(),
    }


# ================================================================ 快讯
def fetch_em_fast():
    try:
        d = json.loads(http_get(SRC["em_fast"]["url"], SRC["em_fast"]["headers"], timeout=15))
        lst = (d.get("data") or {}).get("fastNewsList") or []
    except Exception as e:
        return []
    out = []
    for it in lst:
        out.append({
            "title": clean(it.get("title"), 90),
            "summary": clean(it.get("summary"), 90),
            "time": it.get("showTime", ""),
            "source": "东方财富7x24",
            "stocks": it.get("stockList") or [],
        })
    return out


def fetch_jin10():
    try:
        d = json.loads(http_get(SRC["jin10"]["url"], SRC["jin10"]["headers"], timeout=15))
    except Exception as e:
        return []
    out = []
    for it in d.get("data") or []:
        dd = it.get("data") or {}
        title = clean(dd.get("title"), 90)
        body = clean(dd.get("content"), 90)
        out.append({
            "title": title or body,
            "summary": body if title else "",
            "time": it.get("time") or "",
            "important": bool(it.get("important")),
            "source": "金十数据",
            "stocks": [],
        })
    return out


def _norm_title(s):
    return re.sub(r"[^\w一-鿿]+", "", (s or "").lower())


def _similar(a, b):
    """2-gram Jaccard 近似去重"""
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ga = {na[i:i + 2] for i in range(len(na) - 1)}
    gb = {nb[i:i + 2] for i in range(len(nb) - 1)}
    if not ga or not gb:
        return False
    return len(ga & gb) / len(ga | gb) > 0.6


def flash(max_items=8, hours=36, keywords=None):
    """按关键词相关性过滤 + 去重 + 硬截断"""
    if keywords is None:
        keywords = build_keywords()["keywords"]
    pool = fetch_em_fast() + fetch_jin10()

    cutoff = datetime.datetime.now() - datetime.timedelta(hours=hours)
    scored = []
    for it in pool:
        text = f"{it['title']} {it['summary']}"
        hit = [k for k in keywords if k in text]
        if not hit:
            continue
        ts = _parse_time(it.get("time"))
        if ts and ts < cutoff:
            continue
        score = len(hit) + (2 if it.get("important") else 0) + (1 if it.get("stocks") else 0)
        scored.append({**it, "hit": hit[:5], "score": score, "ts": ts.isoformat() if ts else ""})

    scored.sort(key=lambda x: (-x["score"], x.get("ts") or ""))

    out, kept_titles = [], []
    for it in scored:
        if any(_similar(it["title"], k) for k in kept_titles):
            continue
        kept_titles.append(it["title"])
        out.append(it)
        if len(out) >= max_items:     # ← 硬限量在脚本层
            break

    return {
        "fetched": len(pool),
        "matched": len(scored),
        "returned": len(out),
        "limit": max_items,
        "window_hours": hours,
        "items": out,
    }


# ================================================================ 数字表述复核
#
# 动机（2026-10-28 实测踩坑）：
#   新闻标题说「近20日涨超15%，物理AI缘何走强？」，
#   但行情源里机器人板块近 20 日只有 +1.15%，中证机器人甚至是 -3.93%。
#   原因：新闻说的「物理AI」是**概念口径**，与板块指数口径不同。
#   如果不标注，解读层会把两个数混用 → 得出「机器人已涨 15%，还能追」的错误结论。
#
# 本模块做两件事：
#   ① 从快讯文本里抽出「涨跌幅 + 时间窗口」的表述
#   ② 与行情源的实际数字比对，冲突时打 conflict 标记

_NUM_CLAIM_RE = re.compile(
    r"(?P<pct>-?\d+(?:\.\d+)?)\s*%"
    r"(?P<after>[^，。；！]{0,18})"
)

# 时间窗口词 → 窗口天数
_WINDOW_WORDS = [
    ("今日", 1), ("今天", 1), ("当日", 1), ("日内", 1),
    ("本周", 5), ("上周", 5), ("近5日", 5), ("5日", 5),
    ("近一周", 5), ("一周", 5),
    ("近10日", 10), ("10日", 10),
    ("近20日", 20), ("20日", 20), ("近一个月", 20), ("近1月", 20),
    ("近60日", 60), ("60日", 60), ("近三个月", 60),
    ("今年", 120), ("年初", 120), ("年内", 120),
]


def extract_numeric_claims(text):
    """从文本里抽出「涨跌幅 + 时间窗口」表述。

    时间窗口词可能在数字**前**（"近20日涨超15%"）也可能在**后**（"今日涨3%"），
    两个方向都要找 —— 只看后置会漏掉大量「近N日」表述。
    """
    claims = []
    text = text or ""
    for m in _NUM_CLAIM_RE.finditer(text):
        pct = float(m.group("pct"))
        after = m.group("after") or ""
        # 后置上下文
        window = None
        for word, days in _WINDOW_WORDS:
            if word in after:
                window = days
                break
        # 前置上下文（数字前 12 字）
        if window is None:
            before = text[max(0, m.start() - 12):m.start()]
            for word, days in _WINDOW_WORDS:
                if word in before:
                    window = days
                    break
        claims.append({
            "pct": pct,
            "context": after.strip(),
            "before_context": before.strip() if window is None else "",
            "window_days": window,
            "raw": m.group(0),
            "pos": m.start(),          # 数字在文本中的位置（用于就近归因）
        })
    return claims


def _sector_for_claim(text, holdings, snapshot=None, claim_pos=None):
    """判断这条表述说的是哪个板块/指数。

    ⚠ 归因必须**按位置就近**，不能按"整句里出现了哪个板块名"。

    实测踩坑（2026-10-28）：标题「创业板指涨3% 全市场超4000只个股上涨 机器人产业链爆发」
    整句里有"机器人"，按关键词匹配会把它归到机器人板块，
    于是「3%」被拿去和机器人板块的 +5.80% 比 → 报假冲突。
    实际上这 3% 说的是**创业板指**。

    规则：优先取**紧邻数字**的标的（数字前 12 字 / 后 12 字内），
    只有找不到邻近标的时，才退回整句匹配。

    返回值必须是能在行情快照里查到的具体板块名（如「机器人」「半导体设备」），
    而不是持仓分类标签（如「科技成长」）—— 后者在行情源里没有对应数据。
    """
    snapshot = snapshot or {}
    known = _known_sector_names()
    held = {h.get("sector") for h in holdings}

    def _hits_in(segment):
        out = []
        for sec in known:
            if sec in segment:
                out.append(sec)
        # 持仓板块名（如"科技成长"）也认，但排在具体板块名之后
        for sec in held:
            if sec and sec in segment and sec not in out:
                out.append(sec)
        return out

    # ① 就近匹配：取**距离数字最近**的标的
    #
    # ⚠ 窗口收紧到 8 字是刻意的取舍：
    #   窗口 15 字时，「创业板指涨3% 全市场超4000只个股上涨 机器人产业链爆发」
    #   里的「机器人产业链」会抢走「3%」的归属 → 假冲突。
    #   宁可漏判（标 unverified）也不可错判（标 conflict 会误导决策）。
    #
    # 另排除**复合词**：板块名后接「产业链/概念/板块/产业/主题/ETF/指数」时，
    # 它说的是泛概念而非该板块指数 —— 「机器人产业链」≠ 机器人板块指数。
    if claim_pos is not None:
        candidates = []
        for sec in known:
            for m in re.finditer(re.escape(sec), text):
                dist = abs(m.start() - claim_pos)
                if dist > 8:
                    continue
                tail = text[m.end():m.end() + 4]
                if re.match(r"(产业链|概念|板块|产业|主题|ETF|指数)", tail):
                    continue          # 复合词，不是板块指数本身
                candidates.append((dist, -len(sec), sec))
        if candidates:
            candidates.sort()
            best = candidates[0]
            same_dist = [c for c in candidates if c[0] == best[0]]
            return max(same_dist, key=lambda c: c[1])[2], None

    # ② 持仓基金名
    for h in holdings:
        name = h.get("name") or ""
        short = re.sub(r"(指数|ETF|联接|混合|发起|联接型|证券投资基金).*", "", name)
        if short and len(short) >= 3 and short in text:
            return h.get("sector"), h.get("name")

    # ③ 整句匹配（具体板块名优先）
    allhits = _hits_in(text)
    if allhits:
        return max(allhits, key=len), None

    return None, None


def _known_sector_names():
    """已知的板块/指数名集合 = 持仓板块名 ∪ market_source 板块清单 ∪ 核心指数名。

    持仓外的热点板块（如「机器人」）也要能被定位到 ——
    它当天的涨跌表述同样需要复核。
    核心指数名必须在内：「创业板指涨3%」这种表述只有加进来才能正确归因。
    """
    names = set(SECTOR_KEYWORDS.keys())
    names.update({"上证指数", "深证成指", "创业板指", "科创50",
                  "中证红利", "红利低波100", "沪深300", "北证50"})
    try:
        from . import market_source as ms
        names.update(ms.SECTOR_CODE_MAP.keys())
        names.update(n for _, n, _, _ in ms.A_INDICES)
    except Exception:
        pass
    return names


def _is_single_stock_claim(text, claim):
    """判断这个百分比是不是**个股**涨幅（而非指数/板块涨幅）。

    个股涨幅与板块指数涨幅口径不同，比了必然出假冲突。
    识别方式：数字**前面紧邻**的是个股名（"宇树科技涨超12%"、"绿的谐波涨8.55%"）
    而不是指数/板块名（"机器人ETF涨超4%"、"机器人板块涨5%"）。
    """
    pos = claim.get("pos")
    if pos is None:
        return False
    before = text[max(0, pos - 14):pos]
    # 数字前 14 字里若出现「涨/跌/上涨/下跌」且其前面跟着一个非板块名的中文词组 → 个股
    m = re.search(r"([\u4e00-\u9fa5A-Za-z0-9\*]{2,10})(?:涨|跌|上涨|下跌|涨幅|跌幅|走高|走低|飙升|大涨|大跌)", before)
    if not m:
        return False
    subject = m.group(1)
    # 主体若是指数/板块/ETF/概念，则不是个股
    if re.search(r"(指数|板块|ETF|联接|概念|产业|主题|市场|全市场|两市|沪市|深市)$", subject):
        return False
    # 「创业板指」「机器人ETF」这类含指/ETF 的也不是个股
    if re.search(r"(指|ETF)$", subject):
        return False
    return True


def verify_numeric_claims(items, market_snapshot=None):
    """把快讯里的数字表述与行情源交叉验证。

    market_snapshot: {板块名: {"today": x, "5d": y, "20d": z}} —— 来自 fund-market
    返回冲突列表 + 未能验证的列表。

    ⚠ 无显式时间窗口词的百分比（如"涨1.8%"）默认按**当日**处理 ——
    财经快讯的默认语境就是当日行情。
    """
    if not market_snapshot:
        return {"verified": 0, "conflicts": [], "unverified": [],
                "note": "未提供行情快照，仅做抽取不做验证"}

    holdings = build_keywords()["holdings"]
    conflicts, unverified, verified = [], [], 0

    for it in items:
        # title 与 summary **分开归因** —— 拼接后再算位置会让 summary 里的板块名
        # 抢走 title 里数字的归属（实测：「创业板指涨3%」+summary 含"机器人" → 误归）
        for field in ("title", "summary"):
            text = it.get(field) or ""
            if not text:
                continue
            claims = extract_numeric_claims(text)
            if not claims:
                continue
            for c in claims:
                sector, fund_name = _sector_for_claim(text, holdings, market_snapshot,
                                                      c.get("pos"))
                w = c["window_days"] or 1     # 默认当日
                if not sector:
                    unverified.append({"item": it.get("title", "")[:60], "claim": c["raw"],
                                       "reason": "无法定位板块"})
                    continue
                # 个股级表述（"宇树科技涨超12%"）不能与板块指数比 —— 口径不同，
                # 比了必然出假冲突。这类直接跳过，不计入验证。
                if _is_single_stock_claim(text, c):
                    unverified.append({"item": it.get("title", "")[:60], "claim": c["raw"],
                                       "sector": sector, "reason": "个股级表述，不与板块指数比较"})
                    continue
                ref = (market_snapshot.get(sector) or {})
                key = {1: "today", 5: "5d", 10: "10d", 20: "20d", 60: "60d", 120: "120d"}.get(w)
                actual = ref.get(key) if key else None
                if actual is None:
                    unverified.append({"item": it.get("title", "")[:60], "claim": c["raw"],
                                       "sector": sector, "reason": f"行情源无 {key} 数据"})
                    continue
                tol = max(2.0, abs(actual) * 0.25)
                if abs(c["pct"] - actual) <= tol:
                    verified += 1
                else:
                    conflicts.append({
                        "item": it.get("title", "")[:70],
                        "field": field,
                        "claim": c["raw"], "claimed_pct": c["pct"], "window_days": w,
                        "sector": sector, "actual_pct": actual,
                        "diff_pp": round(c["pct"] - actual, 2),
                        "fund": fund_name,
                        "note": "口径可能不同（概念 vs 板块指数 / 个股 vs 板块），引用时必须标注",
                    })
    return {"verified": verified, "conflicts": conflicts, "unverified": unverified,
            "note": "冲突项不代表新闻错误，可能是口径不同；解读层必须标注口径差异"}


def _parse_time(s):
    if not s:
        return None
    s = str(s).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.datetime.strptime(s[:len(datetime.datetime.now().strftime(fmt))], fmt)
        except Exception:
            continue
    return None


# ================================================================ CLI
def main():
    ap = argparse.ArgumentParser(description="news-source 新闻/宏观确定性层")
    ap.add_argument("action", choices=["macro", "flash", "keys", "all", "verify"])
    ap.add_argument("--max", type=int, default=8, help="快讯硬上限（默认 8）")
    ap.add_argument("--hours", type=int, default=36, help="时间窗（默认 36 小时）")
    ap.add_argument("--sectors", default="", help="额外关注板块（逗号分隔），并入关键词")
    ap.add_argument("--indent", type=int, default=1)
    args = ap.parse_args()

    extra = [s.strip() for s in args.sectors.split(",") if s.strip()]

    if args.action == "keys":
        out = build_keywords(extra)
    elif args.action == "macro":
        out = macro()
    elif args.action == "flash":
        k = build_keywords(extra)
        out = flash(max_items=args.max, hours=args.hours, keywords=k["keywords"])
        out["keywords_info"] = {kk: k[kk] for kk in
                                ("snapshot_date", "n_holdings", "extra_sectors",
                                 "extra_keywords_added")}
    elif args.action == "verify":
        # 数字表述复核：抓快讯 → 与行情源比对
        k = build_keywords(extra)
        fl = flash(max_items=max(args.max, 20), hours=args.hours, keywords=k["keywords"])
        snap = _market_snapshot()
        out = {"flash": {kk: fl[kk] for kk in ("fetched", "matched", "returned")},
               "verify": verify_numeric_claims(fl["items"], snap),
               "market_snapshot": snap}
    else:
        k = build_keywords(extra)
        out = {"keywords": k, "macro": macro(),
               "flash": flash(args.max, args.hours, k["keywords"])}

    print(json.dumps(out, ensure_ascii=False, indent=args.indent))


def _market_snapshot():
    """取行情快照用于数字复核（板块名 → {today/5d/20d}）。

    走 fund-market skill 层，不手写 URL。取不到就返回 None（复核降级为纯抽取）。
    """
    try:
        from . import market_source as ms
        idx = ms.run("indices")
        rows = idx.get("indices", {}).get("a", [])
        snap = {}
        for x in rows:
            st = x.get("stage") or {}
            snap[x["name"]] = {
                "today": x.get("chg_pct"),
                "5d": (st.get("5d") or {}).get("cum_pct"),
                "20d": (st.get("20d") or {}).get("cum_pct"),
            }
        # 补板块（降级到备源时指数列表可能缺板块）
        for name, secid in ms.SECTOR_CODE_MAP.items():
            if name in snap and snap[name].get("today") is not None:
                continue
            try:
                s = ms.stage_stats(secid, windows=(5, 20))
                if s:
                    snap[name] = {
                        "today": s.get("today_pct"),
                        "5d": ((s.get("windows") or {}).get("5d") or {}).get("cum_pct"),
                        "20d": ((s.get("windows") or {}).get("20d") or {}).get("cum_pct"),
                    }
            except Exception:
                pass
        return snap
    except Exception:
        return None


if __name__ == "__main__":
    main()
