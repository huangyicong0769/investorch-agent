# 从 0.3.3 升级

[English](Upgrade.md) · [备份与恢复](Backup_and_Recovery.zh-CN.md) · [0.4.0 变更说明](releases/0.4.0.zh-CN.md)

**先用一次性副本完整演练。** `investorch` 继续提供业务 API、命令行和 v6 组合库。可选的 `investorch-harness` 安装 `investorch-agent`。安装软件本身不会接管存量数据。

| 原入口 | 拆分后的入口 |
| --- | --- |
| `investorch` 或 `python -m investorch` | 显示业务帮助。原 TUI 改用 `investorch-agent` |
| `investorch web --port 8000`、`--plain`、`--update` | `investorch-agent web --port 8000`、`investorch-agent --plain`、`investorch-agent --update` |
| `investorch migrate sessions` | `investorch-agent migrate sessions` |
| `investorch migrate portfolio` | 保留原命令。`--database PATH` 可单独指定数据库 |
| `investorch doctor`、`investorch upgrade check` | 原命令只检查 Core，完整检查改用 `investorch-agent` |
| `investorch backup create` | 业务备份。完整实例改用 `investorch-agent backup create` |
| `investorch backup verify ARCHIVE` | 可校验旧 v1 与两种范围的 v2 归档 |
| `investorch data ...` | 在选定实例目录中透传给另行安装的 CNEquity |

## 准备副本

1. 记录旧版可执行文件、实例根目录、工作区、状态目录、组合 ID、流水条数与末序号、分账户的现金和成本、策略绑定、回测 ID、会话、组合关联及技能启用状态。保留旧解释器和安装包。
2. 停止原客户端和全部写入者，包括后台任务。私下完整复制停写后的实例，保留数据库、配套日志文件、凭据和迁移档案。外部行情和数据源另行保留。v1 ZIP 可能缺少其中部分内容。
3. 在临时用户目录中再建一份演练副本 `$LAB/.investorch`，令 `COPY="$LAB/.investorch"`。`OUT` 为副本外的私有空目录。`OLD` 和 `NEW` 分别指向两个环境中 `investorch` 的绝对路径，`HOST` 指向新的 `investorch-agent`。新旧版本使用独立的 uv 环境。

同时演练两个本地 wheel 时，先运行 `uv venv --python 3.12 "$LAB/app"`，再运行 `uv pip install --python "$LAB/app/bin/python" "$CORE_WHEEL" "$HOST_WHEEL"`。如果分开安装成 uv 工具，请让两个命令各自在 PATH 上可用。

## 预检与接管

以下命令需要逐条核对。`doctor` 和 `upgrade check` 在有警告或状态未知时返回 1，有错误时返回 2。行情缺失与账本缺失需分别处理。发现错误或路径不符时先停止。

```bash
"$OLD" doctor --root "$COPY" --json
"$OLD" backup create --root "$COPY" --output "$OUT/before.zip"
"$OLD" backup verify "$OUT/before.zip"
"$NEW" migrate instance --root "$COPY" --dry-run --json
```

确认目录、数据库版本与条数、绑定文件可用性、回测数量和排除项。若旧 TOML 缺失，先独立核对相对路径，预检与执行时都提供 `--workspace` 和 `--state`。缺库或出现多个候选库时先处理恢复。若目录中只有 `investorch.toml`，且已确认是从未创建账本的新安装，可用 `init --from-config-only` 显式新建账本。

```bash
"$NEW" migrate instance --root "$COPY" --json
"$NEW" migrate portfolio --root "$COPY" --dry-run
```

接管只生成 `core.toml`。原配置、数据库和工作区留在原位。业务字段一致时可重复执行，有冲突时核对 `error.details.diff` 并保留较新的业务设置。绑定的策略文件缺失会影响对应策略复现，其余组合仍可查阅。

| 组合库状态 | 处理方式 |
| --- | --- |
| v6 | 校验后直接继续，无需升级 |
| v1/v2 | 预检安全后运行 `"$NEW" migrate portfolio --root "$COPY"`。显式 `init` 也保留原先自动归档并升级的行为。v1 映射至未分配账户 |
| v3–v5 | 独立核实原执行节点和自动策略已经停止。只有 STOPPED 或 FAILED 可以显式迁移，PREPARED、ACTIVE 或未知状态均会阻断 |
| WAL | 零写入预检可能返回未知或拒绝。停写后在带完整数据库和已提交 WAL 的私有副本上，使用原环境的 SQLite 工具完成检查点并切换至 DELETE 模式，再次预检 |
| 缺失、损坏、路径不明确、版本不支持或投影不一致 | 停止操作，保留现场并检查已校验的备份。不要建空库替代 |

迁移档案详见[持久化说明](Portfolio_Persistence.md)。保留所有原档案。核对最终结果和 `safe` 后再继续。

## 核对两个入口

```bash
"$NEW" doctor --root "$COPY" --json
"$NEW" portfolio list --include-archived --root "$COPY" --json
"$NEW" backup create --root "$COPY" --output "$OUT/core.zip"
"$NEW" backup verify "$OUT/core.zip"
"$NEW" backup restore "$OUT/core.zip" --destination "$OUT/checked"
```

比较两个副本的组合 ID、流水、投影和回测产物。需要宿主时先运行 `"$HOST" doctor --root "$COPY" --json`。若原宿主状态完整，运行一次 `"$HOST" --plain --root "$COPY"` 完成绑定再退出。纯 Core 首次添加宿主时按原 Setup 配置。原来有宿主状态却缺会话库时先恢复。会话格式升级按宿主自己的说明操作。

核对会话与日志、组合关联和技能状态。若要更新内置技能，先保存本地修改，再执行 `"$HOST" --update --root "$COPY"`。绑定后另做[完整备份](Backup_and_Recovery.zh-CN.md)并恢复核对。演练期间不连接实盘。比对通过后再次停写、备份最新原件，在目标实例上重复已验证的步骤，记录切换时间与首笔新操作 ID。

## 回退

- **没有新增流水时**，保留失败实例，换回配套的旧环境与切换前完整副本。核对文件摘要、旧账本和会话后再使用。
- **已有新增流水时**，停止写入并保留两份状态。按末序号和操作 ID 核对切换后的事实，转账要核对两端。优先修复新环境。如果确需回到旧版，先在独立副本上逐笔核对新增流水和宿主文件。直接重放命令可能重复入账。
- **数据库迁移失败时**，保留事务现场和迁移档案。再次尝试前核对备份摘要和 schema。不要手工降低 `user_version` 或覆盖失败实例。

同一虚拟环境中单独执行 `uv pip uninstall investorch-harness` 会保留实例目录和 Core 包。若使用独立工具环境，卸载宿主前请确认已单独安装 Core 命令。
