---
name: fund-portfolio
description: "AI Berkshire skill: 基金组合：双账户决策卡与纪律执行. Source: skills/fund-portfolio.md."
---

## Codex adapter note

This skill is generated from `skills/fund-portfolio.md` so Claude Code and Codex users share one canonical workflow.

- Treat `$ARGUMENTS` as the user's request in the current Codex thread.
- When the source mentions Claude-only surfaces such as Task, Agent, WebSearch, Bash, Read, or Write, use the closest Codex capability available in this session: subagents when available, web search when needed, shell commands for local tools, and normal file edits for workspace files.
- Use shared project tools from `tools/` in this repository. Prefer running commands from the repository root with paths like `python3 tools/financial_rigor.py ...`; if the current thread starts outside the repo, locate the actual checkout path first instead of assuming a fixed home-directory path.
- Before starting research, run the `date` command to confirm today's date; treat it as the baseline for "latest" data and state the data cutoff date in the report header. Never assume the current date from training data.
- Preserve the research quality rules from `AGENTS.md`: cross-check financial data, use exact arithmetic tools for valuation/math, and clearly label uncertainty and source gaps.

# 基金组合：双账户决策卡与纪律执行

对 $ARGUMENTS 执行基金组合的日常决策审视与执行纪律检查。

> 引擎只做规则化判定：「能不能动、动多少、缺什么证据」。
> 解释、归因和个股研究由研究层补充；任何金额级动作都必须带净值日期与来源。

## 适用场景

- 每个交易日盘前/盘中/盘后，快速回答「今天该做什么、不该做什么」
- 多账户（A/B）分账户决策，各自独立分母，绝不合并口径
- 基金底层资产 → 指数/板块 → 个股研究的联动入口（见第四步）
- 持仓体检：止损距离、风险预算、回撤守卫、数据新鲜度

## 前置条件

1. **工作区**：fund-space 已整体并入本仓库的 `fund-space/` 子目录；持仓记录本
   （xlsx）、`策略.json`、判断台账等私密数据只留在本机该目录（`.gitignore` 已排除），
   绝不提交到本仓库或其 git 历史。
2. **引擎**：`fund-space/skills/fund/fundkit/`（零第三方依赖，Python 3.9+ 标准库
   即可运行）。`tools/fundkit/` 只是薄封装，加载的是同一份实现。
3. **路径**：优先级 `--home` > `FUND_SPACE_HOME` > 仓库内 `fund-space/` >
   `~/fund-space`；仓库内使用默认无需设置任何环境变量。

## 执行流程

### 第一步：一条命令拿决策卡

```bash
python3 tools/fundkit/run.py brief --json
# 使用外部工作区时：--home /path/to/fund-space 或 FUND_SPACE_HOME=...
```

输出为稳定的机器可读对象：

| 字段 | 含义 |
|------|------|
| `schema_version` | 输出契约版本（当前为 1） |
| `accounts.A` / `accounts.B` | 分账户：仓位、止损触发、守卫状态 |
| `actions` | 收敛后的净动作（每账户每基金至多一条） |
| `one_liner` | 一句话结论 |
| `forbidden` | 今日禁止事项（冻结、缺数据、冲突信号） |
| `data_health` | 净值/行情/新闻的新鲜度与缺口（含 `quality` 汇总） |
| `data_quality` | 净值质量闸门：双源互验 / 陈旧度 / 异常值，`ok`/`warn`/`freeze` |

**硬规则**：只引用引擎给出的数字与日期，不自行估算净值、不补造价格。
缺数据的品种写「未覆盖」，并检查 `forbidden` 是否已冻结相关动作。

日常也可一条命令走完体检+决策卡+一页式报告：
`python3 tools/fundkit/run.py daily --no-news --save`（退出码 0/1 可接告警）。

### 第二步：分账户决策卡

按账户分别输出，不合并、不跨账户调拨：

```
【A 账户】本金口径 / 投入比例 / 现金比例
  今日动作：<赎回/加仓/维持> <基金名> <金额或比例>（净值日期 YYYY-MM-DD）
  已冻结：<原因：净值缺失 / 锚点过期 / 回撤守卫>
  今日禁止：<来自 forbidden 列表>
```

每个动作必须带三件套：**金额（或比例）、净值日期、触发规则**。
没有三件套的动作一律降级为「待人工核对」，不写成指令。

### 第三步：纪律复核（按顺序，不可跳步）

1. **数据体检**：`python3 tools/fundkit/run.py check --json`
   —— 行情过期、快照不一致或净值质量 `freeze`（双源互验失败/数值失真），
   受影响动作进入冻结；`warn` 只告警不阻断。
2. **止损优先**：`brief` 给出的止损动作优先于任何再平衡/止盈计划；
   同一基金的不同信号不得相加，只保留优先级最高的一条。
3. **风险预算**：`python3 tools/fundkit/run.py risk --json`
   —— 关注波动是否超目标、单只基金风险贡献是否超限、现金部署是否分批。
4. **账户守卫**：`python3 tools/fundkit/run.py guard --json`
   —— 账户级回撤线命中时，只输出降仓动作，不新开仓位。
5. **判断台账**：`python3 tools/fundkit/run.py thesis --json`
   —— 买入论文被触发/证伪的基金，优先于行情噪音。

### 第四步：研究闭环（基金 → 底层资产 → 个股）

1. `python3 tools/fundkit/run.py map --codes <基金代码> --profile --json`
   一次拿到：跟踪指数/板块（`secid`）、最新季报重仓股（`holdings`）、
   行业分布（`industry`）。`degraded` 有原因的品种按
   `index_map.load_manual_patch()` 的补丁格式补齐后再继续；
   季报口径不是实时持仓，不能当当日变动使用。
2. 对指数权重股或板块龙头，转入本仓库既有的个股研究技能：
   `/investment-checklist` 快速筛，`/investment-research` 深度研究，
   `/industry-funnel` 做产业链切片。
3. 个股结论只作为「基金底层资产健康度」的证据，不直接变成基金买卖指令；
   基金动作最终仍由引擎的规则化判定与账户纪律决定。

### 第五步：记录与复盘

- 已执行的动作记入私有台账（`pending_actions`），未成交不写成完成。
- 月度复盘使用 `/portfolio-review` 的组合框架，本技能负责基金层的
  分账户数据与纪律证据。
- 对外发布的任何内容必须去除金额、份额、账户名与真实持仓。

## 失败与降级

- **工作区不可用**：明确说明仓库内 `fund-space/` 缺失或未初始化（或
  `FUND_SPACE_HOME`/`--home` 指向的目录不存在），列出需要准备的三样东西
  （xlsx、`策略.json`、判断台账），不生成任何带金额的建议。
- **引擎报错**：原样引用错误信息与退出码，先修数据/路径，不用旧数据替代。
- **网络不可用**：行情/新闻相关字段标「未覆盖」，仅使用本地快照与台账可得结论。

## 边界

- 本技能不构成投资建议；所有输出用于个人研究与纪律执行。
- 不做自动交易，不连接券商账户，不修改持仓文件（引擎对 xlsx 只读）。
- 不把 A 账户的策略参数套用到 B 账户；每个账户的阈值以 `策略.json` 为准。
