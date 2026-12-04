# 上游同步（upstream sync）

本仓库是 [`xbtlin/ai-berkshire`](https://github.com/xbtlin/ai-berkshire) 的个人分支：

| remote | 地址 | 用途 |
|--------|------|------|
| `origin` | `https://github.com/Xeubad/ai-berkshire.git` | 个人 fork（`main` 跟踪 `origin/main`） |
| `upstream` | `https://github.com/xbtlin/ai-berkshire.git` | 原始仓库，每月同步其 `main` |

本地开发在 `product` 分支；同步 = 把 `upstream/main` 合并进 `product`。脚本只做本地合并，**从不 push**。

## 一次性配置

```bash
git remote add upstream https://github.com/xbtlin/ai-berkshire.git
git fetch upstream --prune     # 首次较大，需要代理时先 proxy_on
```

`scripts/sync-upstream.sh` 发现缺少 `upstream` remote 时会自动添加，但不会替你处理代理。

## 月度流程

建议每月第一个周末、以及上游大版本更新前后各跑一次。

```bash
# 1) 预演（默认 dry-run）：fetch + 展示将合入的提交与文件规模，不改工作区
scripts/sync-upstream.sh

# 2) 确认后真正同步
scripts/sync-upstream.sh --apply
```

`--apply` 的内部步骤：

1. 检查：当前分支是 `product`、工作区干净、没有进行中的合并；
2. **同步前门禁**：`scripts/ci.sh` 必须全绿（本地先自洽，再混入上游）；
3. `git merge --no-commit --no-ff upstream/main`；
4. 冲突处理：全部冲突都在 `reports/` 下时按策略取本地版本（`--ours`）；有其它路径冲突则停下，保留合并现场交给人处理；
5. **合并后门禁**：`scripts/ci.sh` 再次全绿才允许提交；失败则不提交，现场保留；
6. 提交 `merge: sync upstream/main @<hash>（合入 N 个上游提交）`，提示手动推送。

人工收尾：

```bash
git log -1 --stat          # 复核合入内容
git push origin product    # 确认后再推
```

## reports/ 的处理策略

`reports/` 是全部研究底稿，约 **146MB / 3771 个跟踪文件**，也是上游变动最频繁的目录（单次同步动辄数十个新增/修改文件）。策略：

- **默认：冲突取本地**。合并时 `reports/` 内的冲突路径一律取本地版本，其余上游新增报告照常合入——既避免数千文件级别的冲突困扰，又保留上游新研究。
- **全量冻结：`--freeze-reports`**。合并后对 `reports/` 执行 `git checkout HEAD -- reports/`（此时 HEAD 仍是合并前提交），上游对 `reports/` 的任何改动都不接收，包括新增报告。
- **不删除 `reports/`**。目录保留跟踪状态是为了保住与上游的共同历史、让以后的合并仍然可行；体积问题用稀疏检出解决，而不是删目录。
- **单独取某份上游报告**：

  ```bash
  git checkout upstream/main -- 'reports/公司/文件名.md'
  ```

## 稀疏检出（可选）

仓库体积主要来自 `reports/`。日常只用 skills 与工具时可以跳过它，且**不影响同步与合并**（稀疏检出只改变工作区，不改变跟踪状态）：

```bash
git clone --filter=blob:none --sparse https://github.com/Xeubad/ai-berkshire.git
cd ai-berkshire
git sparse-checkout set skills scripts tools codex-skills codex-prompts fund-space

# 需要全部报告时恢复完整检出
git sparse-checkout disable
```

注意：稀疏模式下同步时，`reports/` 的合并结果只进索引、不进工作区，冲突也已由脚本按策略处理，因此**可以照常同步**。但如果你要人工检查 `reports/` 的合并内容，先 `git sparse-checkout disable` 再操作。

## 门禁

同步前后都跑 `scripts/ci.sh`（A 仓库测试 + fund-space 离线测试 + codex 产物 `--check` + 隐私闸门）。任何一项失败：

- 同步前失败：不开始合并，先修本地；
- 合并后失败：不提交，按脚本提示修复后 `git commit`，或 `git merge --abort` 放弃。

## 故障处理

| 情况 | 处理 |
|------|------|
| fetch 卡住/失败 | 检查代理（`proxy_on`）后重试；只想离线预演用 `--no-fetch` |
| 合并中后悔 | `git merge --abort`（回到合并前状态） |
| 冲突不在 `reports/` | 手工解决 → `git add -A && git commit`；或 `git merge --abort` |
| 已提交但想回滚 | `git reset --hard ORIG_HEAD`（丢弃合并提交，谨慎） |
| 合并后门禁失败 | 现场保留；修复后 `git commit`，或 `--abort` 放弃 |

## 基线（2026-12-04）

最近一次检查：`product` 落后 `upstream/main` 21 个提交、领先 7 个；合计 36 个文件变更（+15506 / −7180），其中 `reports/` 21 个文件（18 新增、3 修改）。本轮只验证了脚本语法与 dry-run，未执行实际同步。
