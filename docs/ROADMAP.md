# ai-berkshire Roadmap

> 更新于 2026-12-06。只写"现在是什么状态"，不再写想象清单。
> 判断标准：能用一条命令复现 = 已完成；只有描述没有载体 = 未开始。

## 已完成（有可复现载体）

### 投研工作流层
- 23 个 Skill（`skills/*.md`，6299 行），覆盖公司研究、行业研究、财报、组合、论文追踪、
  管理层、未上市公司、内容发布。全部带 `description` + `argument-hint` frontmatter，
  Claude Code 斜杠命令列表里能直接看到用途。
- 单一事实源 + 生成物幂等校验：`skills/*.md` → `codex-skills/*/SKILL.md`
  → `codex-prompts/*.md`，`--check` 全等比对（`scripts/sync-codex-skills.py`、
  `scripts/sync-codex-prompts.py`）。生成规则见 `AGENTS.md`。
- 安装器带校验：`scripts/install-claude-commands.sh --check` 会在缺 frontmatter 时报错，
  不再把"没有说明的命令"静默装进去。

### 计算与校验工具层
- `tools/` 14 个脚本，除站点构建/公众号归档/雪球采集外全部零第三方依赖。
- 精确算术：`financial_rigor.py`（市值/PE/ROE 手算校验）、`terminal_value.py`
  （终值/IRR/敏感性）、`report_audit.py`（数据点抽检与准出判决）。
- 数据获取：`twstock_data.py`（FinMind）、`ashare_data.py`、`stock_screener.py`、
  `morningstar_fair_value.py`、`xueqiu_scraper.py`（Playwright 登录态复用）。
- 单元测试：`tests/` 78 个用例，覆盖 financial_rigor / terminal_value / report_audit /
  reports_index / daily_brief / xueqiu_scraper 纯函数。

### 报告与阅读端
- `reports/` 2659 篇 Markdown，`reports/index.json` 2510 条索引（2299 已发布 / 211 底稿），
  `tools/reports_index.py` 生成索引与两处 README 区块，`--check` 校验新鲜度。
- 静态站：`tools/build_site.py` 构建 → `tools/deploy_site.sh` 推 gh-pages
  （`xbtlin.github.io/ai-berkshire`）。走本地发布，不走 GitHub Actions。

### fund-space 基金引擎
- 引擎 19 模块 / 9092 行，`tools/fundkit/` 是 40 行 shim（`__path__` 重定向到单一实现）。
- 离线测试 111 个用例；`scripts/ci_privacy.py` 隐私闸门（跟踪路径 + .gitignore 探针 +
  从本机账本运行时推导真实代码/金额再扫描）。
- 本地自动化：`scripts/daily_brief.py`（每日简报）、`scripts/fund_patrol.py`（盘中异常），
  `scripts/install-launchd.sh` 装成 LaunchAgent，`--verify` 检查解释器/脚本/日志目录/加载状态。

### 工程闸门
- `scripts/ci.sh` 六步全离线（约 9 秒）：shell 兼容性 → 仓库测试 → fund-space 离线测试 →
  codex 产物一致性 → 索引一致性 → 变更报告抽检 → 隐私闸门。
- `scripts/install-precommit.sh` 把 CI 装成 pre-commit，索引过期就拦住提交。
- `requirements.txt` 只列出站点构建/公众号归档/雪球采集三组外围依赖。

## 在做

- **product 分支备份**：13 个提交（fund-space 合并、fundkit、隐私闸门、CI、launchd 自动化）
  目前只存在于本机，`local/backups/*.bundle` 已生成，远端推送待定。
- **上游同步**：`upstream/main` 比 fork 的 main 新 21 个提交，`scripts/sync-upstream.sh`
  可一次合入（该脚本的 bash 3.2 写法已修，可安全跑）。
- **报告卫生**：85 篇首行不是 `# 标题`；1428 篇开头没有"数据截止"行。索引能容错，
  但排序与审计会退化，按需逐篇补。

## 不做 / 明确暂缓

- **GitHub Actions**：仓库令牌没有 workflow 权限，站点走本地 `deploy_site.sh`；
  本地 CI 已覆盖同一批检查，不为了徽章去申请权限。
- **reports/ 拆独立仓库**：`.git` 237MB、reports 146MB，clone 成本偏高，但目前单仓
  checkout 的便利大于拆分收益。真要拆，先做纯镜像，不要 submodule。
- **多档深度模式**：`investment-research-lite` 与 `investment-research` 已经覆盖
  "快判/完整"两档，不再加第三档。
- **多股横向对比**：`investment-checklist` 已支持一次传多家公司，单独做对比 skill
  的边际收益不足。

## 已知限制（写在明处，避免误判）

- `tools/xueqiu_scraper.py` 依赖 Playwright 与雪球登录态（`/tmp/xueqiu_state.json`），
  属于人工触发；纯函数部分有测试，抓取链路无自动测试。
- `total` 与 `published` 计数口径见 `reports/_index/README.md`；报告文件名建议带
  `-YYYYMMDD` 后缀，否则只能靠 git 提交日期猜时间。
- 本项目用于学习与研究，不构成投资建议。
