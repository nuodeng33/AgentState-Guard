import { useState } from 'react';
import { canDispatch, runIsActive, type WorkSession } from '../api/execution';
import { eligibleForTeam, type TeamInstruction } from '../api/team';
import { useI18n } from '../i18n/I18nProvider';
import type { WorkRunActivity } from './WorkExecutionStatus';
import TeamPreview from './TeamPreview';

type Props = {
  workId: string;
  version: number;
  revision: number;
  sharing: boolean | null;
  sessions: WorkSession[];
  activity: WorkRunActivity[];
  sessionName: (session: WorkSession) => string;
  draft: TeamInstruction;
  onEdit: (draft: TeamInstruction) => void;
  onStart: (draft: TeamInstruction) => void;
  onAdd: (session?: WorkSession) => void;
  disabled: boolean;
  ready: boolean;
  expanded: boolean;
};

export default function TeamBrief({ workId, version, revision, sharing, sessions, activity, sessionName,
  draft, onEdit, onStart, onAdd, disabled, ready, expanded }: Props) {
  const zh = useI18n().locale === 'zh-CN';
  const [review, setReview] = useState<string | null>(null);
  const members = sessions.filter(s => s.work_id === workId && s.status !== 'ARCHIVED');
  const candidates = members.filter(s => !s.task_id);
  const taskMembers = members.filter(s => s.task_id && canDispatch(s));
  const selected = draft.session_ids.flatMap(id => candidates.filter(s => s.id === id));
  const eligible = (s: WorkSession) => eligibleForTeam(s, workId) &&
    !activity.some(item => item.session_id === s.id && runIsActive(item.state));
  const stale = draft.requirement_version !== version;
  const missing = selected.length !== draft.session_ids.length || selected.some(s => !eligible(s));
  const autoLead = selected.find(s => s.provider === 'DEEPSEEK_HARNESS') || selected.find(s => s.read_only) || selected[0];
  const lead = draft.lead_session_id || autoLead?.id;
  const standard = zh ? '逐项对照工作目标，交付可直接使用的结果，列明核验依据与未解决项。' :
    'Deliver a usable result. Check each goal and report evidence and unresolved items.';
  const criteria = draft.criteria.trim() || standard;
  const valid = !!draft.goal.trim() && !missing && !stale && ready && sharing !== null &&
    selected.length >= 2 && selected.length <= 8 && selected.some(s => s.id === lead);
  const signature = JSON.stringify([revision, sharing, draft, criteria, selected.map(s =>
    [s.id, sessionName(s), s.provider, s.source_id, s.native_session_id, s.scope_id, s.scope_root,
      s.read_only, s.dispatch_readiness?.state, s.dispatch_readiness?.source_kind])]);
  const current = valid && signature === review;

  function edit(changes: Partial<TeamInstruction>) {
    onEdit({ ...draft, ...changes });
    setReview(null);
  }

  function toggle(id: string) {
    const ids = draft.session_ids.includes(id) ? draft.session_ids.filter(i => i !== id) : [...draft.session_ids, id];
    edit({session_ids: ids, lead_session_id: draft.lead_session_id === id ? null : draft.lead_session_id});
  }

  function label(s: WorkSession) {
    const name = sessionName(s);
    return candidates.some(other => other !== s && sessionName(other) === name) ? name + ' · ' + s.id.slice(0, 8) : name;
  }

  function access(s: WorkSession) {
    if (s.provider === 'DEEPSEEK_HARNESS') return zh ? '仅文本' : 'Text only';
    return s.read_only ? (zh ? '只读' : 'Read only') : (zh ? '可写入' : 'Can write');
  }

  function scope(s: WorkSession, full = false) {
    const path = s.scope_root || s.scope_id;
    const location = full ? path : path?.split(/[\\/]/).filter(Boolean).pop() || path;
    const provider = s.provider === 'DEEPSEEK_HARNESS' ? 'DSH' : s.provider === 'CODEX' ? 'Codex' : s.provider;
    return <small title={path}>{provider} · {access(s)}
      {s.dispatch_readiness?.state === 'CAN_START' && (s.dispatch_readiness.source_kind === 'WSL' ?
        (zh ? ' · 按需启动 WSL' : ' · Starts WSL on demand') : (zh ? ' · 按需启动' : ' · On demand'))}
      {location && <> · <bdi>{location}</bdi></>}</small>;
  }

  const leader = selected.find(s=>s.id===lead);
  const preview = expanded && <TeamPreview lead={leader && label(leader)}
    workers={selected.filter(s=>s.id!==lead).map(label)} rounds={draft.max_rounds}/>;
  if (review) return <div className="team-review">
    {preview}
    <header><strong>{zh ? '核对授权范围' : 'Review team access'}</strong>
      <small>{zh ? '工作要求' : 'Requirement'} v{draft.requirement_version}</small></header>
    <p>{draft.goal}</p>
    <small>{draft.criteria.trim() ? (zh ? '验收标准' : 'Acceptance criteria') :
      (zh ? '默认验收标准' : 'Default acceptance criteria')}</small>
    <p>{criteria}</p>
    <ul className="team-hierarchy">
      {[...selected].sort((a,b) => Number(b.id===lead)-Number(a.id===lead)).map(s =>
        <li key={s.id}><strong>{label(s)}</strong>
          <span>{s.id === lead ? (zh ? '带队与复核' : 'Lead & review') : (zh ? '执行' : 'Execute')}</span>
          {scope(s,true)}</li>)}
    </ul>
    <p>{zh ? '只按需唤醒以上成员。团队内传递前序结果，带队人分配任务并复核，最多执行 ' + draft.max_rounds + ' 轮。' :
      'Only these members can be started on demand. They exchange prior results. The lead assigns and reviews up to ' + draft.max_rounds + ' rounds.'}</p>
    <small>{sharing === true ? (zh ? '已开启工作资料共享，将额外检索相关资料与进度。' : 'Work sharing adds relevant references and progress.') :
      (zh ? '团队交接只使用本次协作的上游结果。' : 'Handoffs use this team’s preceding results only.')}</small>

    {!current && <p role="alert">{zh ? '授权条件已变化，请返回核对选人和要求。' : 'The work or team changed. Check your selections again.'}</p>}
    <div className="team-actions">
      <button type="button" disabled={disabled} onClick={() => setReview(null)}>{zh ? '返回调整' : 'Edit team'}</button>
      <button type="button" className="desk-send" disabled={disabled || !current}
        onClick={() => onStart({...draft, goal:draft.goal.trim(), criteria})}>
        {zh ? '授权并开始协作' : 'Authorize and start'}</button>
    </div>
  </div>;

  return <div className="team-brief">
    {preview}
    <label>{zh ? '工作目标' : 'Goal'}
      <textarea value={draft.goal} rows={2} disabled={disabled} maxLength={4000}
        placeholder={zh ? '团队需要交出什么？' : 'What should the team deliver?'}
        onChange={e => edit({goal:e.target.value})}/></label>
    <label>{zh ? '验收标准（可选）' : 'Acceptance criteria (optional)'}
      <textarea aria-label={zh ? '验收标准' : 'Acceptance criteria'} value={draft.criteria} rows={zh?2:3}
        disabled={disabled} maxLength={2000} placeholder={standard}
        onChange={e => edit({criteria:e.target.value})}/></label>
    {stale && <p role="alert">{zh ? '要求已更新，先核对本次目标。' : 'Requirements changed. Check the goal.'}
      <button type="button" disabled={disabled} onClick={() => edit({requirement_version:version})}>
        {zh ? '采用要求' : 'Use requirement'} v{version}</button></p>}
    <fieldset className="team-members">
      <legend>{zh ? '本次成员' : 'Team members'} <small>{zh ? '已选 ' : 'Selected '}{selected.length} / 8</small></legend>
      {candidates.map(s => {
        const checked = draft.session_ids.includes(s.id);
        const available = eligible(s);
        return <label key={s.id} data-selected={checked}>
          <input type="checkbox" checked={checked} aria-label={label(s)}
            disabled={disabled || (!checked && (!available || selected.length >= 8))}
            onChange={() => toggle(s.id)}/>
          <span><strong>{label(s)}</strong>{scope(s)}</span>
          {!available && <small>{eligibleForTeam(s,workId) ? (zh ? '忙碌' : 'Busy') : (zh ? '不可用' : 'Unavailable')}</small>}
        </label>;
      })}
      {missing && <p role="alert">{zh ? '已选会话发生变化。' : 'A selected session changed.'}
        <button type="button" disabled={disabled} onClick={() => edit({session_ids:[],lead_session_id:null})}>
          {zh ? '重新选人' : 'Clear selections'}</button></p>}

      {selected.length < 2 && <small>{zh ? '选择至少两名成员。可以使用同一工具的独立会话。' :
        'Choose at least two agents. Separate sessions can use the same tool.'}</small>}
      {candidates.filter(eligible).length < 2 && <button type="button" disabled={disabled} onClick={() => onAdd()}>
        {zh ? '接入工作级会话' : 'Connect a work session'}</button>}
      {taskMembers.length > 0 && <details><summary>{zh ? '仅限指定任务的会话' : 'Task-specific sessions'} · {taskMembers.length}</summary>
        <small>{zh ? '为整项工作另建会话后即可选用。' : 'Create a separate work session to include this agent.'}</small>
        {taskMembers.map(s => <button type="button" key={s.id} disabled={disabled} onClick={() => onAdd(s)}>
          {zh ? '接入 ' : 'Connect '}{sessionName(s)} · {s.id.slice(0,8)}</button>)}
      </details>}
    </fieldset>
    <div className="team-settings">
      <label>{zh ? '带队人' : 'Lead'}
        <select disabled={disabled || !selected.length} value={draft.lead_session_id || ''}
          onChange={e => edit({lead_session_id:e.target.value || null})}>
          <option value="">{zh ? '自动选择' : 'Automatic'}{autoLead && ' · '+label(autoLead)}</option>
          {selected.map(s => <option key={s.id} value={s.id}>{label(s)}</option>)}
        </select></label>
      <label>{zh ? '轮次上限' : 'Round limit'}
        <select disabled={disabled} value={draft.max_rounds} onChange={e => edit({max_rounds:Number(e.target.value)})}>
          {Array.from({length:8},(_,i) => <option key={i+1} value={i+1}>{i+1}</option>)}
        </select></label>
    </div>
    <small>{draft.max_rounds===1 ? (zh ? '只执行一轮。复核未通过时，需要你再授权一轮。' :
      'Run once. Further work after a failed review needs your authorization.') :
      (zh ? '每轮由带队人复核。需要返工时自动交回，达到上限后暂停。' :
        'The lead reviews each round and sends work back as needed. The team pauses at the limit.')}</small>
    <button type="button" className="desk-send" disabled={disabled || !valid}
      onClick={() => setReview(signature)}>{zh ? '核对团队与权限' : 'Review team and permissions'}</button>
  </div>;
}
