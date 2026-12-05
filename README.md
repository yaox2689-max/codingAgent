# Coding Agent

一个面向学习与实习实践的、Windows-first 的 Python CLI Coding Agent。它使用
DeepSeek 完成单任务 Agent Loop，能够在空目录创建项目、理解和修改已有代码、
运行命令与测试，并提供只读代码审查。

当前版本刻意保持最小：没有 Desktop、MCP、ACP、多 Agent、插件、长期记忆或
Agent 框架。CLI 与 Agent 核心逻辑已分离，但不为尚未出现的扩展提前设计抽象层。

## 环境与安装

- Windows 11
- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- 可用的 DeepSeek API Key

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

## 开发模式

在本仓库根目录中体验：

```powershell
uv run --env-file .env coding-agent run "创建一个带 pytest 的 Python 计算器"
uv run --env-file .env coding-agent run
uv run --env-file .env coding-agent run "修复失败测试" --model deepseek-flash --max-steps 30
```

不传任务文本时，CLI 只读取一次任务输入；它不是持续聊天 REPL。

`--auto` 会自动批准模型请求的文件编辑和 shell 命令：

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

读取普通文件默认允许；读取敏感路径会询问。编辑默认逐次询问，可以在当前任务中
选择 `a` 记住后续编辑批准。shell 命令始终逐次询问，不能批量记住。工作区外路径、
符号链接逃逸和直接写入 `.git` 会被拒绝。

## 工作方式

核心循环只有一条：

```text
用户任务 → DeepSeek → 工具调用 → 本地结果 → DeepSeek → 最终回答
```

文件发生变化后，Agent 会要求运行相关测试、lint 或 build。只有最新编辑之后的验证
命令成功，结果才标记为 verified。由于普通 shell 命令也可能修改工作区，执行命令后
同样需要一次成功验证；否则最多提醒两次后以 unverified 结束。连续三次完全相同的
工具调用会被阻止，整个任务默认最多 30 个模型步骤。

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
取消、三种 review diff 范围，以及“空目录建项目 / 失败后修复 / 只读审查”三条端到端
路径。

## 参与和安全

提交改动前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)，其中列出了本地环境、质量检查
和凭据处理规则。安全漏洞请按 [SECURITY.md](SECURITY.md) 私下报告，不要在公开 Issue
中披露漏洞或密钥。

## 当前限制

- 仅保证 Windows 11。
- 仅支持 DeepSeek，不提供 Provider 注册中心。
- 没有真正的 OS 沙箱；命令批准是信任边界。
- 上下文依赖按需读取、工具输出上限和步骤上限，不做向量索引或自动压缩。
- 不自动提交、回滚或修改 Git metadata。

## 许可证

本项目以 [Apache-2.0](LICENSE) 许可证发布，版权归 Coding Agent contributors。
