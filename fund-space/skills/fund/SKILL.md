---
name: fund
description: 用于 fund-space 个人基金管理。当用户问今天怎么操作、该买卖多少、持仓风险与收益、是否补仓止损、基金筛选比较、市场对持仓的影响或投资复盘时使用。支持 A/B 独立账户及支付宝场外基金建议。
version: 3.2.0
metadata:
  hermes:
    tags: [基金, 持仓, 双账户, 买卖建议, 风险预算, 复盘, fund]
---

# fund — 个人基金管理与操作建议

目的：把真实持仓、有效数据和用户已确认的策略，变成**分账户、有金额、有依据、能跟踪的建议**。用户自己在支付宝执行。

## 先定位，再选最短路径

以本 `SKILL.md` 的真实目录为 `skill_dir`；软链挂载时先解析真实路径。项目根是 `skill_dir/../..`。
下列 `<skill_dir>` 是路径占位符，调用工具时替换成绝对路径，不依赖终端当前目录。

唯一执行口径：项目根 `01-投资规划/策略.json`。只读持仓：`02-持仓数据/基金持仓记录本.xlsx` 最新快照。先看 `03-分析与复盘/thesis-ledger.json` 的上期判断和执行记录，再形成新建议。

| 用户要解决的问题 | 首选命令 | 对话产出 |
|---|---|---|
| 今天怎么操作、是否该卖、补多少 | `python3 <skill_dir>/fund.py brief --json`；需要金额级风控再跑 `risk --json` | A/B 各自操作表、理由、禁止项、下一触发条件 |
| 哪只接近止损 | `python3 <skill_dir>/fund.py watch` | 分账户距离、净值日、冻结原因；黄金豁免 |
| 配置还差多少钱 | `python3 <skill_dir>/fund.py how` | 配置差额；不能直接把欠配当买单 |
| 风险太高、要减多少、能否止盈 | `python3 <skill_dir>/fund.py risk --json` | 风险覆盖情况、待复核调整方案、每只一条 |
| 市场怎么样、能否入场 | `python3 <skill_dir>/fund.py scan --flow 半导体`；按需 `entry` / `why --theme 半导体` | 八维表、观察/不可入/可分批的证据与缺口 |
| 新买哪只、同类比较 | `python3 <skill_dir>/fund.py pick --type 债券 --top 15` 或 `pick --theme 半导体 --top 10` | ≥3 候选 + 在持同类同口径对比，再给单一结论 |
| 数据异常、数字打架 | `python3 <skill_dir>/fund.py check --json` | 缺失、陈旧、口径冲突、净值双源互验（ok/warn/freeze）及受影响的判断 |
| 每日一页报告 / 定时跑 | `python3 <skill_dir>/fund.py daily --no-news --save`；cron 示例见 [daily-automation.md](references/daily-automation.md) | 合并 check+brief 的一页式 Markdown；退出码 0/1 可接告警；真实取数时附最近一月归因摘要 |
| 这月谁赚谁亏、贡献/拖累榜 | `python3 <skill_dir>/fund.py attribution --month 2026-11`（或 `--start/--end` 指定快照区间） | 按快照成本反推的估算贡献榜、新增/清仓单列、口径说明；`--json` 供报告模板引用 |
| 基金底层拿了什么 | `python3 <skill_dir>/fund.py map --codes <代码> --profile --json` | 跟踪指数、前十大重仓、行业分布（季报口径，取不到显式降级） |

`brief` 内先跑时间门。其他分析入口先运行 `python3 <skill_dir>/fund.py clock`；按北京时刻和对应市场交易日解读净值/行情。`risk --quick` 只省略规模和同指数检查，仍会联网。空命令显示帮助；不要假定它会跑日报。

只问市场风向时，先给带时间和来源的行情解读及观察条件。只有用户明确要求今天买卖时，才进入分账户操作流程。只问国际市场时，优先读海外指数与全球资产，按各市场交易时段解读，详见[工作流](references/decision-workflow.md#8-市场风向与场外波段试验)。

## 每次建议的五步闭环

1. **对账**：核对快照日期、台账 `pending_actions` 的实际状态。已执行的不重复建议；待确认/赎回未到账不能作为可用现金。用户未提供成交信息时，写“待核对”，不自行记成完成。
2. **取数**：一次 `brief --json` 复用同一结果；只有缺少风险金额/选品证据时追加对应命令。基金数据只能经 `fundkit/fund_source.py`，行情经 `fundkit/market_source.py`；新闻经 `fundkit/news_source.py`（旧 `core/` 路径保留为兼容 shim）。禁止另写 URL 接口。
3. **过门槛**：先判净值与锚点有效性、账户守卫和配置上限，再评估止损/止盈/调仓/新增。缺数据即冻结受影响动作；不要拿市场故事推翻配置纪律。
4. **收敛**：每账户、每基金至多一条净动作。`brief` 的止损与 `risk` 的方案不得相加；先处理确认的止损，再复核风控、止盈、现金部署与归并。相反信号明确写出冲突及阻断原因。
5. **留后续**：说明本期判断相对上期维持/修正/推翻及原因（数据变、用户信息变或口径变）。需要记录时沿用台账 `changes`/`pending_actions` 的实际结构，不新造 `history`，不把建议等同成交。

完整核对方法、状态判别、选品和记录规则见 [decision-workflow.md](references/decision-workflow.md)；首次出买卖建议或新建仓推荐前阅读。

## 输出契约：先结论和操作表

日常操作简洁回答，通常 ≤20 行；完整动作过多时用同一份完整清单承接，**不得为行数限制删掉已触发操作**。市场速览通常 ≤40 行。只有用户要深度研判时生成 HTML，并读取 [report-skeleton.md](references/report-skeleton.md)，对话摘要 ≤25 行。

按「A 账户 → B 账户」分别写：

- 本金、持仓快照日、使用的净值日期、现金（倒推值，**待人工核对**）。
- 表头：**操作 | 基金名称 | 金额 | 状态/原因**。原因同时包含触发规则、实际数字、数据时点。状态明确是“待执行核对”“判定冻结”“待复核方案”或“观察”。
- 禁止项 + 下一次复核的可量化触发条件。没有动作时明确写“持有/等待”及原因。

示例形态（占位符，不是行情）：

`赎回 | <基金名称> | 约 ¥<市值> | 待执行核对；收益 <r>% ≤ 策略止损线 <s>%；净值 <日期>；核对份额及赎回费`

正文展示基金名称；代码仅在末尾“下单用代码对照表”出现。金额用基金市值估算，不承诺精确到账额。A 股基金提示“交易日 15:00 前下单，逾期顺延”。

市场速览/深度按固定八维：**A股 → 全球资产 → 政策 → 市场结构 → 热点 → 情绪 → 主力动向 → 战争/地缘**。缺项写“未覆盖”，最后给出入场档位与证据；不能凭油/金涨跌代替事件核实。

## 不可突破的边界

- **A/B 独立**：本金/目标/上限从策略读取，现金计入分母；禁止合并收益率、占比、集中度和再平衡。跨账户同基金仅提示敞口。
- **止损共用规则**：只使用累计净值滚动收益；黄金等豁免读策略。GSZ、板块预测和 `proj_still_breached` 都不能触发赎回。
- **冻结优先**：无最新净值、无锚点、日期缺失、净值未更新、QDII 滞后、早于快照或比值异常，均不能形成该基金的执行动作。
- **现金待核**：本金减当前估算基金市值是配置口径的推导值；快照现金单独保留作对照。卖出方案未执行、款项未到账，均不能视作已增加余额。
- **不替用户改策略**：配置中的 `pending_confirmations` 仍是待确认事项；不把草案当批准。阈值冲突先标明、阻断相关动作，不临场另设数字。
- **新建仓要筛选**：不能把另一个账户已持有的基金直接换账户推荐；`pick` 排名只是候选池，必须完成类型、规模/趋势、费用、申购约束和自算指标核查。
- **不自动交易**：不登录支付宝下单，不启用定时推送。默认分析不加 `--apply`；它会更新台账或峰值，需区分建议记录与真实执行状态。
- **文件纪律**：不改持仓工作簿、`.workbuddy/` 或独立平台项目；脚本结果在 `03-分析与复盘/auto/`，用户分析报告在 `03-分析与复盘/`，不散落根目录。

## 当前能力边界（必须影响结论）

| 能力 | 当前边界与正确处理 |
|---|---|
| `risk` 风险预算 | 任一持仓风险序列不足、未覆盖净值日或 NAV 冻结时，账户波动为 `null`，暂停现金部署；有数据的单只波动不代表完整账户风险 |
| `risk` 止盈/部署 | 尚未自动核对冷却期、已执行档位/批次及到账记录；方案为 `executable=false`，由 Agent 完成前置检查 |
| `entry` 入场 | 尚未自动覆盖“不创新低”；价位/量能/结构阈值来自策略.json `entry_rules`（缺省沿用旧口径 3300~3400 / 2100~2300 / 量能 75%）。自动命中仅观察，`first_batch_ready=false`；复核当期规则和缺失证据后才能给买入建议 |
| `pick` 选品 | 不保证自动排除全部在持品种或严格执行规模门槛；必须按工作流二次核验，证据不足则不推荐 |
| 数据时效 | 不能只看 `source=live`；检查净值日、源时间戳、缓存标记。时间门刷新要求未贯穿全部子模块；节假日与共同陈旧的 QDII 数据仍需复核 |
| 数据质量（`data_quality`） | 双源互验只覆盖「批量净值 vs pingzhongdata」两条路径；第二源不可用只记 warn。freeze 时相关基金不允许下单，必须人工核对后再放入动作 |
| 状态记录 | `brief --apply` 只更新触发器；不代表完成交易对账或保存回撤峰值。已有台账状态必须逐项读取 |

## 按需参考与验证

- 操作/选品/复盘：[decision-workflow.md](references/decision-workflow.md)
- 深度报告：[report-skeleton.md](references/report-skeleton.md)
- 每日自动化：[daily-automation.md](references/daily-automation.md)；一页式模板：[daily-report-template.md](references/daily-report-template.md)
- 数据接口：[api.md](references/api.md)；历史事故：[pitfalls.md](references/pitfalls.md)（历史数值不是当前行情/策略）
- 修改规则后离线运行：`python3 <skill_dir>/tests/test_advice_safety.py`、`test_data_quality.py`、`test_attribution.py`、`test_entry_config.py`、`test_index_map_profile.py`、`test_daily.py` 和 `test_data_freshness.py`。
- `tests/test_entrypoints.py`、`check`、`brief`、`risk` 是联网验证，可能更新缓存；与离线测试分开运行、分别报告，不宣称离线通过代表上游接口正常。
