import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react';
import { useI18n } from '../i18n/I18nProvider';
import { runIsActive, type RunStatus } from '../api/execution';
import type { WorkTeam } from '../api/team';
import { TeamPreviewSlot } from '../components/TeamPreview';
import type { Participant } from '../components/WorkDispatch';
import type { ApiClient } from '../api/client';
import AgentDesktopView from '../components/AgentDesktopView';
import type { ExecutionTarget, WorkRunActivity } from '../components/WorkExecutionStatus';
import type { WorkArtifactEntry, WorkContentEntry } from './workContentTypes';
import { Icon } from './WorkVisuals';
import { workspaceCopy } from './workspaceCopy';
import { workExcerpt } from './workExcerpt';
import './workDesk.css';

type DeskItem = { kind: 'requirement' | 'task' | 'artifact'; ref_id: string; version: number | null };
type Contents = { open: boolean; allTasks: boolean; allArtifacts: boolean };
type DeskTask = WorkContentEntry;
type Edge = { from:string; to:string; d:string };
const ROOT = 'work-root';

function stageLevels(tasks: DeskTask[]) {
  const taskIds = new Set(tasks.map(t=>t.id));
  const remaining = new Map(tasks.map(task=>[task.id,(task.depends_on || []).filter(id=>taskIds.has(id))]));
  const levels: DeskTask[][] = [];
  while (remaining.size) {
    const layer=tasks.filter(task=>remaining.has(task.id) && remaining.get(task.id)!.every(parent=>!remaining.has(parent)));
    if (!layer.length) { levels.push(tasks.filter(task=>remaining.has(task.id))); break; }
    levels.push(layer);
    layer.forEach(task=>remaining.delete(task.id));
  }
  return levels;
}
type Output = { task_id: string; artifact_id: string; version: number; title: string; run_id: string };

const runSteps: Record<RunStatus, [string, string, string, string]> = {
  WAITING_INPUT: ['等待回答','Needs input','回答问题','Answer question'],
  WAITING_APPROVAL: ['等待审批','Needs approval','处理审批','Review approval'],
  UNCERTAIN: ['状态待确认','State unknown','核对执行','Check execution'],
  FAILED: ['执行失败','Execution failed','查看原因','View reason'],
  INTERRUPTED: ['执行中断','Interrupted','查看原因','View reason'],
  COMPLETED: ['执行结束','Execution ended','执行详情','View run details'],
  CANCELLED: ['已停止','Stopped','查看记录','View record'],
  PREPARING: ['准备中','Preparing','查看进度','View progress'],
  QUEUED: ['已排队','Queued','查看进度','View progress'],
  DISPATCHING: ['正在派发','Dispatching','查看进度','View progress'],
  RUNNING: ['执行中','Running','查看进度','View progress'],
  CANCELLING: ['正在停止','Stopping','查看进度','View progress'],
  FINALIZING: ['正在收集成果','Collecting results','查看进度','View progress'],
};

type Props = {
  work: {
    id: string;
    title: string;
    owner: string;
    updated_at?: string;
    requirement: string;
    requirement_version: number;
    tasks: DeskTask[];
    artifacts: WorkArtifactEntry[];
  };
  collaboration?: ReactNode;
  activity?: WorkRunActivity[];
  participants?: Participant[];
  desktopClient?: ApiClient;
  outputs?: Output[];
  onOpenRun?: (target: ExecutionTarget) => void;
  onTimeline?: (opener: HTMLButtonElement) => void;
  timelineDisabled?: boolean;
  onRelations?: () => void;
  onTeam?: () => void;
  team?: WorkTeam | null;
  onCompleteStage?: (id: string) => void;
  onAddStage?: (parentId: string) => void;
  onAssign?: (object: {kind:'task'|'artifact';id:string;version?:number;label:string}) => void;
  canOpen: boolean;
  contents: Contents;
  onContents: (next: Contents) => void;
  continueButton: RefObject<HTMLButtonElement>;
  onContinue: () => void;
  onOpen: (item: DeskItem, opener: string) => void;
  previewArtifact: (artifact: WorkArtifactEntry, mode?: 'excerpt') => ReactNode;
  onCreate: (kind: 'task' | 'artifact', opener: HTMLButtonElement) => void;
};

export default function WorkDesk({ work, canOpen, contents, onContents, continueButton, onContinue, onOpen, onCreate,
  previewArtifact, collaboration, onAssign, activity, participants = [], outputs = [], onOpenRun, onTimeline, timelineDisabled, onRelations, onTeam, team, onCompleteStage, onAddStage, desktopClient }: Props) {
  const { locale } = useI18n();
  const t = workspaceCopy[locale];
  const zh = locale === 'zh-CN';
  const contentsId = useId();
  const recentId = useId();
  const commandArea = useRef<HTMLDivElement>(null);
  const [teamPreviewSlot,setTeamPreviewSlot]=useState<HTMLDivElement|null>(null);
  const graph = useRef<HTMLDivElement>(null);
  const [edges,setEdges] = useState<Edge[]>([]);
  const [planPreview,setPlanPreview] = useState<Set<string>>(new Set());
  const levels=stageLevels(work.tasks);
  const nodeSignature=JSON.stringify(work.tasks.map(task=>[task.id,task.depends_on ?? []]));
  useLayoutEffect(()=>{
    const container=graph.current;
    if (!container || !contents.open) return;
    const nodes = Array.from(container.querySelectorAll<HTMLElement>('[data-stage-node]'));
    function measure() {
      const bounds=container!.getBoundingClientRect();
      if (!bounds.width) return;
      const positions=new Map(nodes.map(node=>[node.dataset.stageNode!,node.getBoundingClientRect()]));
      const next:Edge[]=[];
      for (const task of work.tasks) {
        const child=positions.get(task.id);
        if (!child) continue;
        const parents=task.depends_on?.length ? task.depends_on : [ROOT];
        parents.forEach((parent,index)=>{
          const from=positions.get(parent);
          if (!from || parent===task.id) return;
          const narrow=bounds.width<440;
          const startY=(narrow ? from.top+Math.min(27,from.height/2) : from.bottom)-bounds.top;
          const endY=(narrow ? child.top+Math.min(27,child.height/2) : child.top)-bounds.top;
          const startX=(narrow?from.left:from.left+from.width/2)-bounds.left;
          const endX=(narrow?child.left:child.left+child.width*(index+1)/(parents.length+1))-bounds.left;
          const channel=narrow ? Math.max(2,Math.min(startX,endX)-8-index*3) : startY+Math.max(6,(endY-startY)*.48);
          const far=endY-startY>50;
          const outer=endX<bounds.width/2 ? 1 : bounds.width-1;
          let d=`M${startX} ${startY} V${channel} H${endX} V${endY}`;
          if (narrow) d=`M${startX} ${startY} H${channel} V${endY} H${endX}`;
          else if (far) d=`M${startX} ${startY} v7 H${outer} V${endY-7} H${endX} V${endY}`;
          next.push({from:parent,to:task.id,d});
        });
      }
      setEdges(old=>JSON.stringify(old)===JSON.stringify(next)?old:next);
    }
    measure();
    const observer=typeof ResizeObserver==='function'?new ResizeObserver(measure):null;
    nodes.forEach(node=>observer?.observe(node));
    observer?.observe(container);
    window.addEventListener('resize',measure);
    return ()=>{observer?.disconnect();window.removeEventListener('resize',measure);};
  },[nodeSignature,contents.open,contents.allTasks]);
  function locateStage(id: string) {
    const node=Array.from(graph.current?.querySelectorAll<HTMLElement>('[data-stage-node]') ?? []).find(el=>el.dataset.stageNode===id);
    node?.scrollIntoView?.({block:'nearest'});node?.querySelector<HTMLButtonElement>('.desk-flow-task')?.focus();
  }
  const previewId = useId();
  const [preview, setPreview] = useState<string | null>(null);
  const previewTrigger = useRef<HTMLButtonElement | null>(null);
  const requirement = (version: number): DeskItem => ({ kind: 'requirement', ref_id: work.id, version });
  const updatedAt = work.updated_at && Number.isFinite(Date.parse(work.updated_at)) ? new Date(work.updated_at) : null;
  const excerpt = workExcerpt(work.requirement ?? '');
  const savedTime = (value: WorkArtifactEntry) => {
    const time = Date.parse(value.created_at ?? '');
    return Number.isFinite(time) ? time : -Infinity;
  };
  const artifacts = [...work.artifacts].sort((a, b) => savedTime(b) - savedTime(a) || b.version - a.version);
  const latest = artifacts[0];

  function togglePreview(id: string, opener: HTMLButtonElement) {
    previewTrigger.current = opener;
    setPreview(current => current === id ? null : id);
  }

  function closePreviewOnEscape(event: KeyboardEvent<HTMLElement>, id: string) {
    if (event.key !== 'Escape' || preview !== id) return;
    event.preventDefault();
    event.stopPropagation();
    setPreview(null);
    previewTrigger.current?.focus();
  }

  function assign(object: Parameters<NonNullable<Props['onAssign']>>[0]) {
    onAssign?.(object);
    commandArea.current?.scrollIntoView?.({block:'nearest'});
    commandArea.current?.focus({preventScroll:true});
  }

  function setContentsOpen(open: boolean) {
    if (!open) setPreview(null);
    onContents({ ...contents, open });
  }

  const create = (kind: 'artifact' | 'task') => <button className="desk-add" type="button" onClick={event => onCreate(kind, event.currentTarget)}>
    <Icon name="plus" size={14} />{kind === 'artifact' ? t.newArtifact : t.newTask}
  </button>;

  function renderArtifact(artifact: WorkArtifactEntry, featured = false) {
    const id = 'artifact:' + artifact.id + ':' + artifact.version;
    const inPreview = preview === id;
    const isCurrent = artifact.requirement_version === work.requirement_version;
    const Heading = featured ? 'h3' : 'div';

    return <>
      <Heading className="desk-artifact-heading">
        <button type="button" className="desk-open-artifact" data-desk-card={id} disabled={!canOpen} title={artifact.title}
          onKeyDown={event => {
            if (event.key === ' ') {
              event.preventDefault();
              if (!event.repeat) togglePreview(id, event.currentTarget);
            }
          }}
          onClick={() => onOpen({ kind: 'artifact', ref_id: artifact.id, version: artifact.version }, id)}>
          <span className="desk-file"><Icon name="artifact" size={17} /></span>
          <span className="desk-row-title">{artifact.title}</span>
          <span className="desk-version">v{artifact.version}</span>
          <span className="desk-arrow"><Icon name="back" size={14} /></span>
        </button>
      </Heading>
      <div className="desk-folio-actions">
        <button type="button" className="desk-origin" data-current={isCurrent}
          data-desk-card={'origin:' + id} disabled={!canOpen}
          onClick={() => onOpen(requirement(artifact.requirement_version), 'origin:' + id)}>
          <Icon name="link" size={13} />{zh ? '源自要求' : 'From requirement'} v{artifact.requirement_version}
        </button>
        {onAssign && <button type="button" className="desk-add" onClick={() => assign({kind:'artifact',id:artifact.id,version:artifact.version,label:artifact.title})}>
          {zh ? '交给下一位' : 'Hand off'}
        </button>}
        <button type="button" className="desk-peek-action"
          aria-label={(zh ? '速览 ' : 'Peek at ') + artifact.title} aria-expanded={inPreview}
          aria-controls={inPreview ? previewId : undefined} onClick={event => togglePreview(id, event.currentTarget)}>
          {inPreview ? (zh ? '收起速览' : 'Close preview') : (zh ? '速览' : 'Peek')}
        </button>
      </div>
      {inPreview ? <div className="desk-peek" id={previewId} role="region" aria-label={artifact.title}>
        {previewArtifact(artifact)}
      </div> : featured && <div className="desk-artifact-excerpt">
        {previewArtifact(artifact, 'excerpt')}
      </div>}
    </>;
  }

  function priority(run: WorkRunActivity) {
    if (['WAITING_INPUT','WAITING_APPROVAL','UNCERTAIN'].includes(run.state)) return 0;
    if (['FAILED','INTERRUPTED'].includes(run.state)) return 1;
    return runIsActive(run.state) ? 2 : 4;
  }

  const teamSteps = new Map(team?.steps.map(step => [step.task_id,step]));
  const taskRows = work.tasks.map(task => {
    const runs = (activity ?? []).filter(run => run.task_id === task.id).sort((a,b) =>
      (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0));
    const branches = new Map<string, { name: string; run?: WorkRunActivity }>();
    for (const run of runs) {
      if (branches.has(run.session_id)) continue;
      const agent = participants.find(person => person.id === run.session_id);
      const provider = run.provider === 'CODEX' ? 'Codex' : run.provider === 'DEEPSEEK_HARNESS' ? 'DSH' : run.provider;
      branches.set(run.session_id, { name: agent?.name || run.nickname || provider, run });
    }
    // The team receipt can arrive before the separate activity feed and outlive its recent-run limit.
    const step = teamSteps.get(task.id);
    if (team && step?.run_id && step.run_state && runSteps[step.run_state] && !branches.has(step.session_id)) {
      const member = team.members?.find(m=>m.session_id===step.session_id);
      branches.set(step.session_id, {name: member?.name || task.assignee || step.session_id.slice(0,8),run:{
        id:step.run_id,session_id:step.session_id,task_id:task.id,state:step.run_state,
        provider:member?.provider || '',requirement_version:team.requirement_version,
        updated_at:step.completed_at || step.activated_at || '',
      }});
    }
    const sealed = task.stage;
    if (sealed?.state === 'COMPLETED' && sealed.run_id && sealed.session_id && sealed.provider && sealed.completed_at && sealed.requirement_version) {
      const name = sealed.agent_name === 'CODEX' ? 'Codex' : sealed.agent_name === 'DEEPSEEK_HARNESS' ? 'DSH' : sealed.agent_name;
      branches.set(sealed.session_id,{name:name || sealed.provider,run:{
        id:sealed.run_id,session_id:sealed.session_id,task_id:task.id,state:'COMPLETED',provider:sealed.provider,
        requirement_version:sealed.requirement_version,updated_at:sealed.completed_at,
      }});
    }
    for (const person of participants) {
      if (person.task_id === task.id && !branches.has(person.id)) branches.set(person.id, { name: person.name });
    }
    const latestRanks = Array.from(branches.values()).flatMap(branch => branch.run ? [priority(branch.run)] : []);
    return { task, branches, rank: latestRanks.length ? Math.min(...latestRanks) : 3 };
  });
  // Completed branches remain visible even after their sessions leave the roster.
  const owners=new Map<string,Set<string>>();
  for (const {branches} of taskRows) for (const [id,branch] of branches) {
    if (!owners.has(branch.name)) owners.set(branch.name,new Set());
    owners.get(branch.name)!.add(id);
  }
  const tasksById=new Map(taskRows.map(item=>[item.task.id,item]));
  const attention=taskRows.filter(row=>row.task.stage?.state!=='COMPLETED' &&
    !['SKIPPED','FAILED','REVOKED'].includes(teamSteps.get(row.task.id)?.state || row.task.stage?.plan_state || '')).flatMap(row=>
    Array.from(row.branches.values()).flatMap(branch=>branch.run && priority(branch.run)<=1 ?
      [{task:row.task,run:branch.run,name:branch.name}] : []));

  function taskFlow({task, branches, rank}: typeof taskRows[number]) {
    const id = 'task:' + task.id;
    const linkedOutputs = outputs.filter(output => output.task_id === task.id);
    const attached = new Set<string>();
    function outputLink(output: Output) {
      const key = 'task-output:' + task.id + ':' + output.artifact_id + ':' + output.version;
      return <button type="button" className="desk-flow-output" key={key} data-desk-card={key} disabled={!canOpen}
        onClick={() => onOpen({kind:'artifact',ref_id:output.artifact_id,version:output.version},key)}>
        <Icon name="artifact" size={13}/>{output.title} <span>v{output.version}</span>
      </button>;
    }
    const stage=task.stage;
    const step=teamSteps.get(task.id);
    const autonomous=!!step || !!stage?.team_id;
    const planState=step?.state || stage?.plan_state;
    const failed=planState==='FAILED', skipped=planState==='SKIPPED';
    const revoked=autonomous && planState==='REVOKED';
    const done=stage?.state==='COMPLETED';
    const running = Array.from(branches.values()).some(branch => branch.run && runIsActive(branch.run.state));
    const deferred=stage?.state==='WAITING' && stage.plan_state==='WAITING';
    const previewOpen=planPreview.has(task.id);
    const tone=done?'done':skipped||revoked?'waiting':failed?'attention':deferred?'planned':rank<=1?'attention':stage?.state==='ACTIVE'?'active':'waiting';
    const owner=done ? stage.assignee || task.assignee : task.assignee;
    const status=failed?(zh?'本次未完成':'Attempt failed'):skipped?(zh?'已跳过':'Skipped'):revoked?(zh?'已撤销':'Revoked'):
      done?(zh?'阶段已完成':'Stage complete'):deferred?(zh?'后续计划':'Planned stage'):
      rank<=1?(zh?'等我处理':'Needs attention'):stage?.state==='ACTIVE'?(zh?'当前阶段':'Current stage'):
      stage?.state==='WAITING'?(zh?'等待前置阶段':'Waiting on predecessors'):(zh?'阶段':'Stage');
    const parents=task.depends_on || [];
    const plannedState=planState && ({
      WAITING:zh?'按计划等待':'Planned', STARTING:zh?'正在启动派工':'Starting dispatch', RUNNING:zh?'已按计划派工':'Dispatched by plan',
      COMPLETED:zh?'计划步骤已结束':'Plan step ended',HELD:zh?'自动派工暂停':'Automatic dispatch held', REVOKED:zh?'派工授权已撤销':'Dispatch authorization revoked',
      FAILED:zh?'执行失败，保留记录':'Execution failed, record retained',SKIPPED:zh?'前序任务未完成，本次未派工':'Prerequisite failed, not dispatched'
    }[planState]);
    return <li key={id} className="desk-stage-card" data-stage-node={task.id} data-stage-tone={tone}
      data-branched={branches.size>1} data-linked={Boolean(branches.size || linkedOutputs.length)}>
      <div className="desk-stage-cap"><span className="desk-stage-state">{done ? '✓ ' : ''}{status}</span>
        {step && <small>{zh ? '第 '+step.round+' 轮' : 'Round '+step.round} · {step.kind==='PLAN' ?
          (zh?'分工':'Plan') : step.kind==='EXECUTE' ? (zh?'执行':'Work') : (zh?'复核':'Review')}</small>}
        {deferred && <button type="button" aria-expanded={previewOpen}
          onClick={()=>setPlanPreview(current=>{const next=new Set(current);if(next.has(task.id))next.delete(task.id);else next.add(task.id);return next;})}>
          {previewOpen ? (zh?'收起预览':'Close preview') : (zh?'预览计划':'Preview plan')}
        </button>}
      </div>
      <div className="desk-flow-source">
        <button type="button" className="desk-flow-task" data-desk-card={id} disabled={!canOpen} title={(zh?'打开阶段详情':'Open stage details')+' · '+task.title}
          onClick={() => onOpen({kind:'task',ref_id:task.id,version:null},id)}>
          <Icon name="task" size={15}/><span>{task.title}</span><span className="desk-stage-open" aria-hidden="true">›</span>
        </button>
        {owner && (!autonomous || !branches.size) && <small>{zh ? '负责人' : 'Owner'} · {owner}</small>}

      </div>
      {(!deferred || previewOpen) && <>
        {parents.length>0 && <div className="desk-stage-parents"><span>{zh?'接续':'After'}</span>{parents.map(parent=>
          tasksById.has(parent) ? <button key={parent} type="button" onClick={()=>locateStage(parent)}>{tasksById.get(parent)!.task.title}</button>
            : <span key={parent}>{parent}</span>)}</div>}
        {planState && (!autonomous || !branches.size) && <small className="desk-stage-plan">{plannedState}{!autonomous && stage?.planned_agent && ' · '+(zh?'计划执行者 ':'Planned agent ')+stage.planned_agent}</small>}
      <div className="desk-flow-branches">
        {Array.from(branches).sort(([,a],[,b])=>(a.run?priority(a.run):3)-(b.run?priority(b.run):3)).map(([sessionId,{name,run}]) => {
          const person=participants.find(s=>s.id===sessionId);
          const member=team?.members?.find(s=>s.session_id===sessionId);
          const grant=stage?.team_id && (step?.run_id!==run?.id || step?.kind!=='EXECUTE') ?
            undefined : member?.desktop || person?.desktop;
          const recorded=stage?.session_id===sessionId && stage?.run_id===run?.id ? stage.native_id_suffix : null;
          const suffix=recorded || member?.native_id_suffix || person?.suffix || sessionId.slice(-8);
          const identify=grant || (owners.get(name)?.size || 0)>1;
          const display=grant && member ? member.name : name;
          const actor=identify && !display.endsWith(' · '+suffix) ? display+' · '+suffix : display;
          const steps = run && runSteps[run.state];
          const produced=linkedOutputs.filter(output=>output.run_id===run?.id);
          produced.forEach(output=>attached.add(output.run_id));
          return <div className="desk-flow-branch" key={sessionId}>
            <div className="desk-flow-agent"><span className="desk-actor-mark" aria-hidden="true">{(name||'A').slice(0,1).toUpperCase()}</span>
              <span>{actor || (zh?'执行会话':'Execution session')}</span></div>
            {run && steps && <div className="desk-flow-end" data-tone={priority(run)===0?'attention':priority(run)===1?'issue':runIsActive(run.state)?'active':'ended'}>
              <span className="desk-flow-state">{steps[zh ? 0 : 1]}</span>
              {desktopClient && grant && <AgentDesktopView client={desktopClient} workId={work.id} runId={run.id}
                sessionId={sessionId} name={member?.name || name} suffix={suffix} grant={grant} active={runIsActive(run.state)}/>}
              {onOpenRun && <button type="button" className="desk-flow-action" aria-label={(steps[zh?2:3])+' · '+actor+' · '+task.title}
                onClick={()=>onOpenRun({sessionId,runId:run.id})}>{steps[zh?2:3]}<span aria-hidden="true"> ↗</span></button>}
              {produced.map(outputLink)}
            </div>}
            {!run && <span className="desk-no-run">{activity===undefined ? (zh?'执行状态尚未读到':'Execution status unavailable') : (zh?'暂无执行记录':'No recorded execution')}</span>}
          </div>;
        })}
        {linkedOutputs.filter(output=>!attached.has(output.run_id)).map(output=><div className="desk-flow-direct" key={output.run_id+output.artifact_id+output.version}>{outputLink(output)}</div>)}
        {!branches.size && !linkedOutputs.length && !autonomous && <span className="desk-no-run">{activity === undefined ?
          (zh?'执行状态尚未读到':'Execution status unavailable') : (zh?'暂无执行记录':'No recorded execution')}</span>}

      </div>
      <div className="desk-stage-actions">
        {failed && !branches.size && stage?.planned_session_id && stage.plan_run_id && onOpenRun && <button type="button"
          onClick={()=>onOpenRun({sessionId:stage.planned_session_id!,runId:stage.plan_run_id!})}>{zh?'查看原因':'View reason'} ↗</button>}
        {onAssign && !autonomous && !done && !running && stage?.state!=='WAITING' && !['WAITING','STARTING','RUNNING','HELD'].includes(stage?.plan_state || '') && <button type="button" className="desk-task-assign" aria-label={(zh?'给任务派工':'Assign task')+' · '+task.title}
          onClick={()=>assign({kind:'task',id:task.id,label:task.title})}>{zh?'派工':'Assign'}</button>}
        {onCompleteStage && !autonomous && !running && stage?.state==='ACTIVE' && !['WAITING','STARTING','RUNNING','HELD'].includes(stage.plan_state || '') &&
          <button type="button" onClick={()=>onCompleteStage(task.id)}>{zh?'完成阶段':'Complete stage'}</button>}
        {onAddStage && !autonomous && <button type="button" onClick={()=>onAddStage(task.id)}><Icon name="plus" size={12}/>
          {done ? (zh?'添加下一阶段':'Add next stage') : (zh?'规划下一阶段':'Plan next stage')}</button>}
        {done && stage.completed_at && <time dateTime={stage.completed_at}>
          {stage.source==='AUTHORIZED_RUN' ? (zh?'按计划完成于 ':'Plan completed ') : (zh?'完成于 ':'Completed ')}
          {new Date(stage.completed_at).toLocaleDateString(locale,{month:'short',day:'numeric'})}
        </time>}
      </div></>}
    </li>;
  }

  return <div className="work-desk">
    <aside className="desk-contents" aria-label={t.currentContents}>
      <div className="desk-entry-bar">
        <div className="desk-entry-actions">
          {onTeam && collaboration && <button type="button" className="desk-continue desk-open-team"
            aria-label={zh?'前往自主协作':'Go to autonomous team'} onClick={()=>{
            onTeam();
            requestAnimationFrame(()=>{
              commandArea.current?.scrollIntoView?.({block:'start'});
              commandArea.current?.querySelector<HTMLButtonElement>('.team-toggle')?.focus({preventScroll:true});
            });
          }}><Icon name="board" size={15}/>{zh ? '自主协作' : 'Team'}</button>}
          {onRelations && <button type="button" className="desk-continue" onClick={onRelations} disabled={!canOpen}><Icon name="link" size={15}/>{zh ? '查看关系图' : 'Open relationship map'}</button>}
          <button type="button" className="desk-continue" ref={continueButton} onClick={onContinue} disabled={!canOpen} title={zh ? '回到可缩放的卡片现场' : 'Return to the zoomable card workbench'}>
            <Icon name="board" size={16} />{t.continueBoard}
          </button>
        </div>
        <button type="button" className="desk-contents-toggle" aria-label={t.currentContents} aria-expanded={contents.open}
          aria-controls={contentsId+' '+recentId} onClick={()=>setContentsOpen(!contents.open)}>
          {zh ? '工作内容' : 'Work contents'}<span aria-hidden="true" className="desk-chevron"/>
        </button>
      </div>
      <div className="desk-main-grid" data-command={Boolean(collaboration)}>
        <section className="desk-tasks" aria-label={t.tasksHeading}>
          {contents.open && attention.length>0 && <div className="desk-stage-attention">
            <strong>{zh?'等我处理':'Needs your attention'}</strong>
            {attention.map(({task,run,name})=><button key={run.id} type="button"
              onClick={()=>onOpenRun ? onOpenRun({sessionId:run.session_id,runId:run.id}) : locateStage(task.id)}>
              {task.title} · {name} · {runSteps[run.state][zh?2:3]} <span aria-hidden="true">↗</span>
            </button>)}
          </div>}
          <div className="desk-stage-map" ref={graph}>
            <svg className="desk-stage-lines" aria-hidden="true">
              {contents.open && edges.map(edge=><path key={edge.from+'>'+edge.to} data-from={edge.from} data-to={edge.to} d={edge.d}/>)}
            </svg>
            <div className="desk-root-card" data-stage-node={ROOT}>
              <div className="desk-root-actions">
                <div className="desk-root-label"><Icon name="board" size={13}/>{zh?'工作主卡':'Work card'}</div>
                {onTimeline && <button type="button" className="desk-open-history" data-desk-card="timeline" aria-haspopup="dialog"
                  disabled={timelineDisabled} onClick={event=>onTimeline(event.currentTarget)}>
                  <svg width="16" height="16" viewBox="0 0 18 18" fill="none" stroke="currentColor"
                    strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="M3 2.5h11v8H8l-3.5 3v-3H3zM6 6.5h5M9.5 13.5h3.5l2.5 2v-2H17V6"/>
                  </svg>
                  {zh?'协作记录':'Collaboration history'}
                </button>}
              </div>
              <header className="desk-heading">
                <div className="desk-identity">
                  <h1>{work.title}</h1>
                  <div className="desk-meta">
                    {work.owner && <span>{work.owner}</span>}
                    {updatedAt && <time dateTime={work.updated_at}>
                      {t.updated} {updatedAt.toLocaleDateString(locale, {month:'short',day:'numeric',year:'numeric'})}
                    </time>}
                  </div>
                </div>
              </header>
              <section className="desk-requirement" aria-label={t.current}>
                <header className="desk-document-heading">
                  <h2>{t.current}</h2>
                </header>
                <button type="button" className="desk-sheet" data-desk-card="current" disabled={!canOpen}
                  aria-label={t.open + ' ' + work.title} onClick={() => onOpen(requirement(work.requirement_version), 'current')}>
                  <span className="desk-sheet-label"><Icon name="requirement" size={17} /><span className="desk-version">v{work.requirement_version}</span></span>
                  <span className="desk-excerpt">
                    {excerpt.length ? excerpt.map((line, index) => <span key={index}>{line}</span>) : <span>{work.requirement ? (zh ? '在工作台查看完整要求' : 'Read the full requirement in the workbench') : (zh ? '这份要求暂无正文' : 'This requirement has no text')}</span>}
                  </span>
                  <span className="desk-open-note">{zh ? '打开要求正文' : 'Read requirement'}<span className="desk-arrow"><Icon name="back" size={15} /></span></span>
                </button>
              </section>
            </div>
            <div className="desk-stage-tree" id={contentsId} hidden={!contents.open}>
              {levels.map((layer,index)=><ul aria-label={index===0 ? (zh?'从主卡开始的阶段':'Stages from the work card') : (zh?'后续阶段':'Following stages')}
                key={index} className="desk-stage-level" style={{'--stage-indent':Math.min(index+1,3)*9+'px'} as React.CSSProperties}>
                {layer.map(task=>taskFlow(tasksById.get(task.id)!))}
              </ul>)}
              {!work.tasks.length && collaboration && <div ref={setTeamPreviewSlot} className="desk-team-preview"/>}
              {!work.tasks.length && <button type="button" className="desk-next-button" aria-label={t.newTask} onClick={event=>onCreate('task',event.currentTarget)}>
                <span className="desk-next-icon"><Icon name="plus" size={16}/></span><span>{zh?'添加第一项任务':'Add the first task'}</span>
                <span className="desk-arrow"><Icon name="back" size={14}/></span>
              </button>}
            </div>
          </div>
          {work.tasks.length>0 && contents.open && create('task')}
        </section>
        {collaboration && <div className="desk-command-column" ref={commandArea} tabIndex={-1} role="region" aria-label={zh?'派工面板':'Dispatch panel'}>
          <TeamPreviewSlot.Provider value={teamPreviewSlot}>{collaboration}</TeamPreviewSlot.Provider>
        </div>}
        <div className="desk-results" id={recentId} hidden={!contents.open}>
          {latest && <section className="desk-outcomes" aria-label={t.artifactsHeading} hidden={!contents.open}
            onKeyDown={event => closePreviewOnEscape(event, 'artifact:' + latest.id + ':' + latest.version)}>
            <header className="desk-document-heading">
              <h2>{zh ? '最近成果' : 'Recent artifact'}</h2>
              {create('artifact')}
            </header>
            {contents.open && renderArtifact(latest, true)}
          </section>}
          {artifacts.length > 1 && <section className="desk-archive" aria-label={zh ? '其他成果' : 'Other artifacts'}>
            <header className="desk-section-head"><h2>{zh ? '其他成果' : 'Other artifacts'}</h2></header>
            <ul className="desk-folios">
              {artifacts.slice(1, contents.allArtifacts ? undefined : 2).map(artifact => {
                const id = 'artifact:' + artifact.id + ':' + artifact.version;
                return <li className="desk-folio" key={id} onKeyDown={event => closePreviewOnEscape(event, id)}>
                  {renderArtifact(artifact)}
                </li>;
              })}
            </ul>
            {artifacts.length > 2 && <button type="button" className="desk-show-all" aria-expanded={contents.allArtifacts}
              onClick={() => onContents({ ...contents, allArtifacts: !contents.allArtifacts })}>
              {contents.allArtifacts ? (zh ? '仅看最近成果' : 'Show recent artifacts') : (zh ? '查看全部成果' : 'All artifacts')} <span>{artifacts.length}</span>
            </button>}
          </section>}
          {!latest && <section className="desk-empty-line" aria-label={t.artifactsHeading}><span>{t.none}</span>{create('artifact')}</section>}
        </div>
      </div>
    </aside>
  </div>;
}
