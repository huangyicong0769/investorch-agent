# 业务配置

[English](Configuration.md) · [命令参考](CLI.md) · [升级](Upgrade.zh-CN.md)

## 实例与目录

默认目录为 `~/.investorch`。命令行用 `--root /绝对路径` 选择实例，Python 使用 `open_core(root=...)`。全新实例用 `investorch init` 创建，工作区和状态目录可以在初始化时指定。

```bash
ROOT="$(mktemp -d)"
investorch init --root "$ROOT" --workspace research/files --state local/book
investorch config show --root "$ROOT" --json
investorch config schema --json
investorch config set portfolio_tools.default_ledger_limit --value-json 50 --root "$ROOT" --json
investorch config show portfolio_tools.default_ledger_limit --root "$ROOT" --json
investorch config reset portfolio_tools.default_ledger_limit --root "$ROOT" --json
```

`config show` 显示配置文件、解析后的路径和生效值。未初始化时也能用 `config schema` 查询配置约束。`--value-json` 接收一个 JSON 值，路径示例为 `--value-json '"studies/runs"'`。保存前校验整份配置，保留原注释。若读取后文件已被其他进程修改，保存会中止。长期运行的调用方应重新打开实例以采用新默认值。

`core.toml` 使用 `format_version = 1`，只保存业务设置。未写入的字段采用下表默认值。模型、密钥、权限、会话与 MCP 设置由可选宿主管理。常规业务命令不读取 `investorch.toml`。[接管](Upgrade.zh-CN.md)只提取一次旧配置中的业务字段，以后宿主从 Core 读取生效值。

| 字段 | 默认值 | 路径基准或含义 |
| --- | --- | --- |
| `paths.workspace` | `workspace` | 相对实例根目录，保存策略、研究输入和回测结果 |
| `paths.state` | `state` | 相对实例根目录，组合库为其下的 `portfolio.db` |
| `portfolio_tools.default_ledger_limit` | 200 | 正整数，不得超过上限。宿主 Web 视图显式请求 50 条 |
| `portfolio_tools.max_ledger_limit` | 1000 | 单次查询的流水上限 |
| `cnequity.config_path` | `configs/cnequity.toml` | 相对实例根目录，指向单独管理的数据源配置 |
| `backtest.rqalpha_bundle_dir` | `.rqalpha/bundle` | 相对实例根目录，保存原生本地行情 |
| `backtest.artifact_dir` | `backtests` | 相对工作区，每次回测建立独立子目录 |
| `backtest.use_cnequity` | `false` | 使用可选数据源，需要另行安装并配置兼容版本 |
| `backtest.default_initial_cash` | 1000000 | 股票账户初始现金，取有限正数 |
| `backtest.inspect_max_symbols` | 1000 | 单次行情检查的标的数上限 |
| `backtest.max_log_preview_chars` | 32768 | 回执中警告和错误预览的字符数上限 |

实例根目录可以是符号链接。InvestOrch 先解析根目录，再定位各个相对路径。工作区和状态目录也可以使用链接，目标必须位于实际的实例根目录内，彼此独立且不能嵌套。行情和回测路径使用链接时，也按目标位置检查各自的上级目录限制。

避免仅大小写或 Unicode 规范化形式不同的别名及保留文件名。移动目录要先停写，保存完整副本，在独立副本上核对新布局。`config set` 不负责搬迁数据。

可选的 `archive_exclusions` 记录接管时提取的后台任务相对目录。宿主还可通过 Core 登记后续使用过的目录，包括临时覆盖值，保存在 `<state>/workspace-exclusions.json`。请把后台目录与策略、结果、`skills`、`MEMORY.md` 分开。详见[备份范围](Backup_and_Recovery.zh-CN.md)。

## 回测复现

将可信的 RQAlpha 6.4.2 行情包放进配置目录。以新建的默认布局为例，在同一环境中安装引擎后可单独运行 `rqalpha download-bundle -d "$ROOT/.rqalpha"` 联网下载行情。用 `investorch backtest inspect --root "$ROOT" --json` 检查目录和实际覆盖。CNEquity 需另行安装，`investorch --root "$ROOT" data ...` 透传其命令行参数。启用该数据源时无法执行原生行情覆盖检查。

`backtest run --parameters FILE` 接收单次实验的 JSON 对象，键名不带 `backtest.` 前缀。省略或填 `null` 时继承默认值。布尔项使用 JSON 布尔值，费率和成本使用有限 JSON 数值。单次覆盖不会修改持久配置。

| `backtest` 下的运行参数 | 默认值 |
| --- | --- |
| `stock_t1`、`dividend_tax_enabled`、`validate_price` | `true` |
| `price_limit`、`volume_limit`、`inactive_limit`、`pit_tax` | `true` |
| `dividend_reinvestment` | `false` |
| `capital_gain_tax_rate`、`slippage` | 0.0 |
| `stock_min_commission` | 5.0 |
| `stock_commission_multiplier`、`tax_multiplier` | 1.0 |
| `matching_type` | `"current_bar"` |
| `slippage_model` | `"PriceRatioSlippage"` |

撮合以当日日线收盘价为基准，再应用滑点。滑点取值为 [0, 1)，其余费率、成本和乘数均非负。最低佣金设为零后仍有佣金乘数。`pit_tax=false` 使用固定税率，模拟零印花税可设 `tax_multiplier=0`。

每次运行在 `<artifact_dir>/<run_id>` 下保存 `request.json`、`strategy.py`、`execution.log` 和 `diagnostics.json`。请求记录引擎、数据源、策略相对路径、源码 SHA-256 和生效参数。成功后另存 `summary.json`，以及引擎提供的组合、成交、账户、持仓和基准 CSV。行情版本需另行保留。引擎仍从原路径读取策略，请在运行结束前保持源码与行情不变。日志和策略文件可能含私人内容。
