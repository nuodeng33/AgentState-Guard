import { useEffect, useState } from 'react';
import type { ApiClient } from '../api/client';
import { executionBase, normalizeSession, type WorkSession } from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import { desktopFailure } from '../api/agentDesktop';

export type WakeKind = 'NATIVE' | 'WSL';

export function wakeLabel(kind: WakeKind, zh: boolean) {
  return kind === 'WSL' ? (zh ? '派发时启动 WSL' : 'Start WSL on dispatch')
    : (zh ? '派发时后台启动' : 'Start in background on dispatch');
}

export function dispatchFailure(code: string | null | undefined, zh: boolean) {
  if (!code) return '';
  const desktopMessage=desktopFailure(code,zh);
  if (desktopMessage) return desktopMessage;
  const reasons: Record<string, [string, string]> = {
    DISCOVERY_SOURCE_NOT_CURRENT: ['The selected environment is not ready. Refresh discovery and check its connection before retrying.', '所选环境尚未就绪。请刷新发现，确认环境已连接后重试。'],
    EXECUTION_RUNTIME_UNAVAILABLE: ['Execution is unavailable. Check the Core connection before retrying.', '执行服务暂不可用，请确认 Core 已连接后重试。'],
    TEAM_MEMBER_RESERVED: ['This agent is reserved by a team. Check team progress instead.', '该会话正参与自主协作，请查看团队进度。'],
    SESSION_ON_DEMAND: ['Starts on first dispatch.', '首次派工时启动。'],
    DSH_TEXT_PROFILE_UNVERIFIED: ['This DSH installation did not pass the text-only profile check.', '此 DSH 安装未通过纯文本执行配置核验。'],
    DSH_TEXT_REVIEW_ONLY: ['DSH accepts new, read-only text review sessions.', 'DSH 仅支持新的只读文本复核会话。'],
    DSH_NATIVE_CREDENTIALS_UNAVAILABLE: ['Sign in to the local DSH application, then retry.', '请在本机 DSH 中检查账户登录后重试。'],
    DSH_ASG_STORE_REQUIRED: ['Choose the ASG text review session for DSH.', '请选择 DSH 的 ASG 文本复核会话。'],
    KIMI_TEXT_PROFILE_UNVERIFIED: ['ASG could not verify the Kimi Code 2.11.1 text-only profile. Check the Linux installation.', 'Kimi Code 2.11.1 的纯文本配置未通过核验，请检查 Linux 中的安装。'],
    KIMI_TEXT_REVIEW_ONLY: ['Kimi accepts new, read-only text review sessions for direct assignments.', 'Kimi 仅支持新建只读文本复核会话，可单独派工。'],
    KIMI_REVIEW_CONFIG_REQUIRED: ['Set ASG_KIMI_REVIEW_CONFIG for ASG to the absolute Linux path of the Kimi Code 2.11.1 review configuration file.', '启动 ASG 时，请用 ASG_KIMI_REVIEW_CONFIG 指定 Kimi Code 2.11.1 复核配置文件在 Linux 中的绝对路径。'],
    KIMI_REVIEW_AUTH_REQUIRED: ['Check Kimi authorization in the selected Linux environment, then refresh.', '请在所选 Linux 环境中检查 Kimi 授权，然后刷新。'],
    KIMI_REVIEW_SANDBOX_UNAVAILABLE: ['The Linux text-only sandbox is unavailable. Check the selected environment.', 'Linux 纯文本沙箱不可用，请检查所选环境。'],
    KIMI_REVIEW_NO_RESUME: ['This Kimi connection has ended. Create a new session to continue. Past runs remain available.', 'Kimi 连接已断开，请新建会话继续。历史执行记录仍可查阅。'],
    KIMI_REVIEW_AGENT_UNSUPPORTED: ['Use Kimi Code 2.11.1 in Linux or a connected WSL environment for direct text review.', '请使用 Linux 或已连接的 WSL 中的 Kimi Code 2.11.1 单独复核文本。'],
    SESSION_WAKE_TIMEOUT: ['Still waiting for the session. Retry the same request to check for a receipt.', '等待会话启动超时，可核对并重试原请求。'],
    EXECUTION_WRITER_BUSY: ['Another execution is using this directory. Wait for it to finish.', '另一个执行正在使用此目录，请等待它结束。'],
    EXECUTION_SCOPE_CONFLICT_UNVERIFIED: ['Directory overlap could not be verified. Check the selected directories.', '无法核实两个目录是否重叠，请检查所选目录。'],
    SESSION_RECONCILIATION_REQUIRED: ['Check the session and its pending instructions before dispatching.', '请在会话中核对运行和待处理指令后再派发。'],
    EXECUTION_IDENTITY_CHANGED: ['The execution environment changed. Reconnect and review its authorization.', '执行环境已变更，请重新连接并核对授权。'],
    EXECUTION_SCOPE_UNAVAILABLE: ['The selected directory is unavailable. Check the environment and its directory.', '所选目录不可用，请检查环境及保护目录。'],
    SESSION_CONNECTION_FAILED: ['The managed session could not connect. Check its environment and authorization.', '受管会话连接失败，请检查环境及授权。'],
    EXECUTION_PROCESS_START_FAILED: ['The agent process failed to start. Check its program in this environment.', 'Agent 进程启动失败，请检查该环境中的程序。'],
    SESSION_REVISION_CONFLICT: ['The session changed. Review the latest state before dispatching again.', '会话状态已变更，请核对最新状态后重新派发。'],
    WORK_REQUIREMENT_CHANGED: ['The requirement changed. Review the current version before dispatching again.', '工作要求已变更，请核对当前版本后重新派发。'],
    COORDINATOR_UNCONFIGURED: ['Configure the advisory model, or enter instructions for each agent.', '请先配置协调模型，或直接填写每位 Agent 的指令。'],
  };
  const message = reasons[code];
  return message ? message[zh ? 1 : 0] + ' (' + code + ')' : code;
}

// The dispatch response owns the result. Session reads only describe the live connection phase.
export default function DispatchWakeStatus({ client, workId, sessionId, kind }: {
  client: ApiClient; workId: string; sessionId: string; kind: WakeKind;
}) {
  const { locale } = useI18n();
  const zh = locale === 'zh-CN';
  const [observed, setObserved] = useState<WorkSession>();
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const read = async () => {
      try {
        const session = normalizeSession(await client.get(executionBase(workId) + '/sessions/' + encodeURIComponent(sessionId)));
        if (live && session.id === sessionId && session.work_id === workId) setObserved(session);
      } catch { /* A failed status read does not settle the dispatch. */ }
      if (live) timer = setTimeout(read, 2000);
    };
    timer = setTimeout(read, 1000);
    return () => { live = false; clearTimeout(timer); };
  }, [client, workId, sessionId]);
  const env = kind === 'WSL' ? 'WSL' : (zh ? '本机会话' : 'local session');
  const phase = observed?.status;
  let message = zh ? '已请求后台启动，等待派发回执' : 'Background start requested. Waiting for dispatch receipt';
  if (phase === 'CONNECTING') message = zh ? '正在后台连接 ' + env : 'Connecting in background to ' + env;
  if (phase === 'READY') message = zh ? '会话已连接，等待执行回执' : 'Session connected. Waiting for the execution receipt';
  if ((phase === 'UNAVAILABLE' || phase === 'UNCERTAIN') && observed?.reason_code) message = dispatchFailure(observed.reason_code, zh);
  return <p role="status">{message}</p>;
}
