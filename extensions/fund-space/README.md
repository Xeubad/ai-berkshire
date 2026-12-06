# fund-space 扩展：私有基金组合已整体并入 AI Berkshire

fund-space 已作为 `fund-space/` 子目录整体迁入本仓库（`product` 分支），
保留原有目录结构。本目录只放接口说明与合成样例，不放任何真实持仓、
金额、台账或缓存。

## 架构

```
AI Berkshire（公开仓库）
├── skills/fund-portfolio.md      ← 工作流（技能）
├── tools/fundkit/                ← 薄封装：仅 __init__.py + run.py
├── fund-space/                   ← 基金工作区（整体迁入）
│   ├── skills/fund/fundkit/      ← 引擎单一事实源（唯一实现）
│   └── 01-投资规划/ 02-持仓数据/ 03-分析与复盘/ ...  ← 私密数据，.gitignore 排除
└── extensions/fund-space/        ← 本文档
```

- **壳**：工作流（技能）、安装/同步脚本、报告体系。公开、可分发。
- **核**：确定性规则引擎 `fundkit`，零第三方依赖，只读工作区数据。
  `tools/fundkit` 通过扩展 `__path__` 直接加载
  `fund-space/skills/fund/fundkit`，全仓库只有这一份实现，不会漂移。
- **数据**：xlsx / 策略 / 台账永远只在本地 `fund-space/`（被 `.gitignore`
  排除，不入库）。默认 home 即仓库内 `fund-space/`；外部工作区仍可用
  `FUND_SPACE_HOME` 或 `--home` 指定。

## 快速开始

```bash
# 仓库内默认形态：home 自动解析到 <repo>/fund-space，无需任何环境变量
python3 tools/fundkit/run.py brief --json

# 使用外部私有工作区（可选）
python3 tools/fundkit/run.py brief --json --home /path/to/fund-space
```

其他常用入口：

```bash
python3 tools/fundkit/run.py daily --no-news --save   # 每日一键：体检+决策卡+一页式 Markdown
python3 tools/fundkit/run.py check --json    # 数据与口径体检（schema_version=1）
python3 tools/fundkit/run.py risk  --json    # 波动预算 / 风险贡献 / 止盈阶梯
python3 tools/fundkit/run.py guard --json    # 账户级回撤守卫
python3 tools/fundkit/run.py clock --json    # 交易时段与时点门
python3 tools/fundkit/run.py market indices  # 行情源
python3 tools/fundkit/run.py news flash      # 持仓相关新闻
python3 tools/fundkit/run.py map --codes 123456 --profile --json  # 基金→指数→重仓股/行业
```

工作区目录约定（由 `fund-space/skills/fund/fundkit/paths.py` 解析；
home 优先级 `--home` > `FUND_SPACE_HOME` > 仓库内 `fund-space/` > `~/fund-space`）：

| 文件 | 用途 |
|------|------|
| `02-持仓数据/基金持仓记录本.xlsx` | 持仓录入、日期汇总、基金名录、投资纪律 |
| `01-投资规划/策略.json` | 账户本金、配置上限、止损/止盈、回撤守卫阈值 |
| `03-分析与复盘/thesis-ledger.json` | 判断台账与触发器 |
| `03-分析与复盘/account-peaks.json` | 回撤守卫的账户峰值状态 |
| `03-分析与复盘/auto/` | 自动生成的报告输出目录 |

## 决策卡契约（schema_version = 1）

`brief --json` 的顶层字段：

| 字段 | 类型 | 说明 |
|------|------|------|
| `schema_version` | int | 契约版本，当前为 `1` |
| `as_of` | string | 数据截至时间 |
| `clock` | object | 交易时段、时点门 |
| `accounts` | object | `A` / `B` 分账户：本金、市值、现金、止损触发、最近止损距离 |
| `actions` | array | 收敛后的净动作（`acct`、`code`、`action`、`amount`、`nav_date`、`reason`） |
| `forbidden` | array | 今日禁止事项（冻结、缺数据、冲突信号） |
| `data_health` | object | 净值/行情新鲜度、错误与缺口；含 `quality` 汇总与 `quality_frozen` 冻结代码 |
| `data_quality` | object | 净值质量闸门：双源互验、陈旧度、异常值，`ok`/`warn`/`freeze` |
| `guard` | object | 账户级回撤守卫状态 |
| `thesis` | object | 判断台账触发器命中 |
| `entry` | object | A 股入场四条件（不构成买入指令） |
| `attribution` | object | 今日涨跌归因 |
| `one_liner` | string | 一句话结论 |

完整形状见 [`decision-card.example.json`](decision-card.example.json)，
其中所有数值与名称为**合成样例**，不对应任何真实账户。

## 数据质量闸门（ok / warn / freeze）

`brief --json`、`check --json`、`daily --json` 共用同一套净值质量检查
（独立入口 `run.py data-quality --json`）：

- **双源互验**：批量净值接口 vs 历史净值接口的累计净值，同日偏差
  ≤0.3% 判 ok、≤1.5% 判 warn、>1.5% 判 freeze；
- **陈旧度**：按参考日（今天）算滞后天数，普通基金 4/8 天、QDII 5/9 天
  分别为 ok/warn 与 warn/freeze 边界；净值晚于参考日单独告警；
- **异常值**：累计净值低于单位净值为 freeze；单日涨跌超 ±12% 判 warn、
  超 ±25% 判 freeze；两路日涨跌差超 1pp 判 warn。

`freeze` 的基金不会进入可执行动作，同时写入 `forbidden`；`warn` 只告警、
不阻断。数据源整体不可用时降级为全 warn（`summary.degraded` 留原因），
不误判为单只基金失真。

## 研究闭环：基金 → 指数 → 权重股/行业

`run.py map --codes <代码> --profile --json` 输出可直接消费的结构化结果：

- `holdings`：最新季报前十大重仓股（jjcc 口径，含季度与截止日）；
- `industry`：证监会行业口径的行业分布（HYPZ，季报）；
- `secid` / `index_name`：基金跟踪指数及对应板块代码；
- 自动取不到时 `degraded` 留原因，可用手动补丁
  `04-研究参考/指数映射补丁.json` 补齐（格式见 `index_map.load_manual_patch()`
  文档字符串）。

重仓股/行业都是**季报口径**，不是实时持仓；权重为占基金净值百分比，
季报可能不合计 100%。该输出供 `skills/investment-research.md` 的研究流程
直接引用，不构成买卖建议。

## 每日一键与定时

`run.py daily --no-news --save` 串起 `check` + `brief`，并写
`03-分析与复盘/auto/daily-YYYY-MM-DD.{md,json}`（一页式 Markdown + 完整 JSON）。
退出码 0/1 可接告警。只提供脚本和 cron 示例（见私有工作区
`skills/fund/references/daily-automation.md`），不安装 launchd/系统服务，
也不自动交易或推送。

## 扩展钩子

- 主题候选池：用于「基金 → 板块」联动的风险指标。公开仓库不内置任何
  候选池；默认读取本地 `04-研究参考/主题基金池.json`（被 `.gitignore`
  排除），也可用 `FUND_SPACE_THEME_FUNDS` 指向其他 JSON。格式见
  [`theme_funds.example.json`](theme_funds.example.json)。
- 新增账户/阈值：只改私有 `策略.json`，不需要改本仓库代码。
- 新增数据源：在 `fund-space/skills/fund/fundkit` 对应模块内实现
  （不要在 `tools/fundkit` 下复制文件），保持零第三方依赖。

## 隐私边界（硬约束）

1. 本仓库与其 git 历史中不得出现 xlsx、`策略.json`、台账、真实金额、
   真实持仓代码或账户名。
2. 自动报告（`03-分析与复盘/auto/`）只写入私有工作区。
3. 公开示例一律使用合成数据，并明确标注“合成样例”。
4. 引擎对持仓 xlsx **只读**，任何写回动作都必须在私有工作区显式启用。

## 测试

```bash
# 壳：AI Berkshire 自身测试（零外部依赖）
python3 -B -m unittest discover -s tests -q

# 核：fundkit 离线回归（已随仓库迁入，无需外部工作区）
cd fund-space/skills/fund/tests
python3 -B -m unittest test_advice_safety test_data_quality \
  test_index_map_profile test_daily test_data_freshness test_theme_funds -q
```

集成冒烟（需要网络；默认读取仓库内 `fund-space/`）：

```bash
python3 tools/fundkit/run.py brief --json
python3 tools/fundkit/run.py daily --json --no-news
```

## 许可

引擎代码随本仓库采用 MIT（见根目录 `LICENSE`）。私有数据不属于本仓库，
不随任何分发形式提供。
