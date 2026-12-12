# 演示与复现

目标是在已有项目中展示 Agent 的实际使用，再用离线评测说明内部机制。

## 1. 一次安装与配置

在仓库根目录执行：

```powershell
uv tool install --editable .
uv tool update-shell
$env:Path = "$(uv tool dir --bin);$env:Path"
coding-agent configure
```

如果 `.env` 中已经有模型配置，可用 `uv run --env-file .env coding-agent configure --from-env --provider deepseek`
代替交互配置。配置保存到个人目录，一次设置后可供不同项目使用。

## 2. 在另一个项目中启动

```powershell
cd C:\projects\my-project
coding-agent
```

启动信息会显示该项目的 `Workspace`、模型和会话 ID。在 `You:` 后输入：

```text
先读取这个项目的指令和目录，说明入口、模块关系和测试方式。
定位一个可以改进的问题，结合代码说明原因。
按刚才的方案修改，并运行相关测试。
/stats
/exit
```

Agent 会显示工具调用，并按项目权限询问文件编辑和命令执行。退出后，从同一项目恢复：

```powershell
coding-agent --resume
coding-agent sessions
coding-agent trace --limit 15
```

也可以用 `coding-agent "先了解这个项目"` 直接发起第一条任务。全局工具使用独立环境，项目自己的测试和命令仍由工具在
当前项目目录执行。使用 API 前应确认个人配置和所选模型正常；此流程会把经工具读取的项目内容发送给所选模型。

## 3. 用离线评测解释内部机制

```powershell
coding-agent evaluate --report reports/baseline.json
```

报告的 `mode` 应为 `offline_baseline`，四个场景应全部通过。`conflict` 场景会出现一次预期的工具错误：
首次编辑因文件哈希过期被拒绝，随后重新读取、完成修复并保留并发注释。报告中的工具错误数可以说明恢复路径确实执行过。

查看机器可读结果：

```powershell
$baseline = Get-Content reports/baseline.json -Raw | ConvertFrom-Json
$baseline.summary
$baseline.cases | Select-Object id, success, reason, duration_seconds
$baseline.cases | Where-Object id -eq conflict | Select-Object -ExpandProperty metrics
```

这些结果验证执行框架。面试中应明确说明确定性脚本负责选择工具，不能把该成绩描述为真实模型成功率。

## 4. 完整工程检查

```powershell
uv run pytest -q
uv run ruff check .
uv run ty check
uv build
```

默认不访问模型服务，真实 API 测试按需启用。Windows 环境应通过 `uv run` 执行，让子进程使用已安装的 CLI 和 Python 环境。
先确认全套检查通过，再引用自己的运行结果；不要直接复制某次测试数量或 CI 状态。

## 5. 固定任务的真实模型评测

确认本地 `.env` 中配置了有效凭据，然后使用有界调用运行同一场景：

```powershell
uv run --env-file .env coding-agent evaluate --provider deepseek --case repair --max-model-calls 8 --max-output-tokens 1024 --timeout-seconds 60 --report reports/provider-repair.json
```

真实评测会产生模型用量，超时或未满足独立检查时返回非零退出码。报告的 `mode` 应为 `provider`。
保留实际模型名、参数、成功与失败原因，便于解释结果。

在目标项目中展示结构化导航和会话：

```powershell
coding-agent "使用符号工具定位项目中的关键类或函数，再读取代码并解释它们的关系" --max-model-calls 6 --max-output-tokens 2048
```

在交互会话输入：

```text
/stats
/exit
```

然后查看记录并恢复会话：

```powershell
coding-agent sessions
coding-agent trace --limit 15
coding-agent --resume --max-model-calls 6
```

展示 `find_symbols` 的结构化位置、`get_file_outline` 的签名和行号，以及 trace 中没有原始提示词或源码的事件字段。
会话正文与检查点保存在 `.coding-agent/state/`，该目录自带忽略规则。

## 6. 建议讲解的技术点

| 面试问题 | 可展示的实现证据 |
| --- | --- |
| 如何防止覆盖人工修改？ | `tools/files.py` 的读哈希和写前检查，`conflict` 场景及检查点冲突测试 |
| 如何判断 Agent 完成任务？ | `agent.py` 的待验证状态、工具证据、提醒上限，评测的额外参考检查 |
| 中断后如何恢复？ | `sessions.py` 的原子替换与单进程锁，工具结果修复，检查点事务恢复测试 |
| 如何限制成本？ | 共享 `ModelTelemetry` 覆盖压缩与子代理，输出预算、调用上限和用量覆盖统计 |
| 怎样扩展模型和工具？ | `ChatModel` / `AgentIO` 协议、兼容适配器、工具注册与 Pydantic 输入模型 |
| 权限的边界在哪里？ | 逐命令与逐路径规则、敏感读取、递归符号权限测试，以及当前用户权限执行的限制 |
| 测试是否只模拟模型？ | 模型可替换；文件、原子保存、子进程、Hook、MCP 与独立参考检查执行真实逻辑 |

可以把项目介绍为：“使用 Python 实现可恢复的 CLI 编程 Agent，支持多提供方工具调用、分层权限与文件检查点；
通过验证状态机、共享调用预算和隔离任务评测，追踪完成依据与运行开销。”

涉及效果和性能时，请使用自己的真实报告。当前代码导航支持 Python AST，审查评测采用启发式，小型任务集仍需要扩大。
