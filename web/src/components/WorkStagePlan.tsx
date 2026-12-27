import { useEffect, useRef, useState } from 'react';
import { ApiActionError, type ApiClient } from '../api/client';
import { canDispatch, executionBase, type WorkSession } from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import type { ExecutionTarget, WorkRunActivity } from './WorkExecutionStatus';

export type StageTask = {id:string; title:string; depends_on?:string[]; stage?:{state:string;requirement_version?:number|null;team_id?:string}};
type Choice = {task_id:string; session_id:string; instruction:string};
type Step = Choice & {depends_on:string[]; state:string; reason_code?:string|null; run_id?:string|null};
type Plan = {id:string; work_id?:string; state:string; revision:number; requirement_version:number; reason_code?:string|null; steps:Step[]; mode?:string};
type Snapshot = {plan:Plan|null; work_revision:number};
type Intent = {path:string; body:{request_id:string;expected_revision:number;requirement_version?:number;consent?:true;steps?:Choice[]}};
type Props = {
  reveal?: boolean;
  client:ApiClient; workId:string; version:number; revision:number; visible:boolean; sharing:boolean|null; tasks:StageTask[];
  sessions:WorkSession[]; sessionLabel:(s:WorkSession)=>string; activity:WorkRunActivity[];
  onRevision:(revision:number)=>void; onOpenRun:(target:ExecutionTarget)=>void; onNewTask?:()=>void; onAddAgent?:(taskId:string)=>void;
};
const isActive = (plan:Plan|null) => plan?.state==='ACTIVE' || plan?.state==='HELD' || plan?.state==='PAUSED';

export default function WorkStagePlan({client,workId,version,revision,visible,sharing,tasks,sessions,
  sessionLabel,activity,onRevision,onOpenRun,onNewTask,onAddAgent,reveal}:Props) {
  const zh=useI18n().locale==='zh-CN';
  const l=(en:string,cn:string)=>zh?cn:en;
  const endpoint=executionBase(workId)+'/stage-plan';
  const [expanded,setExpanded]=useState(false);
  const toggle=useRef<HTMLButtonElement>(null);
  useEffect(()=>{
    if (!reveal) return;
    setExpanded(true);
    const frame=requestAnimationFrame(()=>{
      toggle.current?.focus({preventScroll:true});
      toggle.current?.scrollIntoView?.({block:'start'});
    });
    return ()=>cancelAnimationFrame(frame);
  },[reveal]);
  const [snapshot,setSnapshot]=useState<Snapshot|null>(null);
  const [unreadable,setUnreadable]=useState(false);
  const [refresh,setRefresh]=useState(0);
  const [editingNew,setEditingNew]=useState(false);
  const [choices,setChoices]=useState<Choice[]>([]);
  const [review,setReview]=useState<{key:string;revision:number;version:number}|null>(null);
  const [intent,setIntent]=useState<Intent|null>(null);
  const [sending,setSending]=useState(false);
  const [error,setError]=useState('');
  const lock=useRef(false);
  const mounted=useRef(true);
  const reader=useRef(0);
  const plan=snapshot?.plan?.mode==='TEAM' ? null : snapshot?.plan || null;
  const active=isActive(plan);
  useEffect(()=>{mounted.current=true;return ()=>{mounted.current=false;};},[]);
  useEffect(()=>{
    if(!visible)return;
    let live=true, timer:ReturnType<typeof setTimeout>;
    async function read(){
      const seq=++reader.current;
      try{
        const data=await client.get<Snapshot>(endpoint);
        if(!data || !('plan' in data) || (data.plan && (!Array.isArray(data.plan.steps) || data.plan.work_id && data.plan.work_id!==workId)))throw Error();
        if(live && seq===reader.current){setSnapshot(data);setUnreadable(false);}
      }catch{if(live && seq===reader.current)setUnreadable(true);}
      if(live && (expanded || active))timer=setTimeout(()=>void read(),expanded?3000:12000);
    }
    void read();
    return ()=>{live=false;clearTimeout(timer);};
  },[client,endpoint,workId,visible,expanded,active,refresh]);

  const name=(id:string)=>{
    const task=tasks.find(t=>t.id===id);
    const previous=task?.stage?.requirement_version;
    return task && previous && previous!==version ? task.title+' · '+l('Requirement','要求')+' v'+previous : task?.title ?? id;
  };
  const session=(id:string)=>sessions.find(s=>s.id===id);
  const candidates=(id:string)=>sessions.filter(s=>s.work_id===workId && s.provider!=='KIMI_CODE' && canDispatch(s) && (!s.task_id || s.task_id===id));
  const selected=new Map(choices.map(c=>[c.task_id,c]));
  const manualTasks=tasks.filter(t=>!t.stage?.team_id);
  const rows=manualTasks.flatMap(t=>selected.has(t.id)?[{task:t,choice:selected.get(t.id)!}]:[]);
  const missing=[...new Set(rows.flatMap(({task})=>(task.depends_on || []).filter(id=>!selected.has(id) && tasks.find(t=>t.id===id)?.stage?.state!=='COMPLETED')))];
  const ready=rows.length>0 && rows.length<=32 && rows.length===choices.length && !missing.length && rows.every(({task,choice})=>
    task.stage?.state!=='COMPLETED' && choice.instruction.trim() && candidates(task.id).some(s=>s.id===choice.session_id));
  const key=JSON.stringify([sharing,rows.map(({task,choice})=>{
    const s=session(choice.session_id);
    return [choice,task.depends_on || [],s?.scope_root,s?.scope_id,s?.read_only];
  })]);
  const reviewed=review?.key===key && review.revision===revision && review.version===version && ready;
  const updating=sending || Boolean(intent);
  const completedText=l('Completion requires a successful run and collected workspace results.','完成条件 · 运行成功，且已收集目录结果。');
  const modes:Record<string,string>={ACTIVE:l('Active','执行中'),HELD:l('Needs attention','需要处理'),COMPLETED:l('Completed','已完成'),REVOKED:l('Revoked','已撤销'),
    WAITING:l('Waiting','待派发'),STARTING:l('Starting','正在启动'),RUNNING:l('Running','执行中')};
  const reasons:Record<string,string>={
    STAGE_PLAN_ALREADY_ACTIVE:l('This work already has an active plan.','此工作已有执行中的计划。'),
    PENDING_INSTRUCTION_SLOT_OCCUPIED:l('Resolve the queued or held instruction for this session first.','此会话已有待执行或待核对的下一条指令，请先处理。'),
    STAGE_PLAN_TASK_MISMATCH:l('Choose a session bound to this task or to the whole work.','请选择负责此任务或整个工作的会话。'),
    STAGE_PLAN_DEPENDENCY_MISSING:l('Include the unfinished prerequisites.','请选入尚未完成的前置任务。'),
    STAGE_PLAN_OUTPUT_INCOMPLETE:l('The previous output is incomplete. Check the original run before sharing it.', '前一步的输出不完整，派发已暂停。请先核对原始执行记录。'),
    STAGE_PLAN_INPUT_CHANGED:l('The assignments changed. Review the plan again.','分工条件已变动，请重新核对计划。'),
    STAGE_PLAN_REVOKED:l('Future dispatches have been revoked.','后续派工已撤销。'),
    WORK_REQUIREMENT_CHANGED:l('The requirement changed. Review the new version.','工作要求已更新，请核对新版本。'),
  };
  const reason=(code?:string|null)=>code ? (reasons[code] || code) : '';
  function revise(next:Choice[]) {setChoices(next);setReview(null);setError('');}
  const access=(s:WorkSession)=>s.provider==='DEEPSEEK_HARNESS'?l('Text review only','仅文本复核'):s.read_only?l('Read only','只读'):l('Scoped write','范围内写入');
  function binding(s?:WorkSession){return s ? <small>{access(s)} · <bdi>{s.scope_root || s.scope_id}</bdi>
    {s.dispatch_readiness?.state==='CAN_START' && <> · {l('Starts in background','可后台启动')}</>}</small> : null;}

  async function send(command:Intent) {
    if(lock.current)return;
    lock.current=true;setSending(true);setIntent(command);setError('');
    try{
      const value=await client.post<Snapshot>(command.path,command.body);
      if(!value?.plan || !Array.isArray(value.plan.steps) || value.plan.work_id && value.plan.work_id!==workId)throw Error();
      if(!mounted.current)return;
      ++reader.current;
      setSnapshot(value);setIntent(null);setReview(null);setChoices([]);setEditingNew(false);setUnreadable(false);
      if(value.work_revision>revision)onRevision(value.work_revision);
      setRefresh(n=>n+1);
    }catch(err){
      if(!mounted.current)return;
      if(err instanceof ApiActionError && err.status>=400 && err.status<500) {
        setError(reason(err.reasonCode) || l('Review the work and try again.','请重新核对工作状态。'));
        setIntent(null);setReview(null);
      }else setError(l('The receipt is missing. Check the original request.','尚未收到回执，可核对原请求。'));
      setRefresh(n=>n+1);
    }finally{lock.current=false;if(mounted.current)setSending(false);}
  }
  function authorize(){
    if(!reviewed || active || updating || unreadable || sharing===null)return;
    void send({path:endpoint,body:{request_id:crypto.randomUUID(),expected_revision:revision,requirement_version:version,consent:true,
      steps:rows.map(({choice})=>({...choice,instruction:choice.instruction.trim()}))}});
  }
  const showPlan=plan && (active || !editingNew);
  if (snapshot?.plan?.mode==='TEAM' && isActive(snapshot.plan)) return null;
  return <section className="stage-plan" aria-label={l('Automatic dispatch plan','自动派工计划')}>
    <button type="button" ref={toggle} className="stage-plan-toggle" aria-expanded={expanded} onClick={()=>setExpanded(v=>!v)}>
      <svg aria-hidden="true" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.7"><rect x="2.5" y="4" width="6" height="6" rx="1.5"/><rect x="15" y="14" width="6" height="6" rx="1.5"/><path d="M6 10v4a3 3 0 0 0 3 3h6"/></svg>
      <strong>{l('Automatic dispatch plan','自动派工计划')}</strong>{plan && <small>{modes[plan.state] || plan.state} · {plan.steps.filter(s=>s.state==='COMPLETED').length}/{plan.steps.length}</small>}
      <span aria-hidden="true">{expanded?'⌃':'⌄'}</span></button>
    {expanded && <div className="stage-plan-body">
      {unreadable && <p>{l('Could not read the plan.','暂时无法读取计划。')} <button type="button" onClick={()=>setRefresh(n=>n+1)}>{l('Reload plan','重新读取计划')}</button></p>}
      {!snapshot && !unreadable && <p>{l('Loading plan…','正在读取计划…')}</p>}
      {showPlan && <><p><strong>{modes[plan.state] || plan.state}</strong> · {l('Requirement','要求')} v{plan.requirement_version}</p>
        <small>{completedText}</small>
        <ol className="stage-plan-list">{plan.steps.map(step=>{
          const s=session(step.session_id), run=activity.find(r=>r.id===step.run_id);
          const action=run?.state==='WAITING_APPROVAL'?l('Review request','处理审批'):run?.state==='WAITING_INPUT'?l('Answer question','回答问题')
            :step.state==='COMPLETED'?l('View result','查看成果'):l('View execution','查看执行');
          return <li key={step.task_id} data-state={step.state}><header><strong>{name(step.task_id)}</strong><span>{modes[step.state] || step.state}</span></header>
            <small>{s?sessionLabel(s):step.session_id.slice(0,8)}{step.depends_on.length?' · '+l('After ','前置 ')+step.depends_on.map(name).join('、'):''}</small>
            {binding(s)}<p>{step.instruction}</p>
            {step.state==='HELD' && <small>{reason(step.reason_code)}</small>}
            {step.run_id && <button type="button" onClick={()=>onOpenRun({sessionId:step.session_id,runId:step.run_id!})}>{action} ↗</button>}</li>;
        })}</ol>
        {plan.state==='HELD' && plan.reason_code && <p>{reason(plan.reason_code)}</p>}
        {active ? <button type="button" disabled={updating || unreadable} onClick={()=>void send({path:endpoint+'/'+encodeURIComponent(plan.id)+'/revoke',
          body:{request_id:crypto.randomUUID(),expected_revision:plan.revision}})}>{l('Revoke remaining dispatches','撤销未派发步骤')}</button>
          : <button type="button" disabled={updating} onClick={()=>{setEditingNew(true);revise([]);}}>{l('Create another plan','新建计划')}</button>}
      </>}
      {snapshot && !showPlan && <><p>{review ? l('Review every assignment before authorizing it.','请逐项核对后授权。') :
        l('Select tasks. After authorization, each step starts when its prerequisites finish.','选择任务。授权后，前置任务完成时会自动派发下一步。')}</p>
        {manualTasks.length===0 && onNewTask && <button type="button" onClick={onNewTask}>{l('Create task','创建任务')}</button>}
        {review ? <><small>{l('Requirement','要求')} v{review.version} · {completedText}</small>
          <p>{sharing===true ? l('Later agents will receive excerpts of their direct predecessors’ output.','后续执行者会收到直接前置阶段的输出摘录。') :
            sharing===false ? l('Only task dependencies are shared. Earlier output text is omitted.','仅传递依赖关系，不附上前一阶段的输出正文。') :
            l('Waiting to verify this work’s sharing setting.','等待读取此工作的资料共享设置。')}</p>
          <ol className="stage-plan-list">{rows.map(({task,choice})=>{
            const s=session(choice.session_id);
            return <li key={task.id} data-state="DRAFT"><header><strong>{task.title}</strong><span>{s?sessionLabel(s):choice.session_id}</span></header>
              <small>{l('After','前置任务')} · {task.depends_on?.length?task.depends_on.map(name).join('、'):l('None','无')}</small>
              {binding(s)}<p>{choice.instruction}</p></li>;
          })}</ol>{!reviewed && <p>{l('The work or selected sessions changed. Review it again.','工作或所选会话已变化，请返回重新核对。')}</p>}
          <div className="stage-plan-actions"><button type="button" className="desk-send" disabled={updating || !reviewed || unreadable || sharing===null} onClick={authorize}>{l('Authorize automatic dispatch','授权自动派工')}</button>
            <button type="button" disabled={updating} onClick={()=>setReview(null)}>{l('Edit plan','调整计划')}</button></div></>
        : <><ul className="stage-task-picker">{manualTasks.map(t=>{
          const c=selected.get(t.id), available=candidates(t.id);
          return <li key={t.id}><label><input type="checkbox" checked={Boolean(c)} disabled={updating||t.stage?.state==='COMPLETED'||(!c && choices.length>=32)}
            onChange={()=>revise(c?choices.filter(r=>r!==c):[...choices,{task_id:t.id,session_id:'',instruction:''}])}/>{t.title}
            {t.stage?.state==='COMPLETED' && <small>{modes.COMPLETED}</small>}</label>
            {c && <div className="stage-choice"><small>{l('After','前置任务')} · {t.depends_on?.length?t.depends_on.map(name).join('、'):l('None','无')}</small>
              <label>{l('Agent','执行者')}<select aria-label={l('Agent for ','执行者 · ')+t.title} value={c.session_id} disabled={updating}
                onChange={e=>revise(choices.map(r=>r===c?{...c,session_id:e.target.value}:r))}>
                <option value="">{available.length?l('Choose an agent','选择执行者'):l('No eligible session','尚无可派工会话')}</option>
                {available.map(s=><option value={s.id} key={s.id}>{sessionLabel(s)} · {s.id.slice(0,8)}</option>)}
              </select></label>{!available.length && onAddAgent && <button type="button" onClick={()=>onAddAgent(t.id)}>{l('Add an agent for this task','为此任务接入 Agent')}</button>}{binding(session(c.session_id))}
              <textarea aria-label={l('Instruction for ','步骤指令 · ')+t.title} placeholder={l('What should this agent deliver?','这一步具体要交付什么？')} maxLength={4000}
                value={c.instruction} disabled={updating} rows={2} onChange={e=>revise(choices.map(r=>r===c?{...c,instruction:e.target.value}:r))}/></div>}</li>;
        })}</ul>{choices.length>=32 && <small>{l('This plan has reached its 32-step limit.','此计划已选满 32 步。')}</small>}
        {missing.length>0 && <small>{l('Also select unfinished prerequisites','请一并选择未完成的前置任务')} · {missing.map(name).join('、')}</small>}
        {choices.length>0 && <div className="stage-plan-actions"><small>{completedText}</small><button type="button" disabled={!ready || unreadable || updating}
          onClick={()=>setReview({key,revision,version})}>{l('Review entire plan','核对整个计划')}</button></div>}</>}
      </>}
      {error && <p>{error} {intent && <button type="button" disabled={sending} onClick={()=>void send(intent)}>{l('Check same request','核对原请求')}</button>}</p>}
    </div>}
  </section>;
}
