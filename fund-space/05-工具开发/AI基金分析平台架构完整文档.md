# AI 基金分析平台 — 架构完整文档

**版本**：v1.0  
**定位**：供架构评审 Agent 或实现 Agent 分析、拆解、执行  


## 0. 文档目的与阅读方式

本文档是一份**可执行的架构蓝图**，而非产品需求说明书。它的设计目标是让一个具备代码阅读和工程实现能力的 Agent 能够：

1. 判断每一层的**技术选型是否合理**，指出集成风险；
2. 识别**自研边界**——哪些是开源可复用的，哪些必须从零构建；
3. 按模块拆解出**可独立验证的实现任务**。

阅读顺序建议：先看第 1 节（约束与缺口），再看第 2 节（分层总览），然后按 Agent 负责的模块跳转到对应详细节。第 7 节给出了分期路线，第 8 节是供 Agent 逐条核验的设计决策清单。


## 1. 需求约束与开源缺口判断

### 1.1 四项核心需求

| 编号 | 需求 | 关键约束 |
|---|---|---|
| R1 | 记录支付宝持仓 | 仅需 5 个字段：名称、代码、持有金额、盈亏百分比、分组；不要交易流水 |
| R2 | 对话式分析，可指定持仓分组 | 对话中切换分析范围，持仓数据通过工具调用而非塞 prompt |
| R3 | 对话前启动投资策略配置，保存为 AGENTS 式规则 | 策略必须是**结构化对象**，且规则在**执行层**生效，不只靠 prompt |
| R4 | 全持仓汇总 → 按风偏和收益目标生成配置规划 → 每个标的的加减仓自动提醒 | 规划用确定性优化器，提醒用确定性规则引擎；LLM 只负责解释 |

### 1.2 开源覆盖矩阵

| 模块 | 可直接复用 | 需要自研 | 关键判断 |
|---|---|---|---|
| 持仓记录 | fund-ledger 式极简模型；sanhu 截图 OCR | 极简 schema 的分组与汇总逻辑 | 不要用 ZFundPilot/ifund 的交易流水引擎，字段不匹配 |
| 对话层 | ishenli/investment-agent 的 Web 聊天 + NL-to-SQL；cn-funds-mcp 的行情工具 | 对话状态与“当前分析分组”的绑定 | 持仓必须通过 tool call 查询，不注入 prompt |
| 策略配置 | LangAlpha 的 onboarding 结构化问卷模式 | 策略对象 schema；AGENTS.md 的金融领域规则词汇 | 问卷输出必须是 JSON，不是自由文本 |
| 规则执行 | dsh-rule-engine 的“机制层强制”思路；agents-enforcer 的 hook 架构 | 金融规则的具体校验器（集中度、禁止行为） | 规则不只写在 AGENTS.md，后端要有对应校验函数 |
| 配置优化 | PyOptima（配置驱动 + 约束）；Riskfolio-Lib（22 种凸风险度量） | 风偏→优化器参数的映射表 | PyOptima 更轻，适合作为主选 |
| 提醒 | Sora 的 alert_rules / alert_events 模型 | 基金场景的指标定义与去重策略 | 提醒判定完全在后端，LLM 不参与触发 |
| 数据接入 | cn-funds-mcp、fund-advisor 的 MCP 工具 | 将外部行情与本地持仓合并的视图层 | MCP 是外部数据的标准接入方式 |

**核心结论**：没有单一开源项目覆盖完整链路。本架构的策略是**分层复用、边界自研**——数据层用极简模型，优化层用 PyOptima，提醒层用 Sora 式规则表，规则执行参考 dsh-rule-engine 的机制层思路，只在“策略对象 schema + 金融校验器 + 分组对话绑定”三处做自研。


## 2. 分层架构总览

```
┌─────────────────────────────────────────────────────────────┐
│  L5  对话与交互层                                            │
│  Chat UI / API  ·  对话状态（当前 group + 当前策略版本）      │
│  工具调用：query_holdings / get_target_allocation /           │
│           get_active_alerts                                  │
└──────────────────────────┬──────────────────────────────────┘
                           │  tool calls（只读）
┌──────────────────────────▼──────────────────────────────────┐
│  L4  分析与监控层（确定性计算，无 LLM）                       │
│  ┌─────────────────────┐  ┌──────────────────────────────┐  │
│  │ AllocationEngine    │  │ AlertEngine                  │  │
│  │ PyOptima / Riskfolio│  │ 规则评估 → alert_events      │  │
│  │ 风偏+目标 → 目标权重 │  │ 标的级 + 组合级阈值          │  │
│  └─────────────────────┘  └──────────────────────────────┘  │
│  ┌──────────────────────────────────────────────────────┐   │
│  │ DeviationCalculator：当前权重 vs 目标权重 → 偏离明细   │   │
│  └──────────────────────────────────────────────────────┘   │
└──────────────────────────┬──────────────────────────────────┘
                           │  读持仓/写事件
┌──────────────────────────▼──────────────────────────────────┐
│  L3  规则与策略层（执行约束，非 prompt 自觉）                 │
│  StrategyObject（结构化 JSON）                               │
│  RuleEnforcer：集中度上限 / 禁止行为 / 再平衡频率校验         │
│  AGENTS.md 模板 + 后端校验器注册表                            │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│  L2  数据层（SQLite，单文件，本地优先）                       │
│  holdings · groups · strategies · target_allocations         │
│  alert_rules · alert_events · alert_states · snapshots       │
└──────────────────────────┬──────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────┐
│  L1  外部数据接入层（MCP / HTTP）                             │
│  cn-funds-mcp（净值/估值/持仓） · 外部行情 provider           │
│  只读，不写入本地持仓表                                       │
└─────────────────────────────────────────────────────────────┘
```

**层间契约的核心原则**：

- L4 产出**数字**（目标权重、偏离百分比、触发条件），L5 的 LLM 只把数字翻译成解释，不产出触发信号或权重建议。
- L3 的规则在执行层通过**后端校验器**生效，AGENTS.md 是规则的**可读声明**，校验器是规则的**可执行实现**——两者必须一一对应。
- L2 是唯一的数据真相源，L1 只提供外部参考数据，不反向写入持仓表。


## 3. 数据层详细设计（SQLite）

### 3.1 持仓与分组

```sql
-- 持仓组：支付宝、天天基金、模拟盘等
CREATE TABLE groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    description TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 持仓记录：极简五字段 + 分组外键
-- pnl_pct 存储用户录入的盈亏百分比（如 12.5 表示 +12.5%）
-- amount 存储持有金额（元）
CREATE TABLE holdings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id    INTEGER NOT NULL REFERENCES groups(id),
    fund_name   TEXT NOT NULL,
    fund_code   TEXT NOT NULL,
    amount      REAL NOT NULL CHECK (amount >= 0),
    pnl_pct     REAL NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(group_id, fund_code)
);

CREATE INDEX idx_holdings_group ON holdings(group_id);
```

**设计取舍**：不存份额和成本价，因为用户录入的就是“持有金额 + 盈亏百分比”。如果未来需要精确再平衡，可以从 `amount` 和 `pnl_pct` 反推成本近似值，但 v1 不把反推作为真相源。`UNIQUE(group_id, fund_code)` 保证同一分组内同一基金只有一条记录，录入语义是 upsert。

### 3.2 策略对象

```sql
CREATE TABLE strategies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1,
    risk_profile    TEXT NOT NULL CHECK (risk_profile IN ('conservative','moderate','aggressive')),
    target_return   REAL,                  -- 年化目标收益率，如 0.08
    max_drawdown    REAL,                  -- 最大回撤容忍，如 0.15
    max_concentration REAL DEFAULT 0.30,   -- 单标的权重上限
    max_sector_concentration REAL DEFAULT 0.50,
    holding_period  TEXT,                  -- 'short' | 'medium' | 'long'
    forbidden_actions TEXT,                -- JSON array，如 ["追涨单日涨幅>5%的标的"]
    rebalance_freq  TEXT DEFAULT 'monthly',
    raw_config      TEXT,                  -- 完整结构化 JSON 快照
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    is_active       INTEGER NOT NULL DEFAULT 1
);
```

`raw_config` 保存完整 JSON，便于版本演进和 Agent 读取全部字段；上面的列是**可索引、可校验的投影**，`RuleEnforcer` 直接读这些列做硬约束，避免每次解析 JSON。

### 3.3 目标配置与偏离

```sql
CREATE TABLE target_allocations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id     INTEGER NOT NULL REFERENCES strategies(id),
    group_id        INTEGER NOT NULL REFERENCES groups(id),
    fund_code       TEXT NOT NULL,
    fund_name       TEXT NOT NULL,
    target_weight   REAL NOT NULL CHECK (target_weight >= 0 AND target_weight <= 1),
    method          TEXT NOT NULL,          -- 'pyoptima_min_vol' | 'pyoptima_max_sharpe' | 'risk_parity'
    computed_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(strategy_id, group_id, fund_code)
);
```

目标权重由 L4 的 `AllocationEngine` 计算后写入。`method` 字段记录用了哪个优化目标，便于对话层解释“为什么是这个权重”。


## 4. 分析层：资产配置规划（L4）

### 4.1 风偏→优化器参数映射

| 风偏 | 默认 method | 关键约束 | 说明 |
|---|---|---|---|
| conservative | `min_volatility` 或 `risk_parity` | `weight_bounds: [0, 0.15]` | 优先控波动，单标的极低上限 |
| moderate | `risk_parity` 或 `max_sharpe` | `weight_bounds: [0, 0.25]` | 风险预算均衡，兼顾收益 |
| aggressive | `max_sharpe` 或 `efficient_return` | `weight_bounds: [0, 0.40]`；`target_return` 作为 `efficient_return` 约束 | 在目标收益下最大化风险调整收益 |

如果用户填写了 `target_return`，aggressive 映射为 `efficient_return`（在目标收益下最小化风险），而不是单纯 `max_sharpe`——这样“收益目标”有明确的约束语义。PyOptima 的 `efficient_return` 目标直接接受收益下界。

### 4.2 PyOptima 配置生成

`AllocationEngine` 将策略对象翻译为 PyOptima 的配置 JSON。核心字段：

```json
{
  "template": "portfolio",
  "data": {
    "objective": "efficient_return",
    "expected_returns": [0.08, 0.10, 0.12],
    "covariance_matrix": [[...]],
    "symbols": ["000001", "000002", "000003"],
    "weight_bounds": [0, 0.40]
  },
  "constraints": {
    "sector_caps": {"消费": 0.50},
    "asset_sectors": {"000001": "消费", "000002": "科技", "000003": "消费"}
  },
  "solver": {"name": "ipopt"}
}
```

PyOptima 支持 `weight_bounds`、`sector_caps`、`turnover`、`cardinality` 等约束，`efficient_return` 是内置 objective。预期收益率和协方差矩阵的来源在 v1 可以先用**历史净值年化**近似，由 `cn-funds-mcp` 的 `get_fund_net_value_history` 拉取数据后计算；这是 v1 的已知精度缺口，不应让 Agent 误以为它是精确的前瞻估计。

### 4.3 当前权重与偏离计算

当前权重 = `holding.amount / SUM(amount over group)`。偏离 = `current_weight - target_weight`。`DeviationCalculator` 输出：

```json
{
  "group_id": 1,
  "strategy_id": 3,
  "items": [
    {"fund_code": "000001", "current_weight": 0.42, "target_weight": 0.30, "deviation": 0.12, "deviation_pct": 0.40}
  ],
  "total_deviation": 0.12
}
```

`total_deviation` 定义为 `0.5 * SUM(|deviation|)`，作为组合级偏离指标，可被 L4 的 AlertEngine 用作组合级触发条件。

### 4.4 与 Riskfolio-Lib 的关系

PyOptima 是主选，因为它是**配置驱动 + sklearn 风格 API**，适合在规则引擎中由策略对象生成配置并离线求解。Riskfolio-Lib 作为**备用与交叉验证**：当需要更丰富的风险度量（22 种凸风险度量、多种风险预算模型）或需要验证 PyOptima 结果是否合理时，用 Riskfolio-Lib 跑同一组数据做对照。不把两者同时放在主链路中，避免求解时间翻倍和结果解释混乱。


## 5. 规则与策略层（L3）

### 5.1 为什么不能只靠 AGENTS.md

dsh-rule-engine 的核心教训是：**规则只写在文本里、靠模型“自觉”执行，会反复失效**；因此它的机制是“AGENTS.md 作为唯一真相源，通过工具守卫 + 文本检测 + 时序检查 + 审计台账在执行层强制”。opencode-plugin-agents-enforcer 同样把“软约束转变为硬约束”作为核心卖点，并通过 tool-before / tool-after hook 在工具调用前后执行规则验证。

本平台继承这个思路，但**不在 v1 引入完整的插件生态**。v1 的实现是：

1. `AGENTS.md` 声明规则（可读、可版本控制、可被对话层加载）；
2. 后端 `RuleEnforcer` 提供与每条规则对应的**校验函数**，在分析输出返回给对话层之前调用；
3. 校验失败时返回 `rule_violations` 列表，对话层必须向用户显式披露，不能静默忽略。

### 5.2 策略配置向导的输出契约

对话式向导必须输出**结构化 JSON**，而不是自由文本。参考 LangAlpha 的 onboarding 模式：用 `AskUserQuestion` 式的结构化选项收集风险偏好、投资风格、持有周期，一次性保存为 structured preferences。

向导输出的策略对象至少包含：

```json
{
  "risk_profile": "moderate",
  "target_return": 0.08,
  "max_drawdown": 0.15,
  "max_concentration": 0.30,
  "max_sector_concentration": 0.50,
  "holding_period": "long",
  "forbidden_actions": ["追涨单日涨幅超过5%的标的", "在单周内对同一标的加仓超过2次"],
  "rebalance_freq": "monthly"
}
```

`forbidden_actions` 在 v1 不要求 LLM 自动理解语义并执行——它们首先作为**声明性规则**写入 AGENTS.md，同时要求 `RuleEnforcer` 至少实现两条最关键的硬校验（如集中度上限、单日追涨），其余作为对话层的披露义务。

### 5.3 AGENTS.md 模板结构

```markdown
# 投资策略规则

## 硬约束（必须由后端校验器强制执行）
- 单一基金权重不得超过 {max_concentration}
- 单一行业权重不得超过 {max_sector_concentration}
- 组合最大回撤容忍为 {max_drawdown}

## 禁止行为（分析输出中不得建议）
- {forbidden_actions 逐条}

## 对话行为
- 每次对话开始时，必须先加载当前 active 策略版本
- 分析必须声明当前分析的持仓分组
- 任何加减仓建议必须附带目标权重偏离数据来源
```

AGENTS.md 中的占位符由策略对象渲染，**规则变更时重新渲染并提升 `strategies.version`**，而不是手动编辑文本。这样规则文件与结构化策略始终保持同源。


## 6. 监控层：加减仓提醒（L4）

### 6.1 规则表设计

直接借鉴 Sora 的模型：`alert_rules` 定义规则，`alert_events` 记录触发，`alert_states`（或 `notification_events`）管理通知状态。

```sql
CREATE TABLE alert_rules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    scope       TEXT NOT NULL CHECK (scope IN ('asset','portfolio')),
    group_id    INTEGER REFERENCES groups(id),
    fund_code   TEXT,                       -- scope=asset 时必填
    metric      TEXT NOT NULL,              -- 'deviation_pct' | 'price_change_pct' | 'portfolio_deviation'
    operator    TEXT NOT NULL CHECK (operator IN ('gt','gte','lt','lte')),
    threshold   REAL NOT NULL,
    action_hint TEXT,                       -- 'consider_add' | 'consider_reduce' | 'review'
    cooldown_seconds INTEGER NOT NULL DEFAULT 86400,
    is_active   INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE alert_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_id     INTEGER NOT NULL REFERENCES alert_rules(id),
    fund_code   TEXT,
    observed_value REAL NOT NULL,
    threshold   REAL NOT NULL,
    triggered_at TEXT NOT NULL DEFAULT (datetime('now')),
    status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','acknowledged','expired')),
    dedupe_key  TEXT NOT NULL UNIQUE,
    details     TEXT                         -- JSON 快照
);

CREATE TABLE alert_states (
    rule_id     INTEGER PRIMARY KEY REFERENCES alert_rules(id),
    last_triggered_at TEXT,
    last_value  REAL
);
```

`dedupe_key` 是实现幂等和去重的关键。参考金融告警实践：用 `rule_id + fund_code + 阈值 + 时间窗口桶` 生成唯一键，避免同一条件在短时间内重复写入事件。`cooldown_seconds` 与 `alert_states.last_triggered_at` 配合，实现 Sora 中“规则命中后写入 alert_events”但需要抑制重复通知的语义。

### 6.2 评估循环

```
定时触发（或手动 run-once）
  → 读取 active alert_rules
  → 对每条规则取当前观测值（来自 holdings / target_allocations / 外部净值）
  → 检查 cooldown
  → 条件命中且未在冷却中 → 写入 alert_events（带 dedupe_key）
  → 更新 alert_states
```

**关键原则**：这个循环**完全不调用 LLM**。`action_hint` 是规则定义的静态提示，不是模型生成的建议。LLM 在对话层读取 `alert_events` 后，只做“解释这条提醒意味着什么、结合策略对象说明为什么这个阈值被触发”，不改变触发事实。


## 7. 对话层（L5）

### 7.1 工具契约

对话层的 LLM 只能通过以下只读工具访问数据，**不提供任意 SQL 执行工具**。这是金融 Agent 的安全基线：多个实践明确“MCP server is read-only and exposes no arbitrary query_database or SQL-generation tool”。

| 工具名 | 参数 | 返回 |
|---|---|---|
| `list_groups` | — | 分组列表 |
| `query_holdings` | `group_id` | 该组持仓 + 汇总 |
| `get_active_strategy` | `group_id` | 当前策略对象 |
| `get_target_allocation` | `group_id` | 目标权重 + method + computed_at |
| `get_deviation` | `group_id` | 当前 vs 目标偏离明细 |
| `get_active_alerts` | `group_id`（可选） | open 状态的 alert_events |

如果未来接入外部 AI 客户端（Cursor、Claude Desktop），把这些工具封装为 **MCP server** 是自然的扩展路径；cn-funds-mcp 已经展示了基金数据 MCP 的可行形态（净值、估值、持仓、批量信息等工具）。

### 7.2 对话状态

对话层必须显式维护两个状态：

- `active_group_id`：当前分析的持仓分组；
- `active_strategy_id`：当前生效的策略版本。

用户说“分析我的支付宝持仓”时，对话层先调用 `list_groups` 解析到 `group_id`，再把它设为 `active_group_id`，之后的 `query_holdings` 和 `get_deviation` 都使用这个值。**不允许 LLM 从对话历史中“记住”分组而不通过工具确认**。

### 7.3 LLM 的职责边界

LLM 在对话层做三件事：

1. 把 `get_deviation` 的数字翻译成自然语言解释；
2. 把 `get_active_alerts` 的事件组织成“为什么提醒你”的说明；
3. 在用户追问时调用更多只读工具补充上下文。

LLM **不做**：计算目标权重、判定提醒是否触发、生成具体的买卖金额。这三件事由 L4 的确定性引擎完成。WealthPilot 的实践原则在此直接适用：**规则引擎产出所有数字，LLM 只写解释文案**。


## 8. 关键流程

### 8.1 首次策略配置

```
用户发起“配置我的投资策略”
  → 对话层进入向导模式（结构化选项，非自由文本）
  → 收集 risk_profile / target_return / max_drawdown / forbidden_actions / rebalance_freq
  → 写入 strategies（raw_config + 投影列）
  → 渲染 AGENTS.md 模板
  → 对每个分组调用 AllocationEngine 生成 target_allocations
  → 对话层展示“策略摘要 + 各分组目标配置”
```

### 8.2 指定分组分析

```
用户：“分析支付宝这组”
  → list_groups → 解析 group_id
  → 设置 active_group_id
  → query_holdings(group_id)
  → get_active_strategy(group_id)
  → get_deviation(group_id)
  → get_active_alerts(group_id)
  → LLM 组织解释（附目标权重来源与偏离数据）
```

### 8.3 提醒触发与对话解释

```
AlertEngine 定时运行（无 LLM）
  → 写入 alert_events（dedupe + cooldown）
  → （可选）webhook 通知

用户打开对话：“为什么提醒我减仓 000001？”
  → get_active_alerts → 定位 event
  → get_target_allocation + get_deviation
  → LLM 解释：当前权重 42%，目标 30%，超出 max_concentration 的 30% 上限，
    规则在 X 时间触发
```


## 9. 技术选型汇总

| 层 | 主选 | 备选/交叉验证 | 不在 v1 引入 |
|---|---|---|---|
| 数据存储 | SQLite（单文件） | — | PostgreSQL（本地优先场景不需要） |
| 持仓录入 | 手动表单 + upsert | 截图 OCR（后续） | 完整交易流水系统 |
| 优化引擎 | PyOptima（配置驱动） | Riskfolio-Lib（风险度量交叉验证） | 自研优化器 |
| 提醒引擎 | 自研轻量规则评估（基于 Sora 表模型） | — | 完整 dsh-rule-engine 插件 |
| 规则执行 | 后端 RuleEnforcer + AGENTS.md 声明 | dsh-rule-engine 思路参考 | opencode 插件生态 |
| 对话层 | 自建轻量 Chat UI + LLM tool calling | ishenli/investment-agent 对话层 | 多引擎 Agent 框架 |
| 外部数据 | MCP（cn-funds-mcp 式工具） | 直连 HTTP provider | 写入本地持仓表 |


## 10. 分期实现路线

**Phase 1（数据 + 对话骨架）** ：SQLite schema、手动持仓录入、`query_holdings` / `list_groups` 工具、最小 Chat UI。验证目标：能通过对话查询指定分组的持仓汇总。

**Phase 2（策略 + 规划）** ：策略向导 → `strategies` 表 → PyOptima 生成 `target_allocations` → `get_deviation` 工具。验证目标：给定策略和持仓，对话层能解释当前配置与目标的偏离。

**Phase 3（提醒 + 规则执行）** ：`alert_rules` / `alert_events` / `alert_states`、评估循环、`get_active_alerts` 工具；RuleEnforcer 接入集中度校验。验证目标：提醒由后端规则独立触发，对话层能正确解释触发原因。

**Phase 4（外部数据 + MCP 化）** ：接入净值历史用于预期收益/协方差估计；将只读工具封装为 MCP server，供外部 AI 客户端调用。


## 11. 已知风险与设计决策（供 Agent 核验）

以下每一条都是本架构中**有争议或需要 Agent 重点评审**的决策：

**D1. 不存份额和成本价。** 风险：精确再平衡需要份额，`pnl_pct` 反推成本存在误差。理由：用户录入摩擦是首要约束；v1 以权重偏离而非精确金额为提醒单位。Agent 应判断是否需要在 Phase 2 引入可选份额字段。

**D2. 预期收益率用历史净值年化近似。** 风险：优化器对输入敏感，历史年化可能产生极端权重。理由：v1 不引入复杂收益预测模型；`weight_bounds` 和 `sector_caps` 作为兜底约束。Agent 应评估是否需要收缩估计（shrinkage）或 Black-Litterman 作为 Phase 3 增强。

**D3. 规则执行不引入完整插件。** 风险：AGENTS.md 中的 `forbidden_actions` 在 v1 只有部分有后端校验器，其余依赖对话层披露。理由：完整插件系统（dsh-rule-engine）的复杂度对单用户平台过重。Agent 应判断哪些规则必须升级为硬校验。

**D4. LLM 不参与任何触发判定和金额计算。** 风险：用户可能期望“AI 直接告诉我买多少”。理由：金融场景下模型幻觉产生错误交易信号的后果不可接受；金额计算应由确定性引擎在后续版本中提供，而非 LLM 生成。

**D5. PyOptima 与 Riskfolio-Lib 不并行在主链路。** 风险：PyOptima 的 objective 集合虽然覆盖主需求，但风险度量丰富度不如 Riskfolio-Lib。理由：并行会带来求解一致性和解释复杂度；交叉验证放在离线脚本或 Phase 3 的验证任务中。


**文档结束。** 上述第 11 节的 D1–D5 是建议 Agent 优先评审的决策点；如果 Agent 的评审结论是某条决策需要反转，对应修改的层和模块在每一条中已经标注。
