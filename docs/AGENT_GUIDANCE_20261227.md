# 在任务中途引导成员

2026-12-27 · [返回工作台说明](WORK_TIMELINE_20261227.md) · [实测摘要](verification/AGENT_GUIDANCE_20261227.json)

## 用在哪里

假设你已让带队人分配一份公告的编写和复核，运营方临时改了开放时间。

1. 找到还在执行的阶段卡，点「查看进度」。确认成员、会话尾号和本轮任务。若新要求只影响编辑，选编辑。若还在分配任务，选带队人。
2. 展开「引导当前任务」，输入“开放时间改为 10:45，其他内容不变，最后核对一次”。点「发送引导」。在会话普通输入框旁点「去引导本轮」只会定位输入框，原有的下一轮草稿会保留。
3. 在「协作记录」里点「引导回执」，核对谁收到了哪条要求。DSH 执行记录里的“已在本轮下一步读取引导”表示它已取走补充消息。已经完成的外部操作仍然有效。以最终答复、产物或实际文件作为完成依据。
4. 没看到回执时点「核对回执」。客户端重新读取已有事件，不会补发。若运行进入待确认状态，先核对原记录并按界面提示检查工作区。引导不会偷偷变成下一轮指令。

每条引导最多 4000 字符，只发送给这一名成员。给组长的引导不会自动广播给已启动的成员。它无法替代权限确认、修改团队名单或撤销已生效的修改。需要恢复文件时，转到[执行详情与回滚](WORK_TIMELINE_20261227.md)。

## 支持范围

| 连接 | 当前回合如何接收 | 说明 |
| --- | --- | --- |
| Codex | 原生 `turn/steer` | 需要实际运行的受管回合以及匹配的原生线程与回合 ID。 |
| Windows DeepSeek Harness 0.2.2-rc.3 | 本轮下一步读取 | 已核验的 ASG 文本复核会话，允许在团队分工和复核中使用。不会为引导唤醒空闲成员。 |
| Linux 或已连接 WSL 的 Kimi Code 2.11.1 | `_session/steering` 扩展 | 单独派工，默认关闭。客户端可能中止旧的模型生成并用新要求重新生成。ASG 保持同一个任务和 ACP 请求。 |
| 旧 ACP、旧 Docker Kimi、未核验程序 | 无引导入口 | 发现程序或读取历史不会授予执行能力。 |
| Claude Code、Gemini CLI 及其他未接入的工具 | 暂无本轮引导 | 当前没有经过 ASG 验证的受管通道。普通排队、重发或中断当前请求均不计入本轮引导。 |

## 为什么之前 DSH 不行

在本机已核验版本里，`@deepseek-ai/dsh-acp` 的 `session/prompt` 在本轮未结束时拒绝第二个请求。旧适配器只发普通提示，不能确认补充消息被哪一轮读取。

ASG 现在使用该版本随附的运行时和 ACP 实现，通过 `agent.inject` 放入原生下一步收件箱，同时保留原提示。每次发送要匹配原生会话、正在运行的回合和本次请求的临时标识。收到 `agent/inbox/claimed` 后才记为已读取。发出后若仍有消息未领取或没有更新的答复，不放行自动交接。已过期的分工或复核正文保留为草稿，查看原文可以回到那条记录。

这条通道不修改 DSH 安装目录，不接管其他窗口。ASG 核对本机程序、内置资源包和允许加载的组件。需要原有 DSH 登录可用。文件、终端、桌面和 MCP 工具不对该文本会话开放。旧连接仍沿用连接时的能力。升级前先等在途任务结束。已有的 ASG DSH 文本会话可在升级后点「连接会话」重新核验，无需重新添加成员。刚启动时，重连或派工会给首轮环境识别最多 4 秒，随后仍会核对来源和授权。若提示环境尚未就绪，请刷新发现并确认连接。

## 可选的 Kimi 接入

1. 在 Linux x86-64 或 Windows 已连接的 WSL 发行版里，准备 npm 官方包 `@moonshot-ai/kimi-code@2.11.1` 和 `node-linux-x64@24.22.3`。需要实际的 `dist/main.mjs`、同包 `package.json` 和 Node 二进制。程序文件和运行环境须通过[固定版本与隔离检查](../agentguard/execution/kimi_sandbox.py)。路径使用物理绝对路径，目录和文件不可经过符号链接。
2. 在该 Linux 用户的私有目录中创建 `kimi-review.toml`，放在项目和共享目录外。配置文件仅用户本人可读写，权限为 `0600`。以下为本地 OpenAI 兼容服务的示例，请替换实际 Node 路径、模型名和端口。

```toml
node = "/opt/agent-runtime/node/bin/node"
model = "Qwen2.5-0.5B-Instruct"
base_url = "http://127.0.0.1:8080/v1"
```

3. 将启动 ASG Core 的进程环境变量 `ASG_KIMI_REVIEW_CONFIG` 设为该配置的 Linux 绝对路径，例如 `/home/alice/.config/asg/kimi-review.toml`。Windows 桌面版通过 WSL 运行时，也要在启动桌面版的 Windows 环境中设置这个变量，值仍然用 Linux 路径。
4. 在同一来源登记程序的 `dist/main.mjs`，并登记工作保护目录。在工作台单独加入成员，核对显示的模型和接口地址，确认后新建只读会话。程序或配置变化后，刷新列表并重新核对。断开后保留 ASG 历史，继续工作需要新建会话。

回环地址只允许 `http://127.0.0.1:端口/v1`，不接受个人密钥。可选的远程地址只允许 `https://api.moonshot.ai/v1` 和 `https://api.moonshot.cn/v1`，需在私有文件中另设 `api_key`。指令与所附文本会发送到所选模型服务，远程服务可能计费。不要将密钥填入模型名、指令、仓库或运行参数。

ASG 在隔离的临时主目录内通过 Kimi 的 `SYSTEM.md` 使用简短文本复核说明，不改用户的提示词文件。用 Kimi 官方客户端接入本地 Qwen2.5-0.5B-Instruct 实测了中文和英文引导。未验证 Moonshot 云端账号。

测试环境使用 Ubuntu、Python 3.11 以上、bubblewrap、libseccomp 和支持 Landlock TCP 限制的内核。沙箱没有挂载项目或个人主目录，工具、子进程和写入被限制。内核限制 TCP 端口，固定入口另校验目标主机。缺少隔离能力时不允许降级运行。仅支持用户直接派工和当前任务的引导，不能排队、加入阶段计划或自主团队。

## 接口与诊断

- 创建 Kimi 会话时使用发现结果的 `managed_execution.profile_id` 作为 `kimi_profile_id`，并提交 `store_id=ASG_KIMI_TEXT_REVIEW`、`mode=NEW`、`read_only=true` 和明确控制授权。客户端不传登录凭据。
- 使用 [Work API](FRONTEND_BACKEND_CONTRACT.md) 中的 `POST /api/v1/works/{work_id}/sessions/{session_id}/runs/{run_id}/steer`，传入唯一 `request_id`、本轮 `expected_revision` 和 `input`。已有请求只能按同一载荷重取回执。成员、授权、工作区、连接代次或运行目标变化时必须重新确认。
- Kimi 没有可依赖的原生回合号，ASG 在看到该会话的实际活动后才允许引导，并将调用绑定到唯一在途请求。只接受明确的 `injected` 回执。提示需要重新请求、状态不明或回执目标有误时，绝不追加新的 `session/prompt`。
- `STEER_ACCEPTED` 是接收回执。DSH 的 `STATUS/guidance.claimed` 是后续读取事件。时间线中的 `PROGRESS` 可携带 `draft_role=PLAN|REVIEW`。原始思考片段不进入工作台或交付。
- [Kimi ACP 扩展](https://moonshotai.github.io/kimi-code/en/reference/kimi-acp.md) · [Claude Agent SDK 输入优先级](https://code.claude.com/docs/en/agent-sdk/typescript#sdkusermessage) · [Gemini CLI 对活动请求的处理](https://github.com/google-gemini/gemini-cli/blob/65067659da4db7a7f354379b7aa118b3cf2b749a/packages/cli/src/acp/acpSession.ts#L339-L345)
