# 取数避坑清单（实测踩过的坑）

> 每一条都是本项目实际踩过、且会重复踩的坑。新增坑请追加，不要删旧条。

---

## 1. K 线只缓存 130 条 → 年线算错（2026-11-01 已犯）

**现象**：调 `market_source.fetch_kline(secid, limit=700)` 想算 MA250，结果只返回 130 条，`MA250` 实际是 MA130。

**根因**：`fetch_kline()` 内部写死调 `_kline_em(secid, KLINE_CACHE_LEN)`，而 `KLINE_CACHE_LEN = 130`。传进去的 `limit` 参数只对腾讯备源生效。

**后果**：把「跌破年线 −32%」误算成「回调 −25%」，结论从「趋势破位」变成「正常回调」，**方向性错误**。

**正确做法**：
```python
import market_source as ms
rows = ms._kline_tx(secid, 500)   # 腾讯 qfq 日K，支持沪深指数，可取 500 日
close = [r["close"] for r in rows if r.get("close")]
ma250 = sum(close[-250:]) / 250
```
腾讯源无成交额字段（`amount_yi = None`），要成交额另走 `fetch_turnover_yoy()`。

**待修**：给 `fetch_kline` 加 `limit` 透传，或把 `KLINE_CACHE_LEN` 提到 300。

---

## 2. `_kline_em()` 返回二元组

```python
rows = ms._kline_em(secid, 400)      # ✗ TypeError: list indices must be integers
rows, src = ms._kline_em(secid, 400) # ✓
```

`_kline_tx()` 则返回裸列表。两个函数签名不一致，容易混。

---

## 3. openpyxl 存盘会丢公式缓存值

**现象**：改了 `基金名录` 一个单元格，用 openpyxl 保存后，`持仓录入` 的 VLOOKUP 列在 `data_only=True` 下读出来全是旧值或 None。

**根因**：openpyxl 保存时只写 `<f>` 公式，不写 `<v>` 缓存值。而 `fund_daily.py` 用 `data_only=True` 读，拿到的是 None 或过期缓存。

**正确做法（改含公式的 xlsx 一律照此）**：
```bash
unzip -o -q book.xlsx -d /tmp/x          # 解包
# 改 xl/sharedStrings.xml 或 xl/worksheets/sheetN.xml
# 若改了被公式引用的上游单元格，必须同时手改下游的 <v> 缓存值
cd /tmp/x && zip -q -X out.xlsx "[Content_Types].xml" && zip -q -X -r out.xlsx _rels docProps xl
```
**注意**：`[Content_Types].xml` 必须第一个打包；`docProps/custom.xml` 里存着 AIGC 标识，不要丢。

---

## 4. 基金代码必须 6 位，且 VLOOKUP 用文本匹配

**现象**：组合里的黄金品种长期显示「⚠未收录 / 板块=其他」，板块上限告警从来没触发过。

**根因**：`基金名录!A32` 存的是 7 位笔误 `1234567`，而持仓录入写的是 `123456`。VLOOKUP 用 `C&""` 转文本匹配，长度不一致直接失配。

**后果**：**不是显示问题，是纪律判定失效**——板块取不到 → 上限检查跳过。

**排查命令**：
```python
names = {str(ml.cell(r,1).value).strip() for r in range(3,200) if ml.cell(r,1).value}
bad = [r for r in range(2,ws.max_row+1)
       if ws.cell(r,3).value and str(ws.cell(r,3).value).strip() not in names]
```

---

## 5. 东财接口会限流，且限流后静默返回空

**现象**：`market_brief.py` 被 SIGTERM（exit 137）；`market_source.py turnover` 返回 `cache_stale`；`_kline_em` 返回 `[], None`。

**特征**：不报错，返回空 dict / 空列表，容易误判成「数据源无此字段」。

**处置**：
- 每日调 `clist` 类接口 ≤1 次
- 失败时降级到腾讯源（`_kline_tx`）
- 缓存命中时返回 `_meta.stale = true`，必须在输出中标「数据为缓存，时点 X」

---

## 6. 新闻涨跌幅是「概念口径」，不是「板块指数口径」

**现象**：新闻说「近 20 日涨超 15%」，机器人板块实际只有 +1.15%。

**处置**：引用任何新闻数字前必须跑
```bash
python3 news_source.py verify --max 20 --sectors 机器人,半导体
```
`conflicts` 非空标记的是**口径差异**，不是新闻错误。引用时必须同时给行情源实际数字。

---

## 7. QDII 净值滞后 1-2 天，不能当日归因

**现象**：10-30 美股 −3.46%，但 QDII 净值只更新到 10-29（反映 10-28 美股），当日归因会得出「没跌」的错误结论。

**处置**：
- 判定冻结：`nav_date < market_latest` 的 QDII 不出「无条件赎回」结论
- 可做**方向性预估**：`预估收益 = 快照收益 + 板块当日涨幅`（加法，beta≈1，**绝不用复利**）
- 明确标注「净值未含今日海外变动」

---

## 8. 复权口径混用会产生系统性偏差

**实测**：同一只基金用单位净值算 vs 用累计净值算，偏差可达数个百分点（示例 −4.55%）。

**规则**：收益率滚动**一律用 `nav_acc`（累计净值）**。

---

## 9. 黄金在本轮不是避险资产

**现象**：10-30 全球风险资产下跌同日，纽约黄金 −3.65%、白银 −6.23%，跌幅超过标普。

**机制**：油价新高（布伦特 113.5）→ 通胀预期 → 12 月加息 85% → 实际利率上行 → 压制无息资产；流动性紧张时黄金被当变现工具抛售。

**处置**：`market_source.py global` 已输出 `signals.safehaven_failure`，解读层直接引用，不要再用「避险资产上涨」的旧框架。

---

## 10. 时间口径

- 美股夏令时开盘 = 北京 21:30，冬令时 = 22:30（2026-11-01 起冬令时）
- A 股 15:00 收盘；港股 16:08 收盘
- 用户说「今天/昨天」默认北京时间；「昨天美股」需先点明绝对日期

---

## 11. 东财返回「假新鲜」数据（2026-11-04 重大事故）

**现象**：`market_source.py sectors` 输出 `_meta.source = "live"`、`stale = false`，
但内容是**前一日**的板块数据。当日实测：

| 口径 | 半导体设备涨幅 |
|---|---|
| 脚本 sectors 输出 | **−6.95%** |
| 接口带 `_` 参数 | **+14.41%** |
| 日线 90.BK1326 收盘（35033.85 vs 前收 30662.47） | **+14.26%** |

相差 21pp。若按 −6.95% 解读，会得出「半导体被资金抛弃」的完全反向结论。

**根因**：东财 `push2/api/qt/clist/get` 不带 `_=<毫秒时间戳>` 时，
CDN 边缘节点直接返回缓存副本，HTTP 200、JSON 结构完整、无任何过期标记。
`cached_fetch` 的 `stale` 只看**本地文件时间**，管不到**上游数据时间**。

**修复（已落地）**：
1. `_nocache(url)` 给所有 clist / ulist / stock 请求拼 `_=<ms>`；
2. `_assert_fresh(rows, field="f124")` 用东财自带的数据时间戳校验，
   盘中滞后 >10 分钟直接抛错，由 `cached_fetch` 标为 stale；
3. 新增 7 项回归测试（`/tmp/test_ms_fresh.py`），含「一天前快照必须被拦截」。

**通用教训**：`source=live` 只证明「这次请求成功了」，不证明「数据是当下的」。
凡是有上游时间戳的接口，都要拿时间戳验一遍，不能只验「有没有值」。

---

## 12. 成交额单源 + 静默回退旧基线

**现象**：`fetch_turnover()` 曾返回 `total_turnover_yi = 8651.71`，
看起来正常，实际是 **2026-10-28 11:00 手工预热的基线**，过期 7 天。

**根因**：只有东财一个源，限流后 `cached_fetch(allow_stale=True)`
回退到任意旧快照，只在 `_meta` 埋一句 `cache_stale`。

**修复（已落地）**：三级回退 `东财快照 → 腾讯 qt.gtimg.cn → 当日日线`，
并改 `allow_stale=False` —— 三源全失败**宁可报错，也不给旧数**。

**交叉验证**：腾讯 `sh000001 + sz399001` 的成交额字段（第 37 项，万元）
相加即两市成交额，与日线口径一致（2026-11-04：1.69 万亿 vs 日线 1.67 万亿，
差异仅来自快照时点）。

**注意**：腾讯的 `sz399001` 成交额是**深市整体**，不是「深证成指成分股」；
东财 `f48` 对 `0.399001` 也是深市口径。两者可直接相加，不要再打折。
