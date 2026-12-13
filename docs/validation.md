# 验证记录

## 2026-12-13 脚本模式、指定检查与构建交付

本地 Windows，uv 0.13.10，使用 `uv.lock` 和独立的 Python 环境。与上次全量回归相比新增 28 项通过的测试。

| Python | pytest | Ruff、ty | 源码包及 wheel | 隔离安装 wheel 后的离线评测 |
| --- | --- | --- | --- | --- |
| 3.12.0 | 332 通过，1 跳过 | 通过 | 通过 | 4/4 |
| 3.13.18 | 332 通过，1 跳过 | 通过 | 通过 | 4/4 |
| 3.14.10 | 332 通过，1 跳过 | 通过 | 通过 | 4/4 |

每个环境都关闭了真实 DeepSeek 用例。首次受限环境运行时，Windows 拒绝 `tasklist` 和目录联接操作，
导致 11 项进程、权限和工作区测试失败。上表为正常本机权限下完整重跑的结果，测试没有因此放宽或跳过。
3.13 和 3.14 的独立安装初次缺少离线依赖索引，按 CI 使用锁定约束安装后评测通过。

- 命令行回归覆盖无交互审批、权限规则、工具限制、UTF-8 输入、失败与取消状态、最终检查顺序和 Git 子目录范围。
- 使用本地临时 HTTP 服务模拟兼容接口的流式回复，通过实际 CLI 进程验证 `run -`、`review`、JSON 和 JSONL。
  第二条指定检查失败时最终状态为 `unverified`，进程退出码为 1。
- 检查了工作流 YAML、任务依赖与复用步骤。三个 wheel 内的 Python 源文件均与工作区一致，
  wheel 和源码包均未包含本地凭据文件、会话目录或虚拟环境。
- GitHub Actions 的远程执行和产物上传须以推送后的运行记录为准。本地离线评测使用固定模型脚本。

## 2026-12-12 运行指标与评测

日期：2026-12-12。环境：Windows、Python 3.12、项目锁定依赖。

记录对应本轮增加的 Python AST 导航、共享模型预算、运行指标、事件日志和任务评测。
这是一次本地验证记录，远程 CI 状态及其他环境的结果须另行确认。

## 工程检查

| 检查 | 命令 / 方法 | 实际结果 |
| --- | --- | --- |
| 全量离线测试 | `uv run --offline --no-sync pytest -q --tb=short`，`RUN_LIVE_DEEPSEEK=0` | **289 passed, 1 skipped**，100.95 秒 |
| Ruff | `uv run ruff check .` | 通过 |
| 类型检查 | `uv run ty check` | 通过 |
| 打包 | `uv build --offline`，输出到本地忽略目录 | wheel、源码包均构建成功 |
| 包内容 | 检查 wheel 和源码包成员 | 包含三个新增模块；未包含本地 `.env`、状态目录或缓存 |
| wheel 冒烟 | 将最终 wheel 加入模块路径，从该包运行 `evaluate --case repair` | 通过；同时复用环境中已安装的依赖 |
| 独立代码审查 | 运行指标及模型适配器；符号工具及评测两个范围 | 已修复阻塞问题，复查无遗留 Critical / Important |

相对本轮开始时的 250 项通过，新增及扩展回归后净增加 39 项通过测试。跳过的是显式 opt-in 的真实 API pytest 用例；
下面的真实模型验证通过 CLI 单独运行，不计入这个 pytest 结果。

## 实际 CLI 评测

离线命令：

```powershell
uv run coding-agent evaluate --report reports/baseline.json
```

| 场景 | 结果 | 模型逻辑调用 | 工具调用 | 工具错误 |
| --- | --- | ---: | ---: | ---: |
| `create` | 通过 | 3 | 2 | 0 |
| `repair` | 通过 | 4 | 3 | 0 |
| `conflict` | 通过 | 6 | 5 | 1 |
| `review` | 通过 | 2 | 1 | 0 |

冲突场景的错误是预期的过期哈希拒绝，随后完成重新读取与修复。离线基线使用确定性模型选择工具，实际执行文件和命令逻辑，
**4/4 代表执行框架基线通过**，不能作为真实模型能力分数。

在用户授权后，对固定临时示例使用 `deepseek-flash` 完成真实修复复测：

```powershell
uv run --env-file .env coding-agent evaluate --provider deepseek --model deepseek-flash --case repair --max-model-calls 8 --max-output-tokens 1024 --timeout-seconds 60 --report reports/deepseek-repair.json
```

| 尝试 | 结果 | 实际逻辑调用 | 工具调用 / 错误 | 参考检查 | 耗时 |
| --- | --- | ---: | ---: | --- | ---: |
| 最多 6 次调用 | `model_budget`，失败 | 6 | 7 / 2 | 未进入最终参考判定 | 5.05 秒 |
| 最多 8 次调用 | `passed`，通过 | 5 | 5 / 0 | 通过 | 5.25 秒 |

首次尝试在完成编辑和一次成功验证后，还未获得最终回复就触及预算，评测如实返回失败。
第二次尝试完成了工具执行、最终回复及独立参考检查。该次提供方返回累计输入 8110 Token、输出 477 Token，
5 次调用均返回用量。这是两个独立样本，调用数与耗时可能变化；仅验证了该模型的单个小型修复场景。

原始本地报告保留在 `.superpowers/evaluation-baseline.json`、`.superpowers/evaluation-deepseek.json` 和
`.superpowers/evaluation-deepseek-budget8.json`，该目录不纳入版本控制。复现可使用上面的命令生成自己的报告。

## 新增回归关注点

- 共享预算覆盖自动压缩及实际 CLI 子代理路径，预算耗尽和取消后保存状态。
- 流式 usage、HTTP 400/422 可选参数回退、输出截断、SDK 错误和取消后的已知用量，以及 Python 3.12 超时转换。
- 符号缓存随源码变化更新、读取权限继承、语法错误、私有状态排除和单文件符号截断提示。
- 评测拒绝空泛的完成声明，读取当前源码而非过期字节码，优化选项不会禁用检查，Windows 相对路径可以正确计分。

适用范围、权限边界及后续扩展见 [架构说明](architecture.md)；展示流程见 [演示步骤](demo.md)。

## 项目目录启动补充验证

2026-12-12 补齐全局工具和默认聊天入口后，最终全量回归为 **304 passed, 1 skipped**（40.31 秒），
Ruff、ty 和 wheel/源码包构建均通过。新增安装包包含 `user_config.py`，不包含本机凭据、状态和缓存。

针对性验证了默认无参数启动、初始任务、`--resume`、跨目录指令及读取、个人配置优先级与凭据隔离。
独立审查发现的序列化字节上限问题和深层无效 JSON 错误路径均通过新增失败回归后修复。
一次先前全量运行的 Windows 进程清理测试超时；未修改命令实现，随后配置/启动/命令针对性测试 26 项通过，
最终全量回归通过。

本机已使用 `uv.lock` 导出约束安装用户级全局工具，并将工具目录加入用户 PATH。现有 `.env` 的模型连接配置已通过
显式 `configure --from-env` 保存到个人配置目录，过程不调用模型 API。

实际从 `D:\Pycharm\catRAG` 调用全局 `coding-agent`，观察到工作区为该目录、模型为 `deepseek/deepseek-flash`，
并进入 `You:` 提示。输入 `/exit` 后退出码为 0；该项目的 `pyvenv.cfg` 校验值未变化。此项只验证启动，未发送项目内容到模型。
