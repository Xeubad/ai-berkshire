# fund-space 扩展：把私有基金组合接进 AI Berkshire

这个目录是 **AI Berkshire（壳）** 与 **fund-space（核）** 的整合点，只放
接口说明与合成样例，不放任何真实持仓、金额、台账或缓存。

## 架构

```
AI Berkshire（公开仓库）                     私有基金工作区（本机，不提交）
├── skills/fund-portfolio.md   ← 工作流     ├── 02-持仓数据/基金持仓记录本.xlsx
├── tools/fundkit/             ← 引擎代码   ├── 01-投资规划/策略.json
└── extensions/fund-space/     ← 本文档     ├── 03-分析与复盘/thesis-ledger.json
                                             └── 03-分析与复盘/account-peaks.json
```

- **壳**：工作流（技能）、安装/同步脚本、报告体系。公开、可分发。
- **核**：确定性规则引擎 `fundkit`，零第三方依赖，只读私有工作区。
- **数据**：xlsx / 策略 / 台账永远留在私有工作区，通过
  `FUND_SPACE_HOME` 或 `--home` 在运行时注入。

## 快速开始

```bash
# 1) 指向私有工作区（任选其一）
export FUND_SPACE_HOME=/path/to/fund-space

# 2) 一条命令出分账户决策卡
python3 tools/fundkit/run.py brief --json
#    或
python3 tools/fundkit/run.py brief --json --home /path/to/fund-space
```

其他常用入口：

```bash
python3 tools/fundkit/run.py check --json    # 数据与口径体检
python3 tools/fundkit/run.py risk  --json    # 波动预算 / 风险贡献 / 止盈阶梯
python3 tools/fundkit/run.py guard --json    # 账户级回撤守卫
python3 tools/fundkit/run.py clock --json    # 交易时段与时点门
python3 tools/fundkit/run.py market indices  # 行情源
python3 tools/fundkit/run.py news flash      # 持仓相关新闻
```

私有工作区的目录约定（由 `tools/fundkit/paths.py` 解析）：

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
| `data_health` | object | 净值/行情新鲜度、错误与缺口 |
| `guard` | object | 账户级回撤守卫状态 |
| `thesis` | object | 判断台账触发器命中 |
| `entry` | object | A 股入场四条件（不构成买入指令） |
| `attribution` | object | 今日涨跌归因 |
| `one_liner` | string | 一句话结论 |

完整形状见 [`decision-card.example.json`](decision-card.example.json)，
其中所有数值与名称为**合成样例**，不对应任何真实账户。

## 扩展钩子

- `FUND_SPACE_THEME_FUNDS`：指向一个
  `{"主题": [[基金代码, 名称], ...]}` 的 JSON，用于「基金 → 板块」联动时的
  候选池。公开仓库不内置任何候选池，见
  [`theme_funds.example.json`](theme_funds.example.json)。
- 新增账户/阈值：只改私有 `策略.json`，不需要改本仓库代码。
- 新增数据源：在 `tools/fundkit` 对应模块内实现，保持零第三方依赖。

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

# 核：fundkit 离线回归（在私有工作区）
cd /path/to/fund-space/skills/fund/tests
python3 -B -m unittest test_advice_safety test_data_freshness -q
```

集成冒烟（需要网络与私有工作区）：

```bash
FUND_SPACE_HOME=/path/to/fund-space python3 tools/fundkit/run.py brief --json
```

## 许可

引擎代码随本仓库采用 MIT（见根目录 `LICENSE`）。私有数据不属于本仓库，
不随任何分发形式提供。
