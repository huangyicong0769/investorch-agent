# 离线备份与恢复

[English](Backup_and_Recovery.md) · [升级与回退](Upgrade.zh-CN.md)

**先停止所有写入者。** 关闭 Web、终端客户端、脚本和后台任务，直到备份完成。ZIP 未加密，请私下保管。升级前另存一份停写后的完整实例目录。

## 选择备份范围

| 内容 | `investorch backup create` | `investorch-agent backup create` |
| --- | --- | --- |
| `core.toml`、`portfolio.db` 和自定义目录布局 | 包含 | 包含一次 |
| 工作区策略、研究输入与结果 | 包含 | 包含 |
| 回测产物 | 默认包含，可用 `--exclude-artifacts` 排除 | 同左 |
| `sessions.db`、会话日志、`skills.json`、已安装的技能、`MEMORY.md`、宿主标记 | 排除 | 包含已有内容，必需宿主文件缺失时停止 |
| `investorch.toml` 和 `mcp.toml` | 排除 | 默认只保存脱敏宿主配置。显式加 `--include-sensitive-config` 才包含宿主原始配置与 MCP 文件 |
| 行情、数据源配置、后台任务、运行日志、符号链接、迁移档案 | 排除 | 排除 |

工作区、状态目录或回测目录使用符号链接时，备份会在归档内的 `core.toml` 副本中记录解析后的相对路径，保留原实例配置。恢复时会创建普通目录。备份会跳过工作区中的普通链接。如果数据库等必需文件本身是链接，请在停写后的独立副本中将它们替换为实际文件，再从副本创建备份。

请另存数据源凭据、行情版本和 `<state>/migration-archives`。接管过程和宿主会记录自定义后台任务目录。若它们与业务路径冲突，先核对路径再备份。工作文件、策略源码、回测结果中的日志和会话内容仍可能含私人信息。

## 业务备份

下例的 `ROOT` 是已初始化并停写的实例绝对路径。备份文件须在实例之外，目标文件不能已存在，父目录须存在。

```bash
SAVE="$(mktemp -d)"
investorch backup create --root "$ROOT" --output "$SAVE/business.zip"
investorch backup verify "$SAVE/business.zip"
investorch backup restore "$SAVE/business.zip" --destination "$SAVE/recovered"
investorch portfolio list --include-archived --root "$SAVE/recovered" --json
```

创建结果包含 `path` 和 `manifest`。核对 `format_version=2`、`scope=core`、`layout`、`excluded` 排除清单和 `warnings`。若需保留对话，使用下面的完整备份命令。

## 完整实例备份

须已安装宿主且实例中有完整宿主状态。先确定是否确实需要在未加密的压缩包中保留敏感配置。下例采用默认脱敏设置。

```bash
SAVE="$(mktemp -d)"
investorch-agent backup create --root "$ROOT" --output "$SAVE/full.zip"
investorch backup verify "$SAVE/full.zip"
investorch backup restore "$SAVE/full.zip" --destination "$SAVE/recovered"
investorch-agent doctor --root "$SAVE/recovered" --json
```

确认 `scope=full`。从单独保管的安全副本补齐凭据。打开客户端前核对会话 ID、组合关联、会话日志、自定义与禁用的技能、记忆和工作区文件。脱敏恢复后，模型配置补齐前可能出现连接配置警告。

## 恢复 0.3.3 旧档

`investorch backup verify "$ARCHIVE"` 可以校验没有 scope 字段的 v1 归档。选择全新或空目录，执行 `investorch backup restore "$ARCHIVE" --destination "$NEW_ROOT"`。旧布局包含两库路径，请查看文件清单以确定实际备份内容。旧档可能缺少敏感配置、行情或回测结果。先用对应旧版本检查恢复副本，或按[升级指南](Upgrade.zh-CN.md)运行 `investorch migrate instance --root "$NEW_ROOT" --dry-run --json`。恢复本身不会接管实例或升级数据库。

## 核对恢复结果

1. 比较组合 ID、币种、现金、持仓数量与成本、流水总数和最近几笔操作 ID。转账核对两端。确认策略绑定并用 `backtest show` 打开一次已存回测。
2. 运行 `investorch doctor --root "$NEW_ROOT" --json`，逐项查看警告或缺失的资料。行情覆盖需要单独验证。文件摘要校验无法确认外部连通性或数据完整覆盖。
3. 保留原始实例与出错现场，核对一致后再启用恢复目录。如果备份后已有新流水，先保存并核对这些事实，再恢复使用。

创建程序在有 `lsof` 时检查打开的写入文件，先将离线 SQLite 数据库和 WAL 复制到私有临时目录，在副本上使用 SQLite 备份接口。发布新文件前检查来源变动并校验临时归档。校验覆盖成员名称、大小、SHA-256 和记录的数据库版本。v2 另查备份范围、必需文件和 v6 组合库结构。恢复先在私有暂存目录完成验证，拒绝覆盖非空目录。内置摘要不能证明归档来源，请独立保存可信副本。
