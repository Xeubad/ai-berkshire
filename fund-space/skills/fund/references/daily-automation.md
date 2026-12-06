# 每日一键流程（cron 示例，不安装系统服务）

`fund.py daily` 把体检和决策卡串成一次运行，共用同一份行情与持仓数据：

```bash
python3 skills/fund/fund.py daily --no-news            # 一页式 Markdown（默认）
python3 skills/fund/fund.py daily --no-news --json     # 合并 JSON（schema_version=1）
python3 skills/fund/fund.py daily --no-news --save     # 写 03-分析与复盘/auto/daily-YYYY-MM-DD.{md,json}
```

- 输出结构：`{schema_version, generated_at, ok, market, check, brief, attribution}`；
  `check` 是体检（含 `sections.data_quality` 净值质量），`brief` 是决策卡。
  真实取数时 `attribution` 附带最近一个快照区间的月度归因摘要；归因失败只记
  `{"error": ...}`，不阻断日报（注入 bundle 的离线运行不重读账本，`attribution` 为 null）。
- 退出码：`0` 体检通过；`1` 存在 freeze / 行情过期 / 口径异常。cron 里可用于告警。
- `--no-quality` 跳过净值双源互验（更快，但失去 freeze 闸门）；
  `--no-news` 跳过新闻抓取。
- 工作区解析：仓库内使用默认解析到本目录，无需环境变量；外部工作区用
  `FUND_SPACE_HOME` 或 `--home` 指定。

## macOS / Linux 用户级 cron

编辑当前用户的 crontab（`crontab -e`），示例：工作日 21:30 跑一次，
此时 A 股基金净值（约 20:00–22:00 发布）通常已更新：

```cron
SHELL=/bin/zsh
PATH=/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin
30 21 * * 1-5  cd /path/to/fund-space && source ~/.zshrc >/dev/null 2>&1; proxy_on >/dev/null 2>&1; python3 skills/fund/fund.py daily --no-news --save >> 03-分析与复盘/auto/cron.log 2>&1
```

- 需要代理才能访问东方财富的机器保留 `proxy_on`；不需要可删掉那一段。
- 不用代理时，`source ~/.zshrc` 也可以省掉，只保留 `cd ... && python3 ...`。
- 日志落在 `03-分析与复盘/auto/cron.log`，报告落在同目录 `daily-YYYY-MM-DD.*`。
- 这是普通 cron 任务，**不安装 launchd / systemd / 任何常驻服务**；
  不想要了，`crontab -e` 删掉那一行即可。

## 手动补跑与核对

```bash
python3 skills/fund/fund.py check --json       # 只看体检（含净值质量）
python3 skills/fund/fund.py brief --json       # 只看决策卡
python3 skills/fund/fund.py daily --date 2026-12-03 --no-news   # 指定快照复盘
python3 skills/fund/fund.py attribution --month 2026-11         # 月度归因（Markdown）
python3 skills/fund/fund.py attribution --start 2026-10-26 --end 2026-11-01 --json
```

`attribution` 口径：成本由 市值/(1+收益率) 反推，贡献 = 两次快照间未实现盈亏变化；
新增/清仓基金缺一侧成本，只单列不排名；区间是两次相邻快照，未必正好是自然月。

报告模板与字段说明见 [daily-report-template.md](daily-report-template.md)。
