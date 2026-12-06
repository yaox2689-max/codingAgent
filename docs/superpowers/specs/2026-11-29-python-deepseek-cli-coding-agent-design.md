# Python + DeepSeek CLI Coding Agent MVP 设计

- 日期：2026-11-29
- 状态：待确认
- 项目阶段：首个可用版本

## 1. 项目意图

这是一个以学习为重要目标的实习项目。首版要亲手实现 Coding Agent 最核心的机制，而不是把它们交给 Agent 框架隐藏起来。

产品只解决三件事：

1. 在空文件夹中从零创建一个可运行、可验证的项目。
2. 浏览、理解并修改已有项目。
3. 审查代码，执行命令和测试，并根据结果继续修正，直到完成或明确说明阻塞原因。

成功标准不是功能数量，而是一条简单、可靠、能被完整解释和测试的闭环：

```text
用户需求
  -> DeepSeek 返回文本或工具调用
  -> 本地权限判断
  -> 执行文件或命令工具
  -> 把真实结果返回 DeepSeek
  -> DeepSeek 继续读取、修改、测试和修正
  -> 验证通过后结束
```

## 2. 范围

### 2.1 当前目标

- 单机、单用户、单进程 CLI。
- MVP 先保证 Windows 11；能自然复用的文件与模型逻辑保持平台无关，但不为尚未测试的 macOS/Linux 承诺兼容。
- 单 Agent、单内存会话、单一 Agent Loop。
- 仅接入 DeepSeek。
- 固定五个本地工具。
- 基础交互式权限确认。
- 普通开发模式和只读代码审查模式。
- 对核心循环、编辑安全、权限边界和命令执行建立自动化测试。

### 2.2 当前不做

- Desktop、Web 服务、守护进程。
- ACP、MCP、插件、Skills、Hooks。
- 多 Agent、Planner、Executor、Reviewer 分工。
- LangChain、LangGraph、PydanticAI 等 Agent 框架。
- 多模型 Provider 注册中心或统一模型网关。
- 会话数据库、长期记忆、断点恢复、事件溯源、事件总线。
- Embedding、向量数据库、RAG、Repo Map、Tree-sitter 索引。
- Git 服务层、测试框架检测器、自动提交、Checkpoint、Undo 系统。
- 权限规则语言、容器沙箱抽象。
- 模糊补丁、多种编辑协议或复杂 Patch DSL。

这些能力只有在真实使用数据证明当前方案不足时才进入后续设计。

## 3. 已考虑的实现路线

### 路线 A：原生 Python + 少量薄依赖，已选择

直接使用模型 SDK，亲手实现 Agent Loop、工具执行、消息历史、权限和验证规则。优点是核心机制透明、容易调试、学习价值高。代价是需要自己处理工具协议、流式聚合和边界错误。

### 路线 B：Agent 框架

使用 LangGraph、PydanticAI 等框架。可以更快获得状态机和工具封装，但最值得学习的部分会变成框架配置，且首版没有复杂工作流需要这些抽象，因此不采用。

### 路线 C：直接调用 HTTP

不使用 SDK，自己处理鉴权、SSE、连接复用和错误协议。依赖最少，但学习重点会从 Coding Agent 偏移到 HTTP 客户端实现，因此不采用。

## 4. 技术选型

| 项目 | 选择 | 当前必要性 |
|---|---|---|
| 语言 | Python 3.12+ | 用户偏好，也是学习目标；异步 IO、文件和子进程标准库足够成熟。 |
| 项目管理 | `uv` | 统一依赖、虚拟环境、构建和 CLI 安装，减少环境问题。 |
| 模型 SDK | `openai` Python SDK | DeepSeek 官方推荐通过 OpenAI 兼容接口接入，避免自行处理 HTTP 和 SSE。 |
| 工具参数 | Pydantic | 同一份模型同时生成 JSON Schema并校验模型返回的不可信参数。 |
| CLI 展示 | Rich | 只负责流式文本、Diff、命令输出和确认提示，不进入 Agent 决策。 |
| CLI 参数 | 标准库 `argparse` | 当前只有两个命令，不需要 Typer。 |
| 异步执行 | `asyncio` | 模型流式响应、命令输出和取消都需要，标准库已经足够。 |
| 文件差异 | 标准库 `difflib` | 生成统一 Diff，不增加第三方 Patch 依赖。 |
| 测试 | pytest、pytest-asyncio | 覆盖异步循环、文件和子进程行为。 |
| 质量检查 | Ruff、ty | 保持代码风格和类型边界清晰；不影响运行时架构。 |

DeepSeek 当前官方文档提供 OpenAI 兼容接口，`base_url` 为 `https://api.deepseek.com`，当前模型包括 `deepseek-flash` 和 `deepseek-v4-pro`。首版默认 `deepseek-flash`，允许通过 `--model` 更换 DeepSeek 模型名，但不做多供应商抽象。[DeepSeek 快速开始](https://api-docs.deepseek.com/)

### 4.1 DeepSeek 首版协议决策

- 使用 Chat Completions API。它的 `messages -> tool_calls -> tool results` 结构最适合直接学习 Agent Loop。
- 首版显式关闭 thinking mode。thinking 与工具同时使用时需要在以后每轮完整回传 `reasoning_content`，遗漏会导致请求失败。先把工具闭环做正确，再将 thinking 作为独立增量加入。[DeepSeek Thinking Mode](https://api-docs.deepseek.com/guides/thinking_mode/)
- 第一阶段先实现非流式调用，验证闭环正确后再实现流式文本和工具参数分片聚合。
- 不使用 Beta strict mode。模型返回的 JSON 参数始终在本地用 Pydantic 校验；无效参数作为工具错误返回模型。[DeepSeek Tool Calls](https://api-docs.deepseek.com/guides/tool_calls/)
- 不使用动态工具加载。只有五个工具，动态加载只会增加协议状态。
- `DEEPSEEK_API_KEY` 只从环境变量读取，不写入项目配置或日志。

## 5. 核心架构

```text
┌──────────────── CLI / TerminalIO ────────────────┐
│ 参数、输出、Diff、审批、Ctrl+C                    │
└──────────────────────┬───────────────────────────┘
                       │ AgentIO
┌──────────────────────▼───────────────────────────┐
│                  Agent Loop                      │
│ 消息历史、步数、重复检测、修改/验证状态           │
└─────────────┬──────────────┬─────────────────────┘
              │              │
       DeepSeekClient    Context / Permission
                             │
                       Tool Dispatcher
               ┌────────┬────────┬────────┬────────┐
              list     read    search    edit     command
               └─────────────────┬─────────────────┘
                                 │
                              Workspace
```

系统只有一个进程、一个循环和一个固定工具表。CLI 与 Agent 核心通过一个很小的 IO 协议隔离：

```python
class AgentIO(Protocol):
    async def write_text(self, text: str) -> None: ...
    async def show_tool_call(self, call: ToolCall) -> None: ...
    async def show_tool_result(self, result: ToolResult) -> None: ...
    async def approve(self, request: ApprovalRequest) -> bool: ...
```

这个边界的当前价值是让 Agent Loop 可以用 Fake IO 自动测试。它不是事件系统，也不为 Desktop 预先设计。

模型调用保留一个同样很薄的测试注入点：

```python
class ChatModel(Protocol):
    async def complete(
        self,
        messages: list[dict],
        tools: list[dict],
    ) -> AssistantTurn: ...
```

生产环境只有 `DeepSeekClient`。测试注入 `FakeModel`，因此可以在不消耗 API 的情况下精确测试循环。只有真正接入第二个模型时，才重新评估是否需要 Provider 抽象。

## 6. Agent Loop

```python
messages = [system_prompt, workspace_summary, user_request]
state = AgentState()

for step in range(max_steps):
    response = await deepseek.complete(messages, available_tools)
    messages.append(response.assistant_message)

    if not response.tool_calls:
        if state.changed_after_last_verification:
            if state.verification_reminders < 2:
                messages.append(verification_reminder)
                state.verification_reminders += 1
                continue
            return finish_as_unverified(response.text, state)
        return finish_successfully(response.text, state)

    for call in response.tool_calls:
        if state.is_third_identical_call(call):
            result = ToolResult.error("repeated identical call")
        else:
            result = await execute_with_permission(call)
        messages.append(result.as_tool_message(call.id))

raise MaxStepsExceeded(max_steps)
```

### 6.1 必须遵守的循环规则

- 多个工具调用按顺序执行，保证文件状态确定，不做并行工具执行。
- 工具参数错误、权限拒绝、文件匹配失败、命令失败都转换为 `tool` 结果，交给模型修正，不让进程直接崩溃。
- 相同工具与相同参数连续出现三次时，返回循环错误并阻止继续执行该调用。
- 默认最多 30 个模型步骤。
- 修改文件后，只有最近一次修改之后成功执行过 `purpose="verify"` 的命令，才能标记为已验证完成。
- 若提醒两次后仍无法验证，可以结束，但最终必须明确显示“修改未验证”和原因，不能宣称成功。
- Ctrl+C 取消当前模型请求和正在运行的子进程，然后返回终端，不留下后台命令。
- 429、500、503、504 和临时网络错误最多重试三次，使用简单指数退避加少量随机抖动。400、401、402、422 不自动重试。[DeepSeek 错误码](https://api-docs.deepseek.com/quick_start/error_codes/)

Aider 的核心循环同样把编辑、Lint、测试错误重新反馈给模型，并限制反思次数；本方案只保留这一可靠性机制，不复制其完整架构。[Aider `base_coder.py`](https://github.com/Aider-AI/aider/blob/main/aider/coders/base_coder.py)

## 7. 固定的五个工具

### 7.1 `list_files`

用途是了解目录结构。

输入：

- `path`，默认 `.`
- `max_depth`，默认 4
- `max_results`，默认 500

行为：

- Git 仓库优先使用 `git ls-files --cached --others --exclude-standard`，自然遵守 `.gitignore`。
- 非 Git 或 Git 不可用时使用 `os.scandir`，跳过 `.git`、`.venv`、`node_modules`、缓存和常见构建目录。
- 不跟随会逃出工作区的符号链接。

### 7.2 `read_file`

用途是按需读取文本，不把整个仓库塞入上下文。

输入：

- `path`
- `start_line`，默认 1
- `end_line`，可选

结果包括带行号的内容、文件总行数、是否截断和原始字节的 SHA-256。单次最多返回 400 行或 64 KiB。二进制文件拒绝读取并返回说明。

### 7.3 `search_text`

用途是按符号、错误信息或文本模式定位代码。

输入：

- `pattern`
- `path`，默认 `.`
- `glob`，可选
- `max_results`，默认 100

优先调用 `rg`。系统没有 `rg` 时使用 Python 文本扫描降级。结果包含文件、行号和匹配行；达到上限时明确标记截断。

### 7.4 `edit_file`

用途是创建文件或进行一次可验证的精确替换。

输入：

- `path`
- `old_text`
- `new_text`
- `expected_sha256`，编辑已有文件时必填

规则：

- 文件不存在且 `old_text` 为空时创建文件。
- 已有文件中 `old_text` 必须恰好出现一次。
- 零次或多次匹配都不写文件，并返回错误和附近真实代码。
- 当前文件哈希与 `expected_sha256` 不一致时拒绝写入，要求模型重新读取。
- 先在内存中生成新内容和 Diff，再通过同目录临时文件与 `os.replace` 原子写入。
- 成功后返回实际 unified diff 和新 SHA-256。
- 不做模糊匹配，不自动猜测缩进，不同时提供 `apply_patch`。

Aider 的 SEARCH/REPLACE 编辑同样以已有内容为锚点，失败后把真实代码反馈给模型。本方案采用其核心思路，但明确删除生产级模糊匹配兼容逻辑。[Aider `editblock_coder.py`](https://github.com/Aider-AI/aider/blob/main/aider/coders/editblock_coder.py)

### 7.5 `run_command`

用途是检查环境、运行程序、安装依赖、执行测试、Lint、构建和 Git 查询。

输入：

- `command`
- `cwd`，默认工作区根目录
- `timeout_seconds`，默认 120，最大 900
- `purpose`，只能是 `inspect` 或 `verify`

行为：

- 命令在系统 shell 中运行，stdout/stderr 实时显示给用户。
- 返回退出码、耗时和是否超时。
- 传给模型的输出最多 40 KiB，保留头尾并插入明确的截断标记；用户终端仍能看到实时输出。
- 超时或 Ctrl+C 时终止整个子进程树。
- Git、测试、Lint、构建不建立专用工具，全部复用这个工具。

Cline 等 Coding Agent 的核心能力也可归并为读取、搜索、编辑和执行命令；首版只额外保留目录浏览，不复制更大的工具目录。[Cline Tools Reference](https://github.com/cline/cline/blob/main/docs/tools-reference/all-cline-tools.mdx)

## 8. 上下文管理

DeepSeek API 是无状态的，客户端必须在每次请求中重发需要的历史，因此消息历史属于当前核心，而不是未来扩展。[DeepSeek 多轮对话](https://api-docs.deepseek.com/guides/multi_round_chat/)

首版的上下文管理只做四件事：

1. 启动时提供工作区绝对路径、是否为空、顶层文件和简短 Git 状态，不预读整个仓库。
2. 模型通过 `list_files -> search_text -> read_file` 主动探索。
3. 所有文件、搜索和命令结果都有硬上限及截断标记。
4. 会话最多 30 步；达到服务上下文限制时明确结束并报告，而不是静默丢弃消息。

首版不做自动摘要。当前两个 DeepSeek 模型官方标称上下文为 1M，配合工具输出上限和步骤上限，足以先验证真实场景。只有端到端测试或实际使用证明仍会溢出时，才增加“保留目标与最近消息、总结旧观察”的压缩机制。[DeepSeek 模型与定价](https://api-docs.deepseek.com/quick_start/pricing/)

Continue 当前也推荐 Agent 使用文件浏览和搜索工具理解代码库，而不是依赖旧的全库上下文提供器；这支持首版不做代码索引。[Continue Codebase Awareness](https://docs.continue.dev/guides/codebase-documentation-awareness)

## 9. 权限与边界

权限只有三个结果：`allow`、`ask`、`deny`。

| 操作 | 默认结果 |
|---|---|
| 工作区内列目录、搜索、读取普通代码 | allow |
| 读取 `.env`、私钥、凭证等敏感文件 | ask，并显示警告 |
| `edit_file` | ask |
| `run_command` | ask |
| 访问工作区外路径 | deny |
| 通过符号链接逃逸工作区 | deny |
| 通过 `edit_file` 直接修改 `.git` | deny |

批准只保存在当前进程。文件编辑可选择“仅本次”或“允许本任务后续所有 `edit_file`”；敏感文件读取和 shell 命令只支持逐次批准，避免一次低风险命令意外授权后续任意命令。不写权限配置文件，不建立命令前缀规则或权限 DSL。

`--auto` 只跳过 `ask`，不能绕过工具层的 `deny`。启动时必须提示，它会以当前操作系统用户权限执行命令。

这只是应用层的确认与路径检查，不是操作系统沙箱。shell 命令本身仍可能读取或修改工作区外内容，因此首版只适用于用户信任的本地仓库。不能把它宣传成针对恶意仓库的安全隔离。

Continue 也采用读取类工具允许、写入和 Bash 询问、危险能力排除的简单策略；首版不需要更复杂的权限系统。[Continue Tool Permissions](https://docs.continue.dev/cli/tool-permissions)

## 10. 两种运行模式

### 10.1 开发模式

示例：

```bash
coding-agent run "在当前空目录创建一个带测试的 FastAPI 项目"
coding-agent run
```

未传需求时进入简单交互输入。同一进程内保留消息历史，退出后不恢复。

这里的“交互输入”只表示从终端读取一次任务。Agent 完成该任务后进程退出，首版不实现可以连续提交多个任务的 REPL。任务执行期间产生的全部模型和工具消息仍保存在内存中。

空目录流程：

```text
识别空目录
  -> 询问模型
  -> 创建最小文件
  -> 安装依赖或执行项目命令，经用户批准
  -> 运行测试
  -> 读取失败输出
  -> 精确修改
  -> 再次测试
  -> 汇总文件和验证结果
```

已有项目流程：

```text
列出文件与 Git 状态
  -> 搜索入口、符号或错误
  -> 按行读取相关文件
  -> 精确编辑
  -> 运行相关测试/Lint/构建
  -> 根据真实结果继续修正
  -> 验证后总结
```

### 10.2 Review 模式

示例：

```bash
coding-agent review
coding-agent review --staged
coding-agent review --base main
```

Review 复用同一个 Agent Loop，不建立独立审查引擎。差异只有：

- 从暴露给模型的工具列表中移除 `edit_file`。
- 工具执行器同时以 Review 模式运行，即使模型凭空生成未暴露的 `edit_file` 调用也必须拒绝，不能只依赖工具列表或提示词。
- 使用专门 Review prompt，要求优先报告真实缺陷、回归风险和缺失测试。
- 输出必须包含严重程度、文件、行号、影响和修复建议。
- 可以读取和搜索代码，也可以在用户批准后运行测试。
- 没有发现问题时明确说明，不用凑数量。

三种调用的范围固定如下，不能混用：

- `coding-agent review`：审查相对 `HEAD` 的 staged 与 unstaged 跟踪文件，并把未被忽略的 untracked 文本文件作为新增文件纳入。
- `coding-agent review --staged`：只审查 index 相对 `HEAD` 的差异，不包含 unstaged 或 untracked 文件。
- `coding-agent review --base REF`：只审查 `merge-base(REF, HEAD)..HEAD` 的已提交差异，不混入当前工作区修改。

Review 的“只读”含义是 Agent 不具备 `edit_file`，且验收前后所有 Git 跟踪文件内容保持不变。经用户批准的测试可以生成 `.pytest_cache`、`__pycache__` 等被忽略的临时文件；首版不为严格零文件系统变化引入副本或容器。

## 11. 目录结构与模块必要性

```text
pyproject.toml
README.md
src/
└── coding_agent/
    ├── __init__.py
    ├── cli.py
    ├── agent.py
    ├── deepseek.py
    ├── context.py
    ├── workspace.py
    ├── permissions.py
    ├── prompts.py
    └── tools/
        ├── __init__.py
        ├── files.py
        ├── search.py
        └── command.py
tests/
├── test_agent.py
├── test_deepseek.py
├── test_files.py
├── test_search.py
├── test_command.py
├── test_permissions.py
└── fixtures/
```

| 模块 | 当前必须存在的原因 | 主要学习内容 |
|---|---|---|
| `cli.py` | 参数、终端输出和人工批准不应混入核心循环。 | CLI 边界、异步取消、用户交互。 |
| `agent.py` | 保存唯一 Agent Loop 和最小运行状态。 | Tool-calling Agent 的本质、终止条件、自修正。 |
| `deepseek.py` | 隔离 OpenAI 兼容响应、错误重试和之后的流式分片聚合。 | 模型 API、tool calls、SSE。 |
| `context.py` | DeepSeek 无状态，历史构造和工具输出上限需要集中测试。 | 上下文预算、信息选择。 |
| `workspace.py` | 五个工具必须共享同一套规范化路径和工作区边界。 | 路径遍历、符号链接、跨平台文件系统。 |
| `permissions.py` | 写文件和命令是副作用，审批策略必须独立测试。 | 最小权限、安全边界。 |
| `prompts.py` | 开发与 Review 的行为规则不同，提示词是产品逻辑。 | 提示词约束与工具行为的关系。 |
| `tools/__init__.py` | 固定保存五个 Schema 与简单 `match` 分发。 | JSON Schema、输入校验、错误返回。 |
| `tools/files.py` | 目录、读取和编辑共享文件编码、哈希与原子写逻辑。 | 安全文件编辑、Diff、并发修改检测。 |
| `tools/search.py` | 搜索有独立的结果格式、上限与 `rg` 降级。 | 大仓库按需探索。 |
| `tools/command.py` | 子进程、超时、输出流和进程树取消复杂且高风险。 | 异步进程控制、资源限制。 |

当前不创建 `config.py`、`models.py`、`review.py`、`events.py`、`providers/` 或 `plugins/`。配置直接来自 CLI 和环境变量；少量数据类放在使用它们的模块中。

## 12. 开发顺序

每一步都应保持测试通过，并产出一个可以手动演示的结果。

### 第 1 步：项目骨架和一次模型调用

- 使用 `uv` 创建单包项目和 `coding-agent` 命令入口。
- 接入 `DEEPSEEK_API_KEY`、`https://api.deepseek.com` 和 `deepseek-flash`。
- 完成一次非流式普通对话。

学习目标：理解 SDK、消息角色、环境变量和错误响应。

### 第 2 步：FakeModel 和最小 Agent Loop

- 定义极薄的 `ChatModel` 与 `AgentIO` Protocol。
- 用脚本化 FakeModel 测试“工具调用 -> 工具结果 -> 最终文本”。
- 加入最大步数和重复调用保护。

学习目标：不依赖真实 API 理解 Agent Loop。

### 第 3 步：工作区与三个只读工具

- 实现安全路径解析、`list_files`、`read_file`、`search_text`。
- 覆盖路径穿越、符号链接逃逸、二进制、截断和搜索降级测试。

学习目标：Agent 如何逐步建立代码库认知。

### 第 4 步：可靠文件编辑

- 实现精确 SEARCH/REPLACE、创建文件、哈希校验、原子写入和 Diff。
- 覆盖零匹配、多匹配、陈旧哈希和写入失败。

学习目标：让模型生成的修改变成可验证的确定性操作。

### 第 5 步：命令执行与权限

- 实现命令实时输出、超时、进程树终止和结果截断。
- 接入 `allow / ask / deny`、会话内批准和 `--auto` 警告。

学习目标：副作用控制和异步子进程管理。

### 第 6 步：自主修正和验证门槛

- 将工具错误和命令失败反馈模型。
- 记录最近编辑与最近成功验证。
- 阻止“改完但没测试”被标记为成功。

学习目标：Coding Agent 从聊天机器人变成执行闭环的关键差异。

### 第 7 步：Review 模式

- 移除编辑工具，加入 Review prompt 和结构化 findings。
- 支持工作区、staged diff 和 base diff。

学习目标：同一循环如何通过工具能力和任务约束复用。

### 第 8 步：流式体验

- 聚合 DeepSeek 文本和 tool-call arguments 的流式分片。
- 确保 Ctrl+C 能取消流和命令。

学习目标：SSE、增量 JSON 和终端体验。

### 第 9 步：端到端验收

- FakeModel E2E 默认运行，不产生 API 成本。
- 真实 DeepSeek 测试以 `pytest -m live` 或独立脚本显式启用。
- 记录失败案例，只有出现重复问题才增加架构能力。

## 13. MVP 验收标准

### 能力验收

1. 在临时空目录中，根据自然语言创建一个小型 Python 项目，安装依赖后测试通过。
2. 在带已知缺陷的测试仓库中，Agent 能搜索相关代码、修改、运行失败测试、继续修正并最终通过。
3. Review 模式能对一个有缺陷的 diff 给出带文件和行号的 findings，并且文件系统没有变化。

### 可靠性验收

1. 工作区外路径、符号链接逃逸和 `.git` 直接编辑被拒绝。
2. 陈旧哈希、零匹配和多匹配不会修改文件。
3. 无效工具 JSON、命令失败和权限拒绝不会导致 CLI 崩溃，模型能获得错误结果。
4. 命令超时或 Ctrl+C 后没有残留子进程。
5. 最新编辑未通过验证时，最终结果不会声称成功。
6. 超长文件、搜索和命令输出不会无限进入模型上下文。

### 可学习性验收

- 新读者可以从 `agent.py` 顺序读完完整 Agent Loop。
- 每个工具都能独立测试，不需要启动模型。
- 除 Pydantic 数据模型外，没有继承层次或自动注册魔法。
- README 能用一张流程图解释一次完整任务如何执行。

## 14. 已知限制和后续触发条件

- 权限确认不是 OS 沙箱，不能安全运行恶意仓库。只有产生真实的隔离需求时才评估容器方案。
- MVP 只在 Windows 11 验收。需要正式支持 macOS/Linux 时，再增加对应 shell、信号、进程组、符号链接和 CI 测试，不提前建立平台适配框架。
- 会话只存在于内存，退出即丢失。只有用户明确需要恢复长任务时才设计持久化。
- 首版关闭 thinking，可能牺牲复杂任务质量。工具循环稳定后，以对照测试决定是否启用并实现 `reasoning_content` 回传。
- 没有代码索引，大型单体仓库可能探索较慢。只有 E2E 数据证明搜索和按需读取不足时才评估 Repo Map 或语法索引。
- 精确编辑要求模型引用唯一旧文本，可能需要重新读取和重试。只有失败率成为主要瓶颈时才考虑更强编辑协议。
- `--auto` 会以当前用户权限执行模型提出的 shell 命令，风险必须在 CLI 中明确展示。

## 15. 本设计自行作出的决策

以下是基于 KISS、YAGNI 和学习目标作出的方案决策，不应被理解为用户已经单独指定：

- 默认模型选择 `deepseek-flash`，而不是 `deepseek-v4-pro`。
- 首版使用 Chat Completions，并关闭 thinking。
- CLI 使用 `argparse`，运行时薄依赖仅为 `openai`、Pydantic 和 Rich。
- 文件编辑采用带 SHA-256 的唯一精确替换。
- 首版不自动总结上下文，依赖按需探索、结果上限和 30 步上限。
- Review 复用 Agent Loop，不创建独立 Review 模块。
- 先非流式完成正确闭环，再增加流式体验。
- MVP 只保证 Windows 11；无参数 `run` 是单任务输入，不是持续 REPL。
- Review 的 Diff 范围和“只读”含义按第 10.2 节的规则固定。
- shell 命令始终逐次批准；只有文件编辑提供本任务内的批量批准。

