# fund 接口参考（合并版）

> 本文件由原 fund-data / fund-market / fund-news 三份 `api-reference.md` 合并而成。
> **所有调用必须经 `fundkit/` 里的脚本**（旧 `core/` 为兼容 shim），本文档只用于排查与新增数据源时查阅，
> 不允许在分析时手写 URL（见 SKILL.md「取数铁律」）。

## 目录

- 第 1 部分 · A. 基金数据（天天基金 / 东方财富）
- 第 2 部分 · B. 市场行情（东财 push2 / 腾讯 / 新浪）
- 第 3 部分 · C. 新闻宏观（美财政部 / 美联储 / 金十 / 东财快讯）

## 第 1 部分 · A. 基金数据（天天基金 / 东方财富）


> 全部为**非官方**接口。改版即可能失效 —— 所有调用已收敛在 `scripts/fund_source.py`，
> 改版时只改那一个文件，本文档不动。

---

### 端点清单

| # | 用途 | 端点 |
|---|------|------|
| 1 | 批量最新净值 | `https://fundmobapi.eastmoney.com/FundMNewApi/FundMNFInfo` |
| 2 | 历史净值序列 | `http://fund.eastmoney.com/pingzhongdata/{code}.js` |
| 3 | 基础信息（类型/区间涨幅/申购状态） | `https://fundmobapi.eastmoney.com/FundMNewApi/FundMNBasicInformation` |
| 4 | 详情（费率/经理/跟踪指数） | `https://fundmobapi.eastmoney.com/FundMNewApi/FundMNDetailInformation` |
| 5 | 规模变动 | `https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=gmbd&code={code}` |
| 6 | 持有人结构 | `https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=cyrq&code={code}` |
| 7 | 费率与限售 | `https://fundf10.eastmoney.com/jjfl_{code}.html` |
| 8 | 基金排行池 | `https://fund.eastmoney.com/data/rankhandler.aspx?op=ph&dt=kf&ft={ft}&sc={sc}&st=desc&pi={pi}&pn={pn}&dx=1&fl=0&pr=&tp=0&sh=&fff=1&fsdm=0` |
| 9 | 重仓股（季报） | `https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code={code}&topline={top}&year=&month=` |
| 10 | 行业配置（证监会口径） | `https://api.fund.eastmoney.com/f10/HYPZ/?fundCode={code}&year=` |

**9/10 的返回形态**：jjcc 是 `var apidata={content:"<table>…"}` 的 HTML 片段（取第一个季度表，
列序以表头为准）；HYPZ 是 JSON（`Data.QuarterInfos[0].HYPZInfo[]`，字段 `HYMC`/`ZJZBL`/`SZDesc`）。
两者都是**季报口径**，不是实时持仓；自动取不到时 `index_map.profile` 会显式降级。`api.fund` 端点
Referer 用 `https://fundf10.eastmoney.com/`。

**通用请求头**
```
User-Agent: Mozilla/5.0 (iPhone; CPU iPhone OS 15_0 like Mac OS X) AppleWebKit/605.1.15
Referer:    https://fund.eastmoney.com/          （F10 端点用 https://fundf10.eastmoney.com/）
```

---

### 1. 批量最新净值 `FundMNFInfo`

```
?pageIndex=1&pageSize=50&plat=Android&appType=ttjj&product=EFund
&Version=1&deviceid=1&Fcodes=123401,123402,123403
```

响应 `Datas[]`：

| 字段 | 含义 | 备注 |
|------|------|------|
| `FCODE` | 基金代码 | |
| `SHORTNAME` | 简称 | |
| `PDATE` | **净值日期** | QDII 通常比当天晚 1~2 天 |
| `NAV` | 单位净值 | ⚠️ 勿用于收益率滚动 |
| `ACCNAV` | **累计净值** | ✅ 收益率滚动用这个 |
| `NAVCHGRT` | 日涨跌幅 % | |
| `GSZ` / `GSZZL` | 盘中估值 / 估值涨幅 | ❌ 不是净值，禁止用于归因与止损 |

**一次请求可拿全部基金** → 每日监控只需 1 次调用。

---

### 2. 历史净值序列 `pingzhongdata/{code}.js`

返回 JS 变量，关键字段：

| 变量 | 含义 |
|------|------|
| `Data_netWorthTrend` | 单位净值序列 `[{x: 时间戳, y: 净值, equityReturn, unitMoney}]` |
| `Data_ACWorthTrend` | **累计净值序列** `[[时间戳, 净值], ...]` ← 历史锚点用这个 |
| `fS_name` / `fS_code` | 名称 / 代码 |
| `Data_fundSharesPositions` | 股票仓位（季频，滞后） |

> ⚠️ 平台的「近 3 年」等现成字段**不可信**（实测 016295 新华利率债E 的 3 年涨幅显示 102.52%，
> 显然是份额折算导致的脏数据）。**一律自己算。**

---

### 3. 基础信息 `FundMNBasicInformation`

关键字段：`FTYPE`（类型）、`ESTABDATE`（成立日）、`JJGS`（公司）、`SGZT`（申购状态）、
`SYL_Z/YY/3Y/6Y/1N/2N/3N/JN`（近 1 周/1 月/3 月/6 月/1 年/2 年/3 年/成立来）。

`FTYPE` 取值样例：`债券型-中短债`、`债券型-利率债`、`债券型-长债`、`债券型-混合二级`、
`债券型-混合一级`、`债券型-信用债`、`指数型-固收`。

**混合一级/二级含转债或权益，信用债有爆雷敞口 —— 防御仓一律排除。**

---

### 4. 详情 `FundMNDetailInformation`

| 字段 | 含义 |
|------|------|
| `JJGS` / `JJJL` | 公司 / 经理 |
| `MGREXP` / `TRUSTEXP` / `SALESEXP` | 管理费 / 托管费 / 销售服务费（年） |
| `INDEXNAME` / `BENCH` | 跟踪指数 / 业绩基准 |
| `RISKLEVEL` | 风险等级 |
| `ESTABDATE` / `ENDNAV` | 成立日 / 期末净资产 |

---

### 5. 规模变动 `FundArchivesDatas.aspx?type=gmbd`

响应内嵌 HTML 表格，列为：

```
日期 | 期间申购(亿份) | 期间赎回(亿份) | 期末总份额(亿份) | 期末净资产(亿元) | 净资产变动率
```

**清盘判定**
- 连续 60 个工作日 净资产 < 5,000 万元 → 触发清盘
- 发起式基金：成立满 3 年后 净资产 < 2 亿元 → 合同自动终止

**实测反例（数值为口径示例）**：

| 基金 | 成立规模 | 2026-06-30 净资产 | 季度变动 | 3年回撤 | 3年波动 |
|------|---------|------------------|---------|---------|---------|
| 123401 示例债券基金A | 15.81 亿份 | **0.03 亿元** | **-77.51%** | -1.61% | 1.17% |
| 123402 示例债券基金B | — | 42.74 亿元 | +27.34% | -0.42% | 0.43% |

规模是债基的第二生命 —— 小规模 = 被动抛售 = 净值波动放大。

---

### 6. 持有人结构 `type=cyrq`

表格首行为报告期，其后为 `机构占比 | 个人占比 | 合计`。
机构占比高的债基有**大额赎回冲击**风险。

---

### 7. 赎回费率 `jjfl_{code}.html`

「赎回费率」表，常见档位：

| 持有期 | 费率 |
|--------|------|
| < 7 天 | 1.50% |
| ≥ 7 天 | 0.00%（部分基金 7~30 天收 0.10%） |

**选品偏好：持有满 7 天赎回费为 0%**（短债/政金债指数基金基本都是）。

---

### 8. 排行池 `rankhandler.aspx`

参数：`ft`（zq=债券型 / zs=指数型）、`sc`（排序：1nzf 近1年 / qjzf 季度 / 3nzf 近3年 / 1yzf 近1月）、
`pi` 页码、`pn` 每页条数。

⚠️ 返回的**现成区间涨幅字段不可信**（同第 2 点的脏数据问题），
只用它拿「代码 + 名称」的候选池，涨幅一律自算。

---

### 九、限流实测

| 场景 | 结果 |
|------|------|
| 8~10 并发 + 0.15s 间隔拉 235 只历史序列 | **135 只失败**，需重试补齐 |
| 5 并发 + 0.2s 间隔 + 3 次指数退避重试 | 全部成功 |

**结论：并发上限 5，间隔 ≥200ms，必带重试。**

---

### 十、已知脏数据与规避

| 问题 | 规避 |
|------|------|
| 平台「近 N 年」涨幅字段失真（份额折算/大额分红） | **一律自算**，只用平台的代码与名称 |
| 单位净值 vs 累计净值尺度不一致 | 滚动计算统一用 `ACCNAV` / `Data_ACWorthTrend` |
| 某些基金 `Data_ACWorthTrend` 缺失 | 回退到 `Data_netWorthTrend`，并在结果中标注口径 |
| 节假日/周末无新净值 | 沿用上次净值并标注 `nav_stale`，不推进估计 |
| QDII 净值滞后 1~2 天 | 按基金名含 "QDII" 区分，不报「滞后告警」但仍标注净值日期 |
| 净值比值异常（>25%） | 判定数据异常，拒绝使用该比值，降级回快照值 |

## 第 2 部分 · B. 市场行情（东财 push2 / 腾讯 / 新浪）


### 一、东方财富 push2（A 股，UTF-8）

#### 1. 指数批量 — `ulist.np/get`

```
https://push2.eastmoney.com/api/qt/ulist.np/get?secids=<逗号分隔>&fields=f2,f3,f4,f12,f14&fltt=2&invt=2
```

- `secids` 格式：`市场.代码`。市场：`1`=上证、`0`=深证、`2`=中证指数。
- 字段：`f2`=最新点位、`f3`=涨跌幅(%)、`f4`=涨跌额、`f12`=代码、`f14`=名称。
- 已用 secid：上证 `1.000001`、深证成指 `0.399001`、创业板指 `0.399006`、
  科创50 `1.000688`、中证红利 `1.000922`、红利低波100 `2.930955`。

#### 2. 行业板块 — `clist/get`

```
https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=5&po=<0|1>&np=1&fltt=2&invt=2&fid=f3&fs=m:90+t:2&fields=f2,f3,f12,f14
```

- `fs=m:90+t:2` = 行业板块（`t:3` 为概念板块，暂未用）。
- `fid=f3` 按涨跌幅排序；`po=1` 降序（涨幅前列）、`po=0` 升序（跌幅前列）。
- ⚠️ **该接口对频繁请求敏感**，短时多次调用会限流（返回空 / 断连）。

#### 3. 成交额 — `stock/get`

```
https://push2.eastmoney.com/api/qt/stock/get?secid=1.000001&fields=f43,f47,f48,f57,f58,f170
```

- `f48`=成交额（元，÷1e8 得亿元）、`f43`=最新价（×100）、`f170`=涨跌幅（×100）。
- 沪市用 `1.000001`、深市近似用 `0.399001`（深证成指口径，非深市全部）。

### 二、新浪财经 hq.sinajs.cn（美股/港股，GBK，需 Referer）

```
https://hq.sinajs.cn/list=<逗号分隔>
Referer: https://finance.sina.com.cn
```

#### 美股 `gb_xxx` 字段（逗号分隔）

```
var hq_str_gb_ndx="纳斯达克100,29273.4049,1.09,2026-10-27 09:38:49,..."
```

| 下标 | 字段 | 示例 |
|------|------|------|
| 0 | 名称 | 纳斯达克100 |
| 1 | 最新价 | 29273.4049 |
| 2 | 涨跌幅(%) | 1.09 |

已用代码：纳指100 `gb_ndx`、纳指 `gb_ixic`、标普500 `gb_inx`、道琼斯 `gb_dji`、费半 `gb_sox`。

#### 港股 `rt_hkHSI` 字段

```
var hq_str_rt_hkHSI="HSI,恒生指数,23260.140,23211.811,23313.920,22983.990,23041.320,-170.490,-0.730,..."
```

| 下标 | 字段 | 示例 |
|------|------|------|
| 1 | 名称 | 恒生指数 |
| 6 | 最新价 | 23041.320 |
| 8 | 涨跌幅(%) | -0.730 |

### 三、编码与解码

- 东财接口 UTF-8，直接 `decode('utf-8')`。
- 新浪接口 GBK，须 `decode('gbk')`（或 `iconv -f gbk -t utf-8`）。

---

### 四、三个已踩过的坑（2026-10-28 实测）

#### 坑 1：ulist 接口在 secids 较多时**静默返回空 diff**

`push2.eastmoney.com/api/qt/ulist.np/get` 在一次请求超过 ~6 个 secid 时，会返回
**HTTP 200 + `data.diff` 为空数组**，不报错。

**危险之处**：如果直接 `return [...]`，脚本会输出 `"a": []` 却仍然报 `ok: true` ——
**数据缺失被伪装成正常输出**，下游解读层会以为"今天没数据"而不是"接口挂了"。

**对策**（已实现在 `fetch_a_indices()`）：
- 按 **5 个一批**分批请求
- 每批重试 3 次
- 失败的批次在 `errors` 里点名（不吞掉）
- 最终若 A 股列表为空 → 强制 `ok = false` + `a_indices_empty` 错误标记

#### 坑 2：kline 字段顺序（不是按字母序直觉）

`push2his.eastmoney.com/api/qt/stock/kline/get?fields2=f51,f52,f53,f54,f55,f56,f57,f59`
返回的每行逗号分隔字段顺序是：

| 下标 | 字段 | 说明 |
|------|------|------|
| 0 | f51 | 日期 |
| 1 | f52 | 开盘 |
| 2 | f53 | 收盘 |
| 3 | f54 | 最高 |
| 4 | f55 | 最低 |
| 5 | f56 | 成交量（手） |
| 6 | f57 | **成交额（元）** |
| 7 | f59 | 涨跌幅（%） |

**注意 f58 不在返回里**（f58 是振幅，本接口未请求），所以"涨跌幅"在**下标 7** 而不是 8。
板块指数同理（`secid=90.BK1408`）。

#### 坑 3：trends2 分时是**每分钟增量**，不是累计值

`push2his.eastmoney.com/api/qt/stock/trends2/get` 每条记录是**该分钟的成交额**，
比较"今日 vs 昨日同一时点"必须**先按分钟累加**，直接取最后一条会得到完全错误的数字
（会看到"全日成交额 2 亿"这种荒谬值）。

字段：p[0]=时间, p[5]=成交量(手), p[6]=成交额(元), p[7]=均价。

**同口径对比做法**：
```python
cum(hm) = sum(a for t, a in series if t <= hm)   # 累加，不是取值
```

#### 附：板块代码速查（东财 BK 编号，易错）

| 板块 | 正确代码 | 易混淆 |
|------|---------|--------|
| 机器人 | `90.BK1408` | |
| 半导体 | `90.BK1036` | |
| **半导体设备** | **`90.BK1326`** | ❌ BK0916 是「氮化镓」 |
| **半导体材料** | **`90.BK1325`** | |
| 模拟芯片设计 | `90.BK1330` | |
| 数字芯片设计 | `90.BK1331` | |
| 自动化设备 | `90.BK1237` | |

> BK0916 = 氮化镓、BK0910 = 专用设备 —— 名字相近但完全不同的板块，**必须用
> `clist` 接口按名称反查代码，不要凭印象写**。

#### 附：指数 secid 前缀含义

| 前缀 | 交易所/类型 | 例 |
|------|------------|-----|
| `1.` | 上交所 | `1.000001` 上证指数、`1.000688` 科创50 |
| `0.` | 深交所 | `0.399001` 深证成指、`0.399006` 创业板指 |
| `2.` | 中证指数 | `2.930955` 红利低波100 |
| `90.` | 东财板块 | `90.BK1408` 机器人 |

## 第 3 部分 · C. 新闻宏观（美财政部 / 美联储 / 金十 / 东财快讯）


> 全部为**非官方**接口（美债与美联储数据为官方）。改版即可能失效 ——
> 所有调用已收敛在 `scripts/news_source.py`，改版只改那一个文件。
> 实测日期：2026-10-27。

---

### 一、已验证可用 ✅

#### 1. 美国财政部每日国债收益率曲线

```
https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml
  ?data=daily_treasury_yield_curve&field_tdr_date_value=2026
```
（年份随 `field_tdr_date_value` 变化）

- 返回 Atom/XML，命名空间前缀 `d:`
- 字段：`d:NEW_DATE` `d:BC_3MONTH` `d:BC_1YEAR` `d:BC_2YEAR` `d:BC_5YEAR` `d:BC_10YEAR` `d:BC_30YEAR`
- 实测：2026 年 205 个交易日；2026-10-26 → 3M 4.22 / 2Y 4.68 / 10Y 5.00 / 30Y 5.31
- **价值最高的一个源**：结构化官方数据，直接驱动纳指/全球成长股估值，比"搜索美债新闻"可靠得多

#### 2. 美联储 FOMC 会议日历

```
https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
```

HTML 结构：
```html
<h4><a id="42828">2026 FOMC Meetings</a></h4>
<div class="row fomc-meeting" ">
  <div class="fomc-meeting__month ..."><strong>January</strong></div>
  <div class="fomc-meeting__date ...">27-28</div>
  ...
  <strong>Statement:</strong> ... | <strong>Press Conference</strong>
```

解析要点：
- 年份来自**前一个** `(\d{4}) FOMC Meetings` 锚点（按位置就近匹配，不能用 `find` 首次出现）
- 会议块用 `re.finditer(r'<div class="row fomc-meeting')` 迭代，保留位置
- 会议日 = 月份 + `day` 的第一段数字
- `has_statement` 区分已召开（有声明 PDF）与待召开
- 实测解析出 28 场；2026-10-27 与 2027-01-26 是当前最近的两次

#### 3. 美联储官方公告 RSS

```
https://www.federalreserve.gov/feeds/press_all.xml
```
标准 RSS 2.0，取 `<title>` + `<pubDate>`。文件带 UTF-8 BOM，解析时要处理。

#### 4. 金十数据（宏观/全球快讯）

```
https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1&max_time=&limit=60
Headers:
  Referer: https://www.jin10.com/
  x-app-id: bVBF4FyRTn5NJF5n
  x-version: 1.0.0
```

响应结构：
```jsonc
{"status":200,"data":[
  {"channel":[1,2],"important":true,"time":"...",
   "data":{"content":"正文","title":"标题","source":"...","pic":null}}
]}
```
- 宏观与全球市场解读质量高（多家投行观点）
- `important` 标记重要条目 → 排序加分
- `content` 是正文（HTML 片段，需清标签）→ 本 skill 只取 90 字摘要

#### 5. 东方财富 7x24 快讯

```
https://np-listapi.eastmoney.com/comm/web/getFastNewsList?client=web&biz=web_news_col
  &fastColumn=102&sortEnd=&pageSize=60&req_trace=1
Headers: Referer: https://kuaixun.eastmoney.com/
```

响应结构：
```jsonc
{"req_trace":"1","code":"1","data":{"sortEnd":"...","fastNewsList":[
  {"title":"...","summary":"...","showTime":"2026-10-27 23:00:59","stockList":[...],"pinglun_Num":0}
]}}
```
- `req_trace` 参数**必填**，否则报 `Required String parameter 'req_trace' is not present`
- `stockList` 带关联个股 → 命中打分时加分
- `fastColumn=102` 为全球快讯

---

### 二、实测不可用 ❌

| 源 | 状态 | 原因 |
|----|------|------|
| Google News RSS（`news.google.com/rss/search?q=...`） | 隧道阻断 | 出网被网络策略拦截 —— **这条本可做关键词定向检索，最可惜** |
| investing.com 中文 RSS | 隧道阻断 | 同上 |
| 华尔街见闻 `api.wallstreetcn.com/apiv1/content/lives` | 403 Forbidden | 需特定 header / 反爬 |
| 财联社 `nodeapi/telegraphList` | 返回 HTML 非 JSON | 路径已变更 |
| BLS 发布日程 `bls.gov/schedule/news_release/` | 403 | 拒绝非浏览器 UA |
| 新浪财经 RSS `rss.sina.com.cn/roll/finance/hot_roll.xml` | 200 但仅 2480 字节 | 条目极少，价值有限 |

> **结论：境外新闻源一律不可依赖**。可用组合 = 境内快讯（金十 + 东财）+ 美方官方数据（财政部 + 美联储）。
> 若某天需要英文独家，依赖 `fed_press` 官方 RSS + Agent 兜底 web 搜索。

---

### 三、限流与解析注意事项

| 项 | 值 |
|----|-----|
| 并发 | 快讯两个源并行，宏观三个源并行 |
| 超时 | 12~20 秒 |
| 重试 | 2 次，间隔 1 秒 |
| 编码 | 财政部 XML 为 UTF-8；FOMC HTML 带 BOM；快讯 JSON 为 UTF-8 |
| 正则 | 财政部 XML 字段顺序固定 → 用单条长正则一次匹配整行；**改版后字段顺序变了会全表失配** |

---

### 四、相关性过滤（本 skill 的核心差异化）

#### 关键词生成公式

```
keywords = 宏观词表 ∪ ⋃(持仓所属板块 → 板块关键词) ∪ {从基金名提取的实体名}
```

- 宏观词表：美联储/联储/FOMC/鲍威尔/降息/加息/CPI/非农/关税/稀土/半导体/AI/纳指/美债…
- 板块词表见 `news_source.py` 的 `SECTOR_KEYWORDS`（按 AGENTS.md 的板块分类）
- 基金名实体提取会剔除停用词（混合/指数/联接/发起/增强…），避免「指数」这类噪音关键词

#### 打分与去重

```
score = 命中关键词数 + 2×(important) + 1×(有 stockList)
排序：score 降序 → 时间降序
去重：标题 2-gram Jaccard > 0.6 视为重复，保留先出现的
截断：达到 --max 立即停止
```

#### 实测效果（2026-10-27）

```
抓取 80 → 关键词命中 17 → 返回 5
[东财] 纳斯达克综合指数涨1% 芯片半导体股票涨幅明显     命中: 半导体/纳指/美股/标普
[金十] 美股选举窗口胜率94.7%                           命中: 美联储/加息/美股
[金十] 渣打：美股与美债收益率齐升利好风险敏感型货币      命中: 收益率/美债/银行
[东财] 美股存储概念股涨幅扩大 西部数据涨超7%           命中: 存储/科技/美股
[金十] 俄罗斯外长拉夫罗夫…（欧洲地缘）                  命中: 欧洲
```
全部与持仓（半导体 / 纳指 / 全球 / 债）直接相关，没有一条噪音。
