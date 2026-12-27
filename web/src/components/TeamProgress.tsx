import { useState } from 'react';
import type { WorkTeam, TeamStep } from '../api/team';
import { useI18n } from '../i18n/I18nProvider';
import { formatDateTime } from '../i18n/format';
import { dispatchFailure } from './DispatchWakeStatus';
import type { WorkRunActivity, ExecutionTarget } from './WorkExecutionStatus';
import type { ApiClient } from '../api/client';
import TeamVerification, { reviewFeedback, TeamHandoffDetails, TeamOpenIssues } from './TeamVerification';
import AgentDesktopView from './AgentDesktopView';
import {desktopLabel} from '../api/agentDesktop';

export function teamStatus(team:WorkTeam, zh:boolean) {
  if (team.state === 'COMPLETED') return zh ? '成果已保存' : 'Result saved';
  if (team.state === 'STOPPED') return zh ? '已停止' : 'Stopped';
  if (team.state === 'PAUSED') return zh ? '已暂停' : 'Paused';
  if (team.state === 'HELD') return zh ? '需要处理' : 'Needs attention';
  if (team.reason_code === 'TEAM_WAITING_DISCOVERY') return zh ? '正在确认成员，随后自动继续' : 'Checking agents before resuming';
  if (team.phase === 'PLANNING') return team.round > 1 ? (zh ? '重新分工' : 'Reassigning') : (zh ? '正在分工' : 'Planning');
  if (team.phase === 'REVIEWING') return zh ? '正在复核' : 'Reviewing';
  return team.round > 1 ? (zh ? '正在返工' : 'Revising') : (zh ? '正在执行' : 'Working');
}

export function teamReason(code: string | undefined, zh:boolean) {
  if (!code) return '';
  const entries: Record<string,[string,string]> = {
    TEAM_RUN_LIMIT: ['剩余运行次数不足以完成本轮和复核，已暂停派工。','Not enough runs remain to finish and review this round. Dispatch paused.'],
    TEAM_PLAN_TOO_LARGE: ['分工超过本轮可用次数，请核对带队人提交的计划。','The proposed tasks exceed the remaining runs. Check the lead’s plan.'],
    TEAM_FILE_PATH_INVALID: ['请使用有效的相对文件路径。','Enter a valid relative file path.'],
    TEAM_FILE_DUPLICATE: ['文件路径重复，请逐项核对。','Remove duplicate file names.'],
    TEAM_FILE_WRITER_REQUIRED: ['需选择可写入的 Codex 成员。','Select a Codex member with write access.'],
    TEAM_FILE_LIMIT: ['最多检查 12 个文件。','Select up to 12 file checks.'],
    TEAM_FILES_UNAVAILABLE: ['缺少文件版本证据。请查阅原始运行。','File version evidence is missing. Check the original run.'],
    TEAM_FILES_INCOMPLETE: ['交付文件尚未通过全部检查。','Some deliverable files have not passed their checks.'],
    TEAM_HANDOFF_INCOMPLETE: ['交接记录不完整，请核对执行输出。','Handoff incomplete. Check the run output.'],
    TEAM_HANDOFF_UNRESOLVED: ['交接仍有待解决事项，请查看断点。','The handoff has unresolved items. Review the checkpoints.'],
    TEAM_ROUND_LIMIT: ['已到轮次上限，核对反馈后可再授权一轮。', 'Round limit reached. Check the feedback before extending the team.'],
    TEAM_EXECUTION_FAILED: ['一名成员执行失败。请查看该次运行的原因。','An agent failed. Open the run to see why.'],
    TEAM_FAILED_WORKSPACE_UNCERTAIN: ['执行失败，目录可能已修改。先检查该次运行的文件变化，再安排后续任务。','The run failed and may have changed files. Inspect its changes before assigning more work.'],
    TEAM_DEPENDENCY_SKIPPED: ['前序任务未完成，已跳过相关派工。','A prerequisite failed. Dependent assignments were skipped.'],
    TEAM_DUPLICATE_MEMBER: ['请选择不同的独立会话。','Choose distinct agent sessions.'],
    SESSION_NOT_READY: ['成员当前不可用，请核对会话连接状态。','An agent is unavailable. Check the session connection.'],
    STAGE_PLAN_ALREADY_ACTIVE: ['当前工作已有未结束的计划，先处理原计划。', 'Resolve this work’s existing plan first.'],
    STAGE_PLAN_REVISION_CONFLICT: ['团队进度已变化，请核对最新状态后再操作。','Progress changed. Check the latest team state before acting.'],
    STAGE_PLAN_INPUT_CHANGED: ['原派工条件已变更，请重新核对分工。','The original assignment changed. Review the plan.'],
    WORK_STAGE_FILE_RESULT_UNAVAILABLE: ['没有收到完整文件记录，请先检查本次运行。','File evidence is incomplete. Inspect this run.'],
    WORK_STAGE_RUN_TASK_MISMATCH: ['运行与阶段记录不一致，请先核对运行。','The run does not match the stage. Check the run.'],
    WORK_STAGE_TASK_CHANGED: ['阶段内容已变更，请核对工作要求。','The stage changed. Check the requirement.'],
    WORK_CONTEXT_GRANT_CHANGED: ['资料共享权限已改变，请核对原授权。','The work sharing permission changed. Check the original grant.'],
    TEAM_RECIPIENT_NOT_SELECTED: ['分工指向了未选成员，相关指令已拦截。','An assignment targeted an agent outside your team and was blocked.'],
    WORK_REVISION_CONFLICT: ['工作已更新，请核对最新内容。','The work changed. Review the latest version.'],
    TEAM_REVISION_CONFLICT: ['进度已变化，请核对最新状态。','Progress changed. Review the latest state.'],
    TEAM_MEMBER_BUSY: ['有成员正在执行其他任务，请重新选人。','A selected agent is already busy. Check the team.'],
    TEAM_MEMBER_CHANGED: ['成员授权或目录已变化。请重新核对成员。','A member’s authorization or directory changed. Check the team.'],
    TEAM_MEMBER_NOT_AUTHORIZED: ['请选择已授权的工作级会话。','Choose an authorized work session.'],
    TEAM_INVALID_PLAN: ['带队人返回的分工无法执行。','The lead returned an invalid plan.'],
    TEAM_INVALID_REVIEW: ['复核结果缺少明确决定或成果。','The review needs a clear decision and result.'],
    TEAM_CHECKPOINT_INCOMPLETE: ['断点记录不完整，请核对执行记录。','Checkpoint evidence is incomplete. Check the run.'],
    TEAM_OUTPUT_MISSING: ['缺少执行输出，请核对历史记录。','Missing output. Check the run history.'],
    TEAM_OUTPUT_TOO_LARGE: ['执行输出超过保存上限。','The result exceeded the storage limit.'],
    TEAM_RECONCILIATION_REQUIRED: ['需先在执行记录里核对状态。','Verify the run state before continuing.'],
    WORK_CONTENT_SENSITIVE: ['内容可能包含敏感信息，请删除敏感片段后再试。','Remove sensitive information and try again.'],
  };
  return entries[code]?.[zh?0:1] || dispatchFailure(code,zh);
}

type Props = {
  client: ApiClient;
  workId: string;
  team: WorkTeam;
  activity: WorkRunActivity[];
  name: (id:string) => string;
  disabled: boolean;
  visible: boolean;
  onControl: (action:'pause'|'resume'|'stop') => void;
  onNew: () => void;
  onOpenRun: (target:ExecutionTarget) => void;
  onOpenArtifact?: (id:string,version:number) => void;
};

export default function TeamProgress({client,workId,team,activity,name,disabled,visible,onControl,onNew,onOpenRun,onOpenArtifact}:Props) {
  const { locale } = useI18n();
  const zh = locale === 'zh-CN';
  const [confirmStop,setConfirmStop] = useState(false);
  const terminal = team.state === 'COMPLETED' || team.state === 'STOPPED';
  const checkpoints = team.steps.filter(s => s.state === 'COMPLETED');
  const history = team.steps.filter(s => ['FAILED','SKIPPED','REVOKED'].includes(s.state));
  const steps = team.steps.filter(s => ['WAITING','STARTING','RUNNING','HELD'].includes(s.state));
  const stages = [
    ['PLANNING', zh ? '分工' : 'Plan'], ['WORKING', zh ? '执行' : 'Work'],
    ['REVIEWING', zh ? '复核' : 'Review'], ['FINISHED', zh ? '成果' : 'Result'],
  ];

  function record(step:TeamStep) {
    const member=step.kind==='EXECUTE' && team.members ? team.members.find(item=>item.session_id===step.session_id) : undefined;
    const run = activity.find(row => row.id === step.run_id && row.session_id === step.session_id);
    const runState = step.run_state || run?.state;
    const pending = runState === 'WAITING_APPROVAL' ? (zh ? '处理审批' : 'Review request') :
      runState === 'WAITING_INPUT' ? (zh ? '回答问题' : 'Answer question') :
        runState === 'UNCERTAIN' ? (zh ? '核对运行' : 'Check run') : '';
    const failed = runState === 'FAILED' || runState === 'INTERRUPTED' || step.state==='FAILED';
    const state = {
      WAITING:zh?'等待交接':'Waiting', STARTING:zh?'正在启动':'Starting', RUNNING:zh?'执行中':'Running',
      COMPLETED:zh?'已完成':'Complete', HELD:zh?'已暂停':'Held', REVOKED:zh?'已撤销':'Revoked',
      FAILED:zh?'本次未完成':'Attempt failed', SKIPPED:zh?'上游未完成，已跳过':'Skipped after upstream failure',
    }[step.state];
    const action = pending || (failed ? (zh?'查看原因':'View reason') :
      step.state === 'COMPLETED' ? (zh?'执行详情':'View run details') : (zh?'查看进度':'View run'));
    return <li key={step.task_id} data-state={step.state} data-attention={!!pending}>
      <span><strong>{step.title}</strong>
        <small>{name(step.session_id)} · {pending || state}
          {team.round>1 && <> · {zh?'第 '+step.round+' 轮':'Round '+step.round}</>}
          {step.completed_at && <> · {formatDateTime(step.completed_at,locale)}</>}</small>
        {member?.desktop && <small>{desktopLabel(member.desktop,zh)}</small>}</span>
      {member?.desktop && step.run_id && <AgentDesktopView client={client} workId={workId} runId={step.run_id}
        sessionId={step.session_id} name={member.name} suffix={member.native_id_suffix || step.session_id.slice(-8)}
        grant={member.desktop} visible={visible} active={step.state==='RUNNING' || step.state==='STARTING'}/>}
      {step.run_id && <button type="button" aria-label={action+' · '+step.title}
        onClick={() => onOpenRun({sessionId:step.session_id,runId:step.run_id!})}>{action} ↗</button>}
      {step.handoff ? <TeamHandoffDetails value={step.handoff}/> : step.summary &&
        <p>{step.kind==='REVIEW' ? reviewFeedback(step.summary,zh) : step.summary}</p>}
    </li>;
  }

  return <section className="team-progress" aria-label={zh?'团队进度':'Team progress'}>
    <header>
      <strong>{zh ? '第 '+team.round+' / '+team.max_rounds+' 轮' : 'Round '+team.round+' / '+team.max_rounds}</strong>
      <span>{zh ? '带队' : 'Lead'} · {name(team.lead_session_id)}</span>
    </header>
    <ol className="team-route" aria-label={zh ? '本轮状态' : 'Round status'}>
      {stages.map(([key,label])=><li key={key} aria-current={key===team.phase?'step':undefined}>{label}</li>)}
    </ol>
    {team.max_runs!=null && team.runs_used!=null && <div className="team-spend" data-reached={team.runs_used>=team.max_runs}>
      <span>{zh?'已运行':'Runs'} <strong>{team.runs_used} / {team.max_runs}</strong> {zh?'次':''}</span>
      {team.max_parallel!=null && <span>{zh?'最多并行 '+team.max_parallel+' 项':'Up to '+team.max_parallel+' in parallel'}</span>}
    </div>}
    <details>
      <summary>{zh ? '目标与团队' : 'Goal and team'} · {team.session_ids.length}</summary>
      <p>{team.goal}</p>
      <small>{zh ? '验收标准' : 'Acceptance criteria'}</small><p>{team.criteria}</p>
      <small>{team.session_ids.map(name).join(zh ? '、' : ', ')}</small>
      <small>{zh ? '要求' : 'Requirement'} v{team.requirement_version} · {team.sharing_enabled ?
        (zh ? '共享工作资料' : 'Work sharing on') : (zh ? '仅团队交接' : 'Team handoffs only')}</small>
    </details>
    {team.result && <div className="team-result">
      <strong>{team.result.title} · v{team.result.version}</strong><p>{team.result.body}</p>
      {onOpenArtifact && <button type="button" className="desk-send"
        onClick={() => onOpenArtifact(team.result!.artifact_id,team.result!.version)}>
        {zh ? '打开最终成果' : 'Open final result'} ↗</button>}
    </div>}
    <TeamOpenIssues issues={team.open_issues}/>
    <TeamVerification client={client} workId={workId} team={team} name={name} onOpenRun={onOpenRun}/>
    {team.feedback && <div className="team-feedback"><strong>{zh ? '复核意见' : 'Review feedback'}</strong>
      <p>{reviewFeedback(team.feedback,zh)}</p></div>}
    {team.state==='HELD' && <p role="status">{team.reason_code==='TEAM_ROUND_LIMIT' && !team.can_resume
      ? (zh?'已达到总轮次上限，请核对复核意见。':'The full round limit has been reached. Check the feedback.')
      : teamReason(team.reason_code,zh)}</p>}
    {team.state==='PAUSED' && <p role="status">{zh ? '已暂停后续派工。正在执行的任务可继续完成。' :
      'Dispatch is paused. Active assignments can still finish.'}</p>}
    {steps.length>0 && <ul className="team-active-steps">{steps.map(record)}</ul>}
    {checkpoints.length>0 && <details key={team.id} className="team-checkpoints">
      <summary>{zh ? '已保存断点' : 'Saved checkpoints'} · {checkpoints.length}</summary>
      <ul>{checkpoints.map(record)}</ul></details>}
    {history.length>0 && <details className="team-attempts" open={team.state==='HELD' || undefined}>
      <summary>{zh ? '未完成的派工' : 'Unfinished assignments'} · {history.length}</summary>
      <ul>{history.map(record)}</ul></details>}

    <div className="team-actions">
      {terminal ? <button type="button" disabled={disabled} onClick={onNew}>{zh?'发起新协作':'New team run'}</button> :
        confirmStop ? <>
          <p>{zh ? '已保存的断点会保留。将请求停止正在执行的任务，并撤销后续派工。' :
            'Keep saved checkpoints, request cancellation of active runs, and revoke future assignments?'}</p>
          <button type="button" disabled={disabled} onClick={()=>setConfirmStop(false)}>{zh?'返回':'Back'}</button>
          <button type="button" disabled={disabled} onClick={()=>onControl('stop')}>{zh?'确认停止':'Confirm stop'}</button>
        </> : <>
          {team.state==='ACTIVE' ? <button type="button" disabled={disabled} onClick={()=>onControl('pause')}>
            {zh?'暂停后续派工':'Pause dispatch'}</button> :
            team.can_resume && <button type="button" className="desk-send" disabled={disabled} onClick={()=>onControl('resume')}>
              {team.reason_code==='TEAM_ROUND_LIMIT' ? (zh?'再授权一轮':'Authorize one more round') :
                (zh?'从断点继续':'Resume from checkpoint')}</button>}
          <button type="button" disabled={disabled} onClick={()=>setConfirmStop(true)}>{zh?'停止协作':'Stop team'}</button>
        </>}
    </div>
  </section>;
}
