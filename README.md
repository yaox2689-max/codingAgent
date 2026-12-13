# Coding Agent

一个面向学习与实习实践的、Windows-first 的 Python CLI Coding Agent。它默认使用
DeepSeek，也支持其他兼容模型，可以创建项目、理解和修改已有代码、运行命令与测试，并提供多轮交互、
单次开发任务和只读代码审查。支持本地会话恢复、上下文压缩、项目指令、权限规则、
编辑检查点、Skills、Hooks、MCP stdio 工具和只读子代理。

工程实现包括 SHA-256 并发编辑保护、带验证状态的 Agent Loop、原子会话保存与中断恢复、
共享调用预算、Token 用量记录，以及可复现的任务评测。Python 代码定位支持 AST 符号检索和文件大纲。

[架构与设计取舍](docs/architecture.md) · [面试演示与复现步骤](docs/demo.md) · [验证记录](docs/validation.md)

## 在项目目录中直接启动

在 Coding Agent 源码目录执行一次安装：

```powershell
uv tool install --editable .
uv tool update-shell
# 让当前 PowerShell 也立即找到命令
$env:Path = "$(uv tool dir --bin);$env:Path"
coding-agent configure
```

`configure` 使用隐藏输入保存 API Key。已有本仓库 `.env` 时，可以在源码目录用下面一条命令导入，
代替手动输入：

```powershell
uv run --env-file .env coding-agent configure --from-env --provider deepseek
```

之后进入你要处理的项目，直接启动：

```powershell
cd C:\projects\my-project
coding-agent
coding-agent "先了解项目结构和测试方式"
coding-agent --resume
```

不带子命令默认进入多轮聊天；启动时显示当前工作区、模型和会话 ID。工具依赖安装在用户级独立环境中，
Agent 读取的项目指令、权限规则以及会话保存位置属于当前目录。`run`、`chat`、`review` 等显式子命令继续可用。

个人模型配置保存在 Windows 的 `%APPDATA%\coding-agent\config.json`，密钥为本机明文，文件不会写入项目。
环境变量覆盖保存值，CLI 参数覆盖模型及提供方选择。切换提供方不会复用另一个提供方的密钥或模型；
更换自定义接口地址也不会自动带上旧地址的保存密钥。不会自动加载目标项目的 `.env`。
需要更换配置时再次运行 `coding-agent configure`，其他模型可通过 `--provider`、`--model`、`--base-url` 指定。

全局工具及 PATH 的行为见 [uv 工具安装文档](https://docs.astral.sh/uv/guides/tools/#installing-tools)。

## 源码开发环境

- Windows 11
- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- 所选模型提供方的 API Key，本地兼容服务也可使用免密接口

```powershell
uv sync --all-groups
if (!(Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
# 编辑 .env，只在本机填入当前有效的 DeepSeek API Key
uv run --env-file .env coding-agent --help
```

`.env` 已被 Git 忽略，`.env.example` 只保留空占位符。API Key 仍然只从环境变量
读取，uv 负责在启动命令时加载 `.env`，项目不增加 dotenv 运行时依赖。若旧 Key 曾被
粘贴到聊天、日志或其他位置，请先在 DeepSeek 控制台轮换它，再把新值写入本机
`.env`。错误消息不会输出 Provider 原始诊断，以避免意外暴露凭据。

## 选择模型

`run`、`chat`、默认聊天和 `review` 都支持 `--provider`、`--model` 和 `--base-url`。可在 `.env` 中设置
`CODING_AGENT_PROVIDER`、`CODING_AGENT_MODEL` 和 `CODING_AGENT_BASE_URL` 作为默认值，
命令行参数优先。默认提供商为 `deepseek`，默认模型为 `deepseek-flash`。选用其他
提供商时，请用 `--model` 或 `CODING_AGENT_MODEL` 显式指定对应服务的模型 ID。

| `--provider` | API Key 环境变量 | 接入方式 |
| --- | --- | --- |
| `deepseek` | `DEEPSEEK_API_KEY` | DeepSeek 官方接口 |
| `openai` | `OPENAI_API_KEY` | OpenAI 官方接口 |
| `anthropic` | `ANTHROPIC_API_KEY` | Anthropic 官方兼容接口，适合评估 |
| `gemini` | `GEMINI_API_KEY` | Google Gemini 官方兼容接口 |
| `openrouter` | `OPENROUTER_API_KEY` | OpenRouter 官方接口 |
| `ollama` | `OLLAMA_API_KEY`（可选） | 默认连接 `http://localhost:11434/v1` |
| `openai-compatible` | `CODING_AGENT_API_KEY`（可选） | 自定义兼容接口，须设置基础 URL |

只有 `ollama` 和 `openai-compatible` 接受 `--base-url` 或 `CODING_AGENT_BASE_URL`，
其余预设使用固定地址。填写服务的基础 URL，例如 `http://localhost:11434/v1`，客户端会
添加 `/chat/completions`。通过 `openai-compatible` 可接入 LiteLLM、vLLM 或其他云端
网关。使用 Anthropic 的生产环境可优先选用兼容网关。[LiteLLM 网关文档](https://docs.litellm.ai/docs/simple_proxy) ·
[Anthropic 兼容接口文档](https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk)

模型和服务需要同时支持 Chat Completions 流式响应与函数调用，才能使用完整的 Agent
工具。使用其他协议的模型可通过兼容网关接入。客户端复用已有依赖。

```powershell
# 使用 Ollama 上已安装的模型
uv run --env-file .env coding-agent run "说明项目结构" --provider ollama --model qwen3:8b

# 将 my-tool-model 换成 LiteLLM 网关配置的模型名
uv run --env-file .env coding-agent review --provider openai-compatible --model my-tool-model --base-url http://localhost:4000
```

## 多轮交互

在同一终端会话中连续提问、补充要求或继续修改。每轮会把此前的消息和工具结果作为上下文发给所选模型。

```powershell
coding-agent
coding-agent "定位失败测试，先给出原因" --model deepseek-flash --max-steps 30
coding-agent --resume
coding-agent "继续修复" --resume SESSION_ID
coding-agent sessions
```

`chat` 可选传入第一条消息，支持模型选择参数、`--max-steps` 和 `--auto`。
`--max-steps` 限制每轮的模型步骤数。

- `/help` 显示可用命令。
- `/clear` 清空对话上下文。已写入工作区的文件修改会继续保留。
- `/compact` 使用模型概括旧上下文，保留当前任务和最近完整的工具调用结果。
- `/stats` 显示会话累计调用数、工具错误、Token 用量、耗时及压缩次数；清空上下文仍保留统计。
- `/skills` 列出项目技能，`/skill NAME [参数]` 把技能作为当前任务执行。
- `/checkpoints` 列出当前会话的编辑检查点，`/rewind ID` 确认后恢复所选轮次及之后的文件编辑。
- `/exit` 或输入结束（Windows 中按 `Ctrl+Z` 后回车）退出，`Ctrl+C` 取消并退出。

退出时若仍有 Agent 的修改待验证，CLI 会报告状态并返回退出码 `1`。
`run` 和 `chat` 会显示会话 ID，并在每个工具结果和任务结束时原子保存消息及验证状态。
`--resume` 默认选择当前工作区最近的会话，也可指定 ID。恢复沿用保存的提供方、模型及自定义接口地址，
CLI 参数可以覆盖它们。切换提供方时，使用该提供方的 `--model` 或环境变量配置。凭据始终从当前环境读取。
旧版会话默认按 DeepSeek 恢复。同一个会话只能被一个进程打开，涉及编辑的会话恢复后会要求重新验证。
切换提供方、模型或接口地址时，会保留对话及工具结果，清理原服务的专用推理元数据和工具签名。

会话和检查点以明文存放在目标工作区的 `.coding-agent/state/`，目录自带 Git 忽略规则。
经批准读取的文件内容也可能进入会话记录。模型文件工具无法读取或修改该目录。
中断的工具批次会补上中断结果，恢复时要求检查副作用。

默认上下文预算为 180000 字符，包含消息和工具定义。达到预算时自动压缩较早的完整消息组，
也可使用 `--context-budget-chars 120000` 或项目设置调整。预算按字符估算，压缩会调用模型，
并用摘要替换已保存的旧上下文。单条任务或工具交换过大时，会提示调整预算或使用 `/clear`。

检查点覆盖 `edit_file` 修改的 UTF-8 文本文件，每个文件最多 1 MiB。回滚会检查当前文件与
快照是否匹配，发现后续人工修改时报告冲突。回滚事务和待完成编辑可以在重启后恢复。
shell、Hook 和 MCP 的副作用需要通过相应工具自行处理。回滚后必须重新验证。

## 单次开发任务

在本仓库根目录中体验：

```powershell
uv run --env-file .env coding-agent run "创建一个带 pytest 的 Python 计算器"
uv run --env-file .env coding-agent run
uv run --env-file .env coding-agent run "修复失败测试" --model deepseek-flash --max-steps 30
```

`run` 默认以文本模式运行，省略任务时会读取一次输入，任务结束后退出。
只想调查代码或讨论方案时，使用 `coding-agent run "分析修改方案" --read-only`。

在 `run` 或 `chat` 中使用 `--auto` 会自动批准模型请求的文件编辑和 shell 命令。

```powershell
uv run --env-file .env coding-agent run "实现需求并运行测试" --auto
```

警告：本项目不是沙箱。命令以当前 Windows 用户权限运行，`--auto` 只应在你信任的
工作区中使用。

全局安装后，在目标项目目录运行 `coding-agent` 即可。源码调试时也可显式指定 Agent 项目和本地 env 文件：

```powershell
$agentRoot = "C:\path\to\CodingAgent"
uv run --project $agentRoot --env-file "$agentRoot\.env" coding-agent run
```

## 脚本与 CI

`run` 和 `review` 支持 `--output-format json`（只输出一个结果）和 `--output-format jsonl`
（逐行输出事件，最后一行为结果）。这两种模式都不会停下来询问，遇到需人工批准的操作会拒绝。
默认禁用编辑、shell、Hook 和 MCP，项目中的 `allow` 规则也无法重新开启。文本模式可用
`--read-only` 施加相同的工具限制。只读限制针对模型可用的工具，`run` 仍写入本地会话和事件日志。

```powershell
# PowerShell 7。检查进程退出码后再使用报告
$raw = coding-agent review --base main --output-format json
if ($LASTEXITCODE -ne 0) { throw "审查未完成" }
($raw | ConvertFrom-Json).text

# 从标准输入读取多行任务，要求 UTF-8，最多 1,000,000 字节
Get-Content -Raw -Encoding utf8 task.txt | coding-agent run - --output-format jsonl
```

需要自动修改时，仅在可信、隔离的工作区对 `run` 显式使用 `--auto`。它会启用当前用户权限下的
编辑、命令和项目扩展。不要在含凭据的环境中对不受信任的 PR 运行此模式。

```powershell
coding-agent run "修复失败测试" --auto --output-format json --check "uv run pytest -q" --check "uv run ruff check ."
if ($LASTEXITCODE -ne 0) { throw "任务或必需检查失败" }
```

`--check` 可重复传入。模型给出最终回复时，CLI 在工作区根目录按顺序执行这些命令，每条默认限时
120 秒。检查遵守 `run_command` 权限，跳过项目 Hook。首个拒绝、超时或非零退出会阻止成功回复，
返回 `unverified` 和退出码 1。即使模型已自行验证，指定检查仍须全部通过。未指定 `--check` 时，
沿用模型选择验证命令的逻辑。只读模式不能使用 `--check`，结构化输出下须显式配合 `--auto`。

| 结果字段 | 含义 |
| --- | --- |
| `event`、`status`、`exit_code` | 最终事件为 `result`。完成为 `completed`（0），未验证为 `unverified`（1），失败为 `failed`（1 或 2），取消为 `cancelled`（130） |
| `verification`、`checks` | `not_run`、`pending` 或 `passed`，另有指定检查的 `requested` 和 `passed` 数量 |
| `text`、`error_type` | 最终回复或失败摘要，以及可用的异常类型。诊断写入 stderr。参数解析错误直接退出 2 |
| `session_id`、`read_only`、`changed_files`、`metrics` | 会话 ID（审查为 null）、只读标记、文件工具编辑路径和调用统计。外部命令的文件变化需另查 Git |

审查退出码 0 表示审查流程完成，是否有缺陷需查看 `text`。JSONL 进度事件省略工具参数、命令输出和源码，
最终回复仍可能引用项目内容，保存报告时应按项目资料处理。

## 代码审查模式

```powershell
# HEAD 相对的 staged + unstaged 跟踪文件，并包含未忽略的 untracked 文本文件
uv run --env-file .env coding-agent review

# 只审查 index 相对 HEAD 的变化
uv run --env-file .env coding-agent review --staged

# 只审查 merge-base(REF, HEAD)..HEAD 的已提交变化
uv run --env-file .env coding-agent review --base main
```

Review 复用同一个 Agent Loop，但不会向模型暴露 `edit_file`，执行器也会拒绝模型
凭空生成的编辑调用。默认 review 仍可读取、搜索，并在逐次获得用户批准后运行测试。
测试可能生成被 Git 忽略的 `.pytest_cache`、`__pycache__` 等临时文件。

`--staged` 和 `--base` 的 Git diff 是唯一权威版本，因此不会暴露读取、搜索或命令工具，
避免后续证据意外来自不同的脏工作树。敏感文件名会保留在范围摘要中，但内容不会进入
初始模型请求；默认 review 如需读取该文件，仍必须通过敏感读取审批。

从仓库子目录运行时，三种范围都只审查当前目录及其子目录，权限路径也相对当前目录。
非 Git 目录默认进行全工作区审查，Agent 使用读取和搜索工具检查工作区。
显式指定 `--staged` 或 `--base` 时必须能取得对应的 Git 范围，否则在请求模型前失败。

## 本地工具

1. `list_files`：按深度和数量上限列出文件。
2. `read_file`：按行读取 UTF-8 文本，并返回 SHA-256。
3. `search_text`：优先使用 ripgrep 搜索文本，缺失时回退到 Python 实现。
4. `edit_file`：使用最近读取的 SHA-256 做唯一精确替换或创建新文件，并原子落盘。
5. `run_command`：在工作区目录中运行 shell 命令，流式显示输出，支持超时和进程树取消。
6. `get_file_outline`：用 Python AST 返回类、函数、嵌套定义、签名、行号和首行文档，以及文件 SHA-256。
7. `find_symbols`：按名称、路径和文档检索 Python 符号，优先返回名称精确匹配，并遵守逐文件读取权限。

符号分析不执行项目源码。单文件最多分析 256 KiB，每次最多检查文件列表中的 1000 个文件，默认返回 20 条、
最多 50 条搜索结果；输出会标明截断。解析结果按源码内容缓存，文件变化后自动重新解析。
语法错误会在大纲中报告位置，跨文件搜索会跳过无法解析的文件并报告跳过数量。

读取普通文件默认允许，读取敏感路径会询问。编辑默认逐次询问，选择 `a` 可批准
`run` 当前任务或 `chat` 当前轮次内的后续编辑。shell 命令默认逐次询问。工作区外路径、
符号链接逃逸和直接写入 `.git` 会被拒绝。

## 工作方式

核心循环只有一条：

```text
用户任务 → 所选模型 → 工具调用 → 本地结果 → 所选模型 → 最终回答
```

文件发生变化后，Agent 会要求运行相关测试、lint 或 build。只有最新编辑之后的验证
命令成功，结果才标记为 verified。由于普通 shell 命令也可能修改工作区，执行命令后
同样需要一次成功验证；否则最多提醒两次后以 unverified 结束。连续三次完全相同的
工具调用会被阻止，整个任务默认最多 30 个模型步骤。

## 运行指标与预算

```powershell
uv run --env-file .env coding-agent run "分析 Agent Loop 并指出验证状态变化" --max-model-calls 8 --max-output-tokens 2048
uv run coding-agent trace
uv run coding-agent trace SESSION_ID --limit 20
```

`--max-model-calls` 限制每个用户任务的逻辑模型调用数，自动压缩和子代理共享这一预算；
新一轮用户任务重新计数。服务重试属于同一次逻辑调用。`--max-output-tokens` 传给提供方，
限制单次响应的输出预算。达到调用上限后不会再发起新请求，已有消息、指标和待验证状态会保存。
`run`、`chat`、`review` 均支持这两个参数。

Token 统计只累计服务实际返回的 input、output 和 cached input 用量，并显示用量覆盖的调用比例。
部分兼容接口不返回用量，取消或失败的请求也可能已经产生费用，因此这些统计不能当作账单。
计时中父工具可能包含子代理调用时间，model time 与 tool time 不应直接相加作为总耗时。

`trace` 从本地读取 JSON 事件，无需连接模型。日志记录事件类型、工具名、状态、时间和用量，
不记录提示词、源码、工具参数或原始异常正文。单会话最多保留 2 MiB 近期事件，轮换或不完整尾行
会在读取结果中标识。会话正文仍按前述明文规则保存。`review` 只输出本次指标，不创建持久会话。

## 任务评测

`evaluate` 是开发回归工具。日常使用从目标项目目录运行 `coding-agent` 进入交互会话。

```powershell
# 确定性的离线基线，无网络调用
uv run coding-agent evaluate --report reports/baseline.json
uv run coding-agent evaluate --case conflict

# 显式调用真实模型，使用相同任务和独立判定，会产生模型费用
uv run --env-file .env coding-agent evaluate --provider deepseek --case repair --max-model-calls 8 --max-output-tokens 1024 --report reports/deepseek-repair.json
```

每项任务运行在临时工作区，默认最多 12 步、8 次模型调用和 60 秒。可以用 `--case` 多次选择任务，
并用 `--timeout-seconds` 调整超时。真实模型评测必须显式传入 `--provider`，其余模型参数与普通任务相同。

| 场景 | 独立通过条件 |
| --- | --- |
| `create` | 创建 `double` 函数，Agent 成功验证，额外输入检查通过 |
| `repair` | 修复已有函数，Agent 成功验证，额外输入检查通过 |
| `conflict` | 拒绝过期哈希的编辑，重新读取并修复，同时保留注入的并发修改 |
| `review` | 实际读取文件、保持源码不变，指出指定行的空输入除零及处理方法 |

开发任务在 Agent 的成功验证之外，还会运行独立 Python 检查。审查任务采用位置、错误类型与修复建议的
文本启发式判定。报告区分 `offline_baseline` 和 `provider`，记录每项结果、原因、用量和耗时，全部通过时
退出码为 `0`。这些小型场景适合回归和演示，不能据此推断在大型仓库中的任务成功率。

## 项目指令与权限配置

`run` 和 `chat` 自动加载工作区根目录的 `AGENTS.md`、`CLAUDE.md`。读取或搜索子目录时，
对应的同名指令会随工具结果加载。指令按根目录到子目录的顺序提供，仍受读取权限约束。
普通 review 也加载项目指令。Git 范围审查使用选定版本的 diff，并在发送前过滤被权限规则限制的路径。

在目标工作区创建 `.coding-agent/settings.toml`，设置在进程启动时加载。

```toml
context_budget_chars = 180000

[[permissions]]
tool = "run_command"
command = "uv run pytest -q"
action = "allow"

[[permissions]]
tool = "*"
path = "private/*"
action = "deny"

[[permissions]]
tool = "edit_file"
path = "src/*"
action = "ask"
```

规则的 `tool`、`path` 和 `command` 均使用 glob，填写的条件必须同时匹配。路径相对工作区，
使用 `/`，匹配时忽略大小写。命令大小写敏感，按完整 shell 文本匹配。优先级为 deny、ask、
allow，随后使用默认审批行为。`--auto` 仍遵守显式 deny 和 ask。递归搜索会跳过被拒绝或
需要逐文件审批的文件，显式指定文件后可审批搜索。修改 settings.toml 始终需要单次批准。

## Skills、Hooks、MCP 与子代理

技能放在 `.agents/skills/NAME/SKILL.md` 或 `.coding-agent/skills/NAME/SKILL.md`。
同名技能优先使用后一个目录。名称使用字母、数字、`_` 和 `-`。例如创建 `explain/SKILL.md`。

```markdown
---
description: 根据代码解释一个模块
---
读取 $ARGUMENTS，说明它的入口、调用关系和测试方法。
```

`/skill explain src/app.py` 会替换 `$ARGUMENTS`。模型也可以通过 `load_skill` 读取技能。
技能目录只发现一层，正文和项目指令单文件上限均为 64 KiB。技能中的命令须经过正常工具审批。

Hook 配置追加到同一个 settings.toml，支持 `before_tool` 和 `after_tool`。

```toml
[[hooks]]
event = "after_tool"
tool = "edit_file"
command = "uv run ruff format src"
cwd = "."
timeout_seconds = 30
```

Hook 命令经过 `run_command` 权限规则审批，从 stdin 接收 JSON，字段包括 `event`、
`tool_name`、`tool_input` 和 `tool_result`。前置 Hook 失败会阻止工具，后置 Hook 失败会
保留已发生的文件变化并要求重新验证。超时和取消会清理进程树，输出按命令工具的上限截断。
Hook 与 MCP 服务启动时使用系统环境变量。

MCP 配置指定已安装服务的可执行文件和参数。下面使用本机自行提供的 Python stdio 服务路径。

```toml
[mcp_servers.local]
command = "python"
args = ["tools/mcp_server.py"]
cwd = "."
timeout_seconds = 30
```

服务启动通过 `mcp_start` 审批，每次工具调用按展示的 `mcp__...` 名称审批。可在权限规则中
匹配这些名称。客户端支持初始化、分页工具发现和工具调用，每个服务最多 128 个工具，
单条协议消息上限 1 MiB。MCP 结果进入验证流程，服务在退出时清理。

模型可调用 `delegate_task` 将调查交给独立上下文的子代理。子代理使用相同模型和项目权限，
每次最多 8 步、180 秒，提供列文件、读取、搜索和 Python 符号工具。摘要返回主代理，
调用会产生额外模型用量，计入父任务的统计和调用预算。

MCP 当前提供 stdio 的 tools 能力，子代理当前提供只读调查。后台并行任务、远程 HTTP MCP、
MCP 资源和提示模板以及完整 Claude Code 配置兼容性仍有待扩展。

## 开发与验证

默认测试不访问网络，也不会调用真实 DeepSeek API：

```powershell
uv run pytest -q
uv run ruff check .
uv run ty check
uv build
uv run coding-agent evaluate
```

[GitHub Actions](.github/workflows/ci.yml) 在 PR 和推送到 `main` 时使用 Windows 和
Python 3.12、3.13、3.14 运行测试、Ruff、ty 和构建。每个版本在仓库外按锁定的运行时依赖隔离安装
wheel，执行全部离线评测。推送到 `main` 且矩阵通过后，交付任务重新构建并复测待上传的 wheel，
将 wheel、源码包和 `evaluation.json` 保存为 `coding-agent-dist`，可从对应 Actions 运行记录下载。
工作流无需模型密钥，不发布到 PyPI。

真实 API 冒烟测试是显式 opt-in，会产生 API 费用：

```powershell
$env:RUN_LIVE_DEEPSEEK = "1"
uv run --env-file .env pytest -m live tests/test_e2e.py -q
```

测试覆盖 Agent Loop、流式文本与工具参数聚合、路径边界、精确编辑、权限审批、命令
取消、三种 review diff 范围、会话重启恢复、上下文压缩、检查点冲突与中断恢复、权限规则、
技能、Hook、本地 MCP 服务和只读子代理。
新增回归还覆盖共享调用预算、取消后的指标保存、流式 usage、符号权限和评测误报拦截。

## 参与和安全

提交改动前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)，其中列出了本地环境、质量检查
和凭据处理规则。安全漏洞请按 [SECURITY.md](SECURITY.md) 私下报告，不要在公开 Issue
中披露漏洞或密钥。

## 当前限制

- 仅保证 Windows 11。
- 模型接口需要支持 Chat Completions 流式响应和函数调用。
- 没有真正的 OS 沙箱；命令批准是信任边界。
- 上下文依赖按需读取、工具输出上限和步骤上限。
- 结构化符号导航目前支持 Python AST，尚未实现跨语言 LSP、引用与调用图。
- Git 提交与 Git metadata 由用户管理，文件回滚通过检查点完成。

会话和扩展能力对标 Claude Code 官方文档，具体兼容范围以上述实现为准。
[会话与上下文](https://code.claude.com/docs/en/how-claude-code-works#work-with-sessions) ·
[项目指令](https://code.claude.com/docs/en/memory) · [权限规则](https://code.claude.com/docs/en/permissions) ·
[检查点](https://code.claude.com/docs/en/checkpointing) · [扩展能力](https://code.claude.com/docs/en/features-overview)

## 许可证

本项目以 [Apache-2.0](LICENSE) 许可证发布，版权归 Coding Agent contributors。
