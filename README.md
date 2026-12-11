# Coding Agent

一个面向学习与实习实践的、Windows-first 的 Python CLI Coding Agent。它默认使用
DeepSeek，也支持其他兼容模型，可以创建项目、理解和修改已有代码、运行命令与测试，并提供多轮交互、
单次开发任务和只读代码审查。支持本地会话恢复、上下文压缩、项目指令、权限规则、
编辑检查点、Skills、Hooks、MCP stdio 工具和只读子代理。

## 环境与安装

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

`run`、`chat` 和 `review` 都支持 `--provider`、`--model` 和 `--base-url`。可在 `.env` 中设置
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
uv run --env-file .env coding-agent chat
uv run --env-file .env coding-agent chat "定位失败测试，先给出原因" --model deepseek-flash --max-steps 30
uv run --env-file .env coding-agent chat --resume
uv run --env-file .env coding-agent chat "继续修复" --resume SESSION_ID
uv run coding-agent sessions
```

`chat` 可选传入第一条消息，支持模型选择参数、`--max-steps` 和 `--auto`。
`--max-steps` 限制每轮的模型步骤数。

- `/help` 显示可用命令。
- `/clear` 清空对话上下文。已写入工作区的文件修改会继续保留。
- `/compact` 使用模型概括旧上下文，保留当前任务和最近完整的工具调用结果。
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

`run` 省略任务文本时会读取一次输入，任务结束后退出。

在 `run` 或 `chat` 中使用 `--auto` 会自动批准模型请求的文件编辑和 shell 命令。

```powershell
uv run --env-file .env coding-agent run "实现需求并运行测试" --auto
```

警告：本项目不是沙箱。命令以当前 Windows 用户权限运行，`--auto` 只应在你信任的
工作区中使用。

要让 Agent 处理另一个项目，先进入目标目录，再显式指定 Agent 项目和本地 env 文件：

```powershell
$agentRoot = "C:\path\to\CodingAgent"
uv run --project $agentRoot --env-file "$agentRoot\.env" coding-agent run
```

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

非 Git 目录会进入 whole-workspace review；此时没有 diff，Agent 使用读取和搜索工具
检查工作区。

## 五个本地工具

1. `list_files`：按深度和数量上限列出文件。
2. `read_file`：按行读取 UTF-8 文本，并返回 SHA-256。
3. `search_text`：优先使用 ripgrep 搜索文本，缺失时回退到 Python 实现。
4. `edit_file`：使用最近读取的 SHA-256 做唯一精确替换或创建新文件，并原子落盘。
5. `run_command`：在工作区目录中运行 shell 命令，流式显示输出，支持超时和进程树取消。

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
每次最多 8 步、180 秒，只有列文件、读取和搜索工具。摘要返回主代理，调用会产生额外模型用量。

MCP 当前提供 stdio 的 tools 能力，子代理当前提供只读调查。后台并行任务、远程 HTTP MCP、
MCP 资源和提示模板以及完整 Claude Code 配置兼容性仍有待扩展。

## 开发与验证

默认测试不访问网络，也不会调用真实 DeepSeek API：

```powershell
uv run pytest -q
uv run ruff check .
uv run ty check
```

真实 API 冒烟测试是显式 opt-in，会产生 API 费用：

```powershell
$env:RUN_LIVE_DEEPSEEK = "1"
uv run --env-file .env pytest -m live tests/test_e2e.py -q
```

测试覆盖 Agent Loop、流式文本与工具参数聚合、路径边界、精确编辑、权限审批、命令
取消、三种 review diff 范围、会话重启恢复、上下文压缩、检查点冲突与中断恢复、权限规则、
技能、Hook、本地 MCP 服务和只读子代理。

## 参与和安全

提交改动前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)，其中列出了本地环境、质量检查
和凭据处理规则。安全漏洞请按 [SECURITY.md](SECURITY.md) 私下报告，不要在公开 Issue
中披露漏洞或密钥。

## 当前限制

- 仅保证 Windows 11。
- 模型接口需要支持 Chat Completions 流式响应和函数调用。
- 没有真正的 OS 沙箱；命令批准是信任边界。
- 上下文依赖按需读取、工具输出上限和步骤上限。
- Git 提交与 Git metadata 由用户管理，文件回滚通过检查点完成。

会话和扩展能力对标 Claude Code 官方文档，具体兼容范围以上述实现为准。
[会话与上下文](https://code.claude.com/docs/en/how-claude-code-works#work-with-sessions) ·
[项目指令](https://code.claude.com/docs/en/memory) · [权限规则](https://code.claude.com/docs/en/permissions) ·
[检查点](https://code.claude.com/docs/en/checkpointing) · [扩展能力](https://code.claude.com/docs/en/features-overview)

## 许可证

本项目以 [Apache-2.0](LICENSE) 许可证发布，版权归 Coding Agent contributors。
