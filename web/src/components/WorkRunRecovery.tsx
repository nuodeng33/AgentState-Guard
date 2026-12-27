import { useEffect, useRef, useState } from 'react';
import { ApiActionError, ApiRequestError, type ApiClient } from '../api/client';
import { executionBase } from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import './WorkRunRecovery.css';

export type RecoveryProps = {
  client: ApiClient;
  workId: string;
  runId: string;
  onRecovered: () => void;
};

type Decision = 'disconnect' | 'release';
type FileChange = { path: string; kind: 'ADDED' | 'REMOVED' | 'MODIFIED' };
type Inspection = {
  run_id: string; revision: number; inspection_digest: string;
  reason: 'STOP_TEAM' | 'REVOKE_PLAN' | 'CHANNEL_BUSY' | 'DISCONNECT' | 'TRANSPORT_ACTIVE' | 'TRANSPORT_UNKNOWN' | 'REVIEW';
  external_check: boolean; remote: boolean; native_check: boolean; has_turn_id: boolean;
  transport: 'ACTIVE' | 'ENDED' | 'UNTRACKED' | 'UNKNOWN';
  channel: 'OFFLINE' | 'CONNECTED' | 'BUSY';
  workspace: { scope_root: string; changed: number; changes: FileChange[] };
};
type Command = {
  request_id: string; action: Decision; inspection_digest: string; expected_revision: number;
  confirmed: true; external_verified: boolean;
};
type Receipt = { run_id: string; state: string; reason_code: string; replayed: boolean; version_id?: string };

function valid(data: Inspection, runId: string) {
  return data?.run_id === runId && Number.isSafeInteger(data.revision) && data.revision > 0 &&
    /^[a-f0-9]{64}$/.test(data.inspection_digest) && typeof data.external_check === 'boolean' &&
    typeof data.remote === 'boolean' && typeof data.workspace?.scope_root === 'string' &&
    Number.isSafeInteger(data.workspace.changed) && Array.isArray(data.workspace.changes) &&
    data.workspace.changed >= data.workspace.changes.length &&
    data.workspace.changes.every(c => typeof c?.path === 'string' && ['ADDED','REMOVED','MODIFIED'].includes(c.kind)) &&
    (data.reason !== 'REVIEW' || (data.channel === 'OFFLINE' && ['ENDED','UNTRACKED'].includes(data.transport) &&
      (data.external_check || (!data.remote && data.transport === 'ENDED')))) &&
    (data.reason !== 'DISCONNECT' || data.channel === 'CONNECTED');
}

export default function WorkRunRecovery({ client, workId, runId, onRecovered }: RecoveryProps) {
  const zh = useI18n().locale === 'zh-CN';
  const t = (en: string, cn: string) => zh ? cn : en;
  const path = executionBase(workId) + '/runs/' + encodeURIComponent(runId) + '/recovery';
  const [snapshot, setSnapshot] = useState<Inspection>();
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [checked, setChecked] = useState(false);
  const [pending, setPending] = useState<Command>();
  const sequence = useRef(0);
  useEffect(() => () => { sequence.current++; }, [path]);

  async function inspect() {
    const seq = ++sequence.current;
    setBusy(true); setError(''); setSnapshot(undefined); setChecked(false); setConfirmed(false);
    try {
      const value = await client.get<Inspection>(path);
      if (seq !== sequence.current) return;
      if (!valid(value, runId)) throw new Error();
      setSnapshot(value);
    } catch (e) {
      if (seq !== sequence.current) return;
      if (e instanceof ApiRequestError && e.reasonCode === 'RUN_NOT_UNCERTAIN') onRecovered();
      else setError(t('Cannot inspect this directory. Check its connection and protection status before retrying.',
        '暂时无法核查目录。请确认执行环境已连接，且目录保护已开启，再重试。'));
    } finally {
      if (seq === sequence.current) setBusy(false);
    }
  }

  async function act(command: Command) {
    const seq = ++sequence.current;
    setBusy(true); setError(''); setPending(command);
    try {
      const receipt = await client.post<Receipt>(path, command);
      if (seq !== sequence.current) return;
      if (receipt?.run_id !== runId || receipt.replayed !== false ||
        (command.action === 'disconnect'
          ? receipt.state !== 'UNCERTAIN' || receipt.reason_code !== 'RUN_RECOVERY_DISCONNECT'
          : receipt.state !== 'INTERRUPTED' || !receipt.version_id || receipt.reason_code !== 'RUN_HANDOFF_CONFIRMED')) throw new Error();
      setPending(undefined);
      if (command.action === 'disconnect') await inspect();
      else { setSnapshot(undefined); onRecovered(); }
    } catch (e) {
      if (seq !== sequence.current) return;
      if (e instanceof ApiActionError) {
        setPending(undefined); setSnapshot(undefined);
        if (e.reasonCode === 'RUN_NOT_UNCERTAIN') onRecovered();
        else setError(t('The handoff was not confirmed. Inspect the latest directory and run status before continuing.',
          '未能确认接管。请重新核查目录和运行状态后再决定。'));
      } else setError(t('No receipt received. Retry this decision to check its status.', '没有收到回执。请重试同一操作以确认结果。'));
    } finally {
      if (seq === sequence.current) setBusy(false);
    }
  }

  const explain = {
    STOP_TEAM: t('Stop the team in Autonomous team before taking over.', '请先到「自主协作」停止本次协作，再回来核查。'),
    REVOKE_PLAN: t('Revoke the active stage plan before taking over.', '请先撤销当前自动派工计划，再回来核查。'),
    CHANNEL_BUSY: t('The agent connection is changing. Inspect again shortly.', '执行通道正在切换，请稍后重新核查。'),
    TRANSPORT_ACTIVE: t('The original process is still running. Verify its work and wait for it to exit.', '原执行进程仍在运行。请核实进度，等进程退出后再检查。'),
    TRANSPORT_UNKNOWN: t('The original process could not be verified. The directory stays reserved.', '无法核实原执行进程的状态，目录仍被占用。'),
    DISCONNECT: t('Disconnecting can interrupt this agent. The workspace stays reserved until a separate confirmation.',
      '关闭此连接可能中断该成员。目录将保留占用，需再次核查后单独接管。'),
    REVIEW: t('ASG will save the observed directory version, mark the run interrupted and release the directory. No file rollback or automatic retry.',
      '接管会保存当前目录版本，标记执行中断并释放目录。不会回退文件、自动重发或记为成功。'),
  };
  const change = { ADDED: t('Added','新增'), MODIFIED: t('Modified','修改'), REMOVED: t('Removed','移除') };
  const disconnect = snapshot?.reason === 'DISCONNECT';
  const external = snapshot?.reason === 'REVIEW' && snapshot.external_check;
  return <div className="work-run-recovery" aria-busy={busy}>
    <button type="button" disabled={busy || !!pending} onClick={() => void inspect()}>
      {busy ? t('Checking…','核查中…') : snapshot ? t('Inspect again','重新核查') : t('Inspect workspace for handoff','检查目录与接管条件')}
    </button>
    {error && <p role="alert" className="work-sessions-error">{error}</p>}
    {pending && !busy && <button type="button" onClick={() => void act(pending)}>{t('Retry same decision','重试同一操作')}</button>}
    {snapshot && <section aria-label={t('Handoff review','接管核查')}>
      <strong>{t('Changes since this run started','执行开始后的目录变化')} · {snapshot.workspace.changed}</strong>
      <code>{snapshot.workspace.scope_root}</code>
      {snapshot.workspace.changes.length > 0 && <ul>{snapshot.workspace.changes.map(({path: name, kind}, i) =>
        <li key={i}><small>{change[kind]}</small><bdi>{name}</bdi></li>)}</ul>}
      {snapshot.workspace.changed > snapshot.workspace.changes.length &&
        <small>{t('More changes exist. Review the complete directory.', '仅列出前 20 项，请核对完整目录。')}</small>}
      <p role="status">{explain[snapshot.reason]}</p>
      {snapshot.native_check && <p>{t('Try reconciling with Codex first to keep the original result.',
        '建议先用「核对执行结果」查询 Codex 的原始状态。')}</p>}
      {!pending && (disconnect || snapshot.reason === 'REVIEW') && <>
        {external && <label className="work-session-check"><input type="checkbox" checked={checked}
          onChange={e => setChecked(e.target.checked)} />{snapshot.remote
            ? t('I verified that the agent and its tasks stopped in the remote environment.', '我已核实远端环境的成员和子任务均已停止。')
            : t('No original process identity is recorded. I verified externally that it stopped.', '缺少原进程标识，我已在原执行环境核实进程已停止。')}</label>}
        <label className="work-session-check"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />
          {disconnect ? t('I understand the risk and want to close this ASG connection.', '我了解影响，确认关闭本次 ASG 连接。')
            : t('I checked the changes and verified that no tasks are still writing here.', '我已核对变更，确认原执行及其子任务均已停止写入。')}</label>
        <button type="button" disabled={busy || !confirmed || (external && !checked)}
          onClick={() => void act({request_id:crypto.randomUUID(), action:disconnect ? 'disconnect' : 'release',
            expected_revision:snapshot.revision, inspection_digest:snapshot.inspection_digest, confirmed:true, external_verified:!!external && checked})}>
          {disconnect ? t('Close ASG connection','关闭 ASG 连接') : t('Mark interrupted and release','标记中断并释放目录')}
        </button>
      </>}
    </section>}
  </div>;
}
