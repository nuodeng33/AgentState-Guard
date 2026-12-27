# 🛡️ AgentState Guard

Local-first environment state guard for AI development environments.

## 2026-12-27 · DSH 本轮引导与 Kimi 文本复核

[Windows x64 构建](https://github.com/nuodeng33/AgentState-Guard/actions/workflows/desktop-windows.yml?query=branch%3Amain+is%3Asuccess) · [支持范围与接入步骤](docs/AGENT_GUIDANCE_20261227.md) · [验收记录](docs/verification/AGENT_GUIDANCE_20261227.json)

- **临时补充要求**　在进行中的阶段点「查看进度 → 引导当前任务」。核对成员和会话尾号，输入变更后点「发送引导」。也可以从下一轮的输入框旁点「去引导本轮」。
- **DSH 带队**　已验证的 Windows DeepSeek Harness 会先完成当前步骤，再在同一轮读取引导。协作记录将分工草稿、复核草稿和正式决定分开，点「查看原文」能回到对应记录。
- **Kimi 单独复核**　可选用已核验的 Linux 或 WSL 文本会话。创建前确认模型和接口，客户端可能重新生成当前答复。默认关闭，不接管个人登录。
- **核对结果**　「已接收」只说明消息送达。回执丢失时用「核对回执」，不用重发。最后检查新汇报、交接和成果。

## 2026-12-27 · 中途引导、进度更新与按次回滚

[最新 Windows x64 构建](https://github.com/nuodeng33/AgentState-Guard/actions/workflows/desktop-windows.yml?query=branch%3Amain+is%3Asuccess) · [操作说明与边界](docs/WORK_TIMELINE_20261227.md#中途引导) · [实测记录](docs/verification/WORK_GUIDANCE_20261227.json)

- **临时改要求**　在运行中的阶段点「查看进度 → 引导当前任务」。支持的 Codex 能在原回合接收补充要求。可回到「协作记录」查看原文和回执。DSH 的接入条件见上方更新。
- **跟进协作**　执行详情跟随事件更新。打开的协作记录在运行期间约每秒检查一次新消息。断线时保留已读内容，消息未确认时可以核对回执。
- **撤回文件改动**　在「执行详情 → 查看改动与回滚」核对目录、时间和差异，勾选文件后先预览再确认。默认保留已有文件的当前权限。检测到后续改动时停止覆盖。已成功的恢复操作也能预览撤销。

保护范围限已登记目录内留有可用版本的文件。系统设置、已安装软件和外部服务不在恢复范围内。升级前等工作结束，再从托盘退出 ASG。登录 GitHub 打开上面的成功构建，在 Artifacts 下载 `AgentState-Guard-Windows-x64-MSI`。

## 2026-12-27 · 执行详情与协作记录

[打开 Windows x64 构建](https://github.com/nuodeng33/AgentState-Guard/actions/workflows/desktop-windows.yml?query=branch%3Amain+is%3Asuccess) · [使用说明](docs/WORK_TIMELINE_20261227.md) · [本机联测](docs/verification/WORK_TIMELINE_20261227.json)

工作主卡右上角打开「协作记录」，选一名成员，或点「只看分工与交接」。每条交接都能核对发送方原文和接收方运行。阶段卡上，进行中的任务点「查看进度」，已结束的任务点「执行详情」。面板里可切换「只看汇报」「含操作」「加上回执」。

Windows 本机分别跑过 DSH 带队的双桌面并行任务，以及 Codex 带队、另一名 Codex 读取文件再交给 DSH 核对的串行任务。成员同名时可按提供方和会话尾号区分。旧记录缺少阶段标签时按普通输出显示。

登录 GitHub，选择上方最新成功的 Windows 构建，在 Artifacts 下载 `AgentState-Guard-Windows-x64-MSI`，解压后运行 MSI。以下日期条目保留各自的历史安装包和验证记录。

## 2026-12-27 · 独立后台桌面与 Codex 对话整理

[下载 Windows x64 安装包](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51995488279/artifacts/17930857780) · [Windows 安装和启动检查](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51995488279) · [Core CI](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51995488035) · [实机验收记录](docs/verification/WORK_PRIVATE_DESKTOP_20261227.json)

此版开发预览对应 `f3ff8a7`。登录 GitHub 下载 ZIP，解压后运行 MSI。升级前请等待工作结束并退出托盘中的 ASG。这个版本修正了刷新进程清单后误拦 Codex 的问题，工作卡、团队栏和后台桌面也会显示相同的会话尾号。

「会话管理」新建本机 Codex 成员时，可展开「后台桌面（可选）」，选经典记事本或离线浏览器。指定文件和成员后直接派工，或交给带队人分配。在任务卡点「查看桌面」可以看操作结果、缩放画面或结束本次桌面。关闭预览会让任务继续运行。

Windows 实测从四人中选三人。DSH 分工，两名同名 Codex 分别在记事本改稿和 Chrome 填表，DSH 收齐文件和核验回执后复核。未选中的同名成员保持未启动。当前支持 Windows 10 经典记事本和 Windows 上机器级安装的 64 位 Chrome 单文件离线页。

ASG 新建的本机 Codex 对话会标注工作、成员和会话尾号。可以选「仅在 ASG 归档」或「同时归档到 Codex」。从已归档列表恢复到 Codex 后，ASG 保持停派。

[查看工作台预览](docs/verification/work-private-view.png) · [操作步骤、兼容性与实测](docs/WORK_PRIVATE_DESKTOP_20261227.md) · [更新记录](docs/CHANGELOG.md)

## 2026-12-27 · 后台协作与文件验收

[下载 Windows x64 安装包](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51977798924/artifacts/17924122757) · [Windows 构建与安装检查](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51977798924) · [Core CI](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51977798978)

本次开发预览对应 `c03990e`。登录 GitHub 下载 ZIP，解压后运行 MSI。升级前请等待当前指令结束并退出 ASG。已收至托盘的窗口可通过托盘菜单退出。

在「我的工作」查看谁在执行、哪一步需要你处理、哪些成果可以验收。选择一行直接打开相应的运行或交付。Windows 版有工作时可以关窗收至托盘，再次打开 ASG 回到工作台。

在「派工 → 自主协作」选本次成员，核对可写目录、交付文件、并行上限和总运行次数。文件缺失、没有实际改动、正文不符或交接仍有未解决项时，即使带队人给出通过，团队也要在授权范围内返工。点击「查看文件」可核对当时保存的文本或静态网页。

实测 DSH 带队、两名 Codex 并行交付，两份文件均通过核验。另一项夜航时刻表任务只授权一次，团队分两轮排查并修正了跨日时长。[看两轮任务卡](docs/verification/work-ferry-team.png) · [看交付页面](docs/verification/work-ferry-preview.png)

[看工作首页](docs/verification/work-inbox.png) · [操作与恢复说明](docs/WORK_TEAMS.md) · [实施计划与对照结果](docs/WORK_AUTONOMY_PLAN_20261226.md) · [实机验收记录](docs/verification/WORK_BACKGROUND_20261227.json)

## 2026-12-26 · 自主协作开发预览

[下载 Windows x64 安装包](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51914871548/artifacts/17900175072) · [构建和安装检查](https://github.com/nuodeng33/AgentState-Guard/actions/runs/51914871548) · [实机验收记录](docs/verification/WORK_TEAMS_20261226.json)

本次安装包对应 `05e740a`。登录 GitHub 下载 ZIP，解压后运行 MSI。Windows 实测从 4 个候选中选 3 个，DSH 先分工，两个 Codex 分别校订公告和核算里程。两份内容齐备后，DSH 汇总并复核。全程保存 5 个断点，未选中的成员没有启动。

打开工作主卡，在「派工 → 自主协作」里写下目标，勾选这次能用的成员，核对权限后启动。可以让多个 Codex 会话配合，也可以让 Windows DeepSeek Harness 带队做文本分工和复核。默认 3 轮，最多 8 轮。普通任务仍可直接派给一个人。

带队人拆分任务，独立的分支可并行。每张卡保留执行者、运行和交接记录。复核未通过时，团队在授权轮次内自动返工，完成后保存最终成果。待审批、回执不明或达到上限时，工作台会提示需要处理的那一步。

[协作示例、断点与共享规则](docs/WORK_TEAMS.md) · [更新记录](docs/CHANGELOG.md) · [开发分支](https://github.com/nuodeng33/AgentState-Guard/tree/fix/windows-native-install)

## 2026-11-29 · Work 协作开发预览

工作主卡向下连接各个阶段。每张卡显示执行者、当前状态、输出和下一步。需要回答或审批的运行可以直接打开。完成的阶段留在原位，前置阶段都完成后，后续阶段才展开。

要让阶段自动交接，先用「规划下一阶段」连接任务，再打开「自动派工计划」，为每步选择会话和指令，核对目录、权限后一次授权。Core 会在后台派工，核实本轮执行和目录记录后启动下一步。可以随时撤销尚未派发的步骤。参见[设计实例与社区参考](docs/FRONTEND_REDESIGN.md)。

从 Work 首页选择任务或固定成果版本，点名一个执行会话，或给不同目录中的多个会话分派工作。可编辑每人的指令，查看接收者、读写权限与资料后确认派发。已配置的协调 AI 可以起草分工。每条指令有独立回执，待回答、执行进展与交付记录仍属于同一项 Work。

已授权的本机或 WSL 会话断开后，可在成员列表里直接派发。Core 在后台恢复原会话，核验工作目录后发送指令。首次接入时选择程序、会话库和目录，并确认权限。Windows Codex 可执行目录任务，已核验的 Windows DeepSeek Harness 可用自己的登录账户复核派给它的文本。

在工作内启用「资料共享」后，桌面 Core 用随包的 BGE 中文模型在本机检索相关版本，再把选中的片段与进度放入该次运行的输入快照。返工输出可保存为原成果的新版本。负责人验收时，Core 检查同一份提交的最新复核是否通过。

Windows x64 安装包对应提交 `d434534`。下载 ZIP 并解压，运行其中的 MSI。[下载安装包](https://github.com/nuodeng33/AgentState-Guard/actions/runs/46265421809/artifacts/15312865003) · [构建与安装检查](https://github.com/nuodeng33/AgentState-Guard/actions/runs/46265421809)

云端开发请检出 `fix/windows-native-install`。[运行与开发说明](docs/DEVELOPMENT.md) · [版本记录](docs/CHANGELOG.md)

## Development update · 2026-10-15

**v0.9.0.dev0 remains a development preview.** ASG now adds a Work-centered
Agent workspace to the existing local guard: requirements, tasks, versioned
results and evidence stay with the work; Agents are replaceable execution tools.

- **Workspace:** 2D relationships → aggregate workbench → focused reading, with
  saved layouts and reading positions. The optional 3D view presents the same facts.
- **Discovery:** programs, running instances and session stores have distinct
  identities; automatic updates cover supported local, Docker and WSL sources.
  Discovery and readable history do not grant execution control.
- **Protection:** registered directories, saved file versions, readable diffs,
  selective restore, conflict checks and restart reconciliation share one Core.
- **Managed execution:** Windows Codex has a verified create/continue, output,
  cancel and delivery/review/acceptance flow. Work-level attention, explicit
  context selection and requirement-change confirmation are now connected.
- **Latest fix:** reading task/requirement/result cards no longer competes for
  SQLite's write lock; content errors distinguish busy, missing and disconnected states.

This is a **source update, not a new package or installer release**. For current
code, build from this checkout; an older PyPI package is not evidence of these features.
See the [dated changelog](docs/CHANGELOG.md), [cloud/source development guide](docs/DEVELOPMENT.md),
[execution capability boundaries](docs/MANAGED_SESSION_BACKEND.md) and
[dated verification notes](docs/MANAGED_SESSION_ACCEPTANCE_20260930.md).

```bash
pip install agentstate-guard
agentguard doctor
agentguard ui
```

## Features
- **Diagnostics**: PASS/WARN/FAIL/SKIP/UNREACHABLE health checks
- **Checkpoints**: Snapshot file state with content-addressed blob storage
- **Transactions**: Plan → Apply → Verify → Commit/Rollback engine
- **CLI**: 22 commands for full lifecycle management
- **Web GUI**: Dashboard, topology, timeline, diff viewer, restore wizard
- **Host Integration**: Import host state from PowerShell/POSIX probes
- **Security**: Local session authentication, explicit operation scope, path traversal protection

## Quick Start
```bash
# Install
pip install agentstate-guard

# Health check
agentguard doctor

# Create a baseline
agentguard checkpoint "initial state"

# Web UI
agentguard ui
```

## Security Boundaries
- Docker is optional. Enabled local Docker discovery/protection uses a bounded host Docker CLI channel; the Core does not mount a Docker socket into itself.
- AI advisory is opt-in; provider settings may store a user-supplied API key locally. Credentials and runtime databases are not part of this repository.
- File writes and restores require validated scope and the relevant authorization; observed paths alone grant no write permission.
- ✅ No remote network access by default
- ✅ No `sudo` or system package installation

## Status
**v0.9.0.dev0 — Development Preview.** Not production-ready.

## Known Limitations
- **Restore coverage**: Isolated test restore and selective directory restore are implemented; only validated, retained file versions within supported coverage are recoverable.
- **export/import**: Not implemented (removed from CLI; deferred to v1.1).
- **Verification**: Core, frontend, desktop and Android workflows exist. Dated local test results are not a claim that every platform or current GitHub Actions run passes.
- **Web UI**: Serves on **127.0.0.1 only** by default. Remote access requires explicit `--allow-remote` flag.
- **Not recommended for public network exposure.** V1 transport is loopback-only; `--allow-remote` is an explicit diagnostic override outside the product network model.
- **File monitoring**: Requires explicitly registered protection scopes. Sampling can miss short-lived changes; excluded/sensitive content and expired history may be non-restorable.
- **Managed execution**: Docker Codex sandbox restrictions, unsupported Kimi project access and unverified WSL execution remain explicit limitations. They do not disable separately supported discovery or file protection.

## License
Apache 2.0
