import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { ApiActionError, type ApiClient } from '../api/client';
import { teamInProgress, type WorkTeam } from '../api/team';
import {
  canDispatch, dispatchEndpoint, executionBase, normalizeSession, readSharedContext, runIsActive, type ExecutionContextRef,
  type ExecutionPage, type SharedContext, type StartRunCommand, type WorkSession,
} from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import WorkSharedContext from './WorkSharedContext';
import WorkStagePlan, {type StageTask} from './WorkStagePlan';
import TeamPanel, {type TeamDraft} from './TeamPanel';
import DispatchWakeStatus, { dispatchFailure, wakeLabel, type WakeKind } from './DispatchWakeStatus';
import { formatDateTime } from '../i18n/format';
import type { ExecutionTarget, WorkRunActivity } from './WorkExecutionStatus';
import './WorkDispatch.css';
import AgentDesktopView from './AgentDesktopView';
import {desktopAccess, desktopLabel, type AgentDesktop} from '../api/agentDesktop';

export type DispatchObject = { kind: 'task' | 'artifact' | 'review'; id: string; version?: number; label: string };
type Assignment = {
  key: string; session: string; text: string; run?: string; error?: string;
  command?: StartRunCommand; endpoint?: string; wake?: WakeKind; pending?: boolean; preview?: SharedContext;
};
type Draft = { version: number; instruction: string; object?: DispatchObject; opened?:number; rows: Assignment[] };
const freshRow = (): Assignment => ({ key: crypto.randomUUID(), session: '', text: '' });

// A late receipt belongs to its original Work even after the operator navigates away.
export class DispatchDrafts {
  readonly teams = new Map<string, TeamDraft>();
  private values = new Map<string, Draft>();
  private listeners = new Set<() => void>();
  get(work: string, version: number) {
    let value = this.values.get(work);
    if (!value) { value = { version, instruction: '', rows: [freshRow()] }; this.values.set(work, value); }
    return value;
  }
  update(work: string, version: number, change: (value: Draft) => Draft) {
    this.values.set(work, change(this.get(work, version)));
    for (const listener of this.listeners) listener();
  }
  subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
}
const protectedRow = (row: Assignment) => Boolean(row.command || row.run || row.pending);
const sessionName = (item: WorkSession, source?: string) => (item.nickname || item.provider) + ' · ' + (source || item.source_id) + ' · ' + (item.native_session_id || item.id).slice(-8);
export type Participant = { id:string; task_id:string|null; name:string; desktop?:AgentDesktop; suffix?:string };
function memberLabel(item:WorkSession, names:Record<string,string>) {
  const provider = item.provider === 'CODEX' ? 'Codex' : item.provider === 'DEEPSEEK_HARNESS' ? 'DSH' : item.provider==='KIMI_CODE' ? 'Kimi Code' : item.provider;
  const environment = item.source_id === 'local' && /^[a-z]:/i.test(item.scope_root || '')
    ? 'Windows' : names[item.source_id] || item.source_id;
  return item.nickname || environment + ' ' + provider;
}
const marks = {
  person: 'M15 20v-2a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v2 M13 7a4 4 0 1 1-8 0a4 4 0 1 1 8 0 M18 7h4m-2-2v4',
  write: 'M4 20l4-1 11-11-3-3L5 16l-1 4 M14 7l3 3 M12 20h8',
  send: 'M21 3 3 10l7 3 3 8 8-18 M10 13 21 3',
  arrow: 'M3 12h17m-6-6 6 6-6 6',
  check: 'm4 12 5 5L20 6',
  reply: 'M4 11h10a6 6 0 0 1 6 6v2 M9 6l-5 5 5 5',
};
function Mark({name}:{name:keyof typeof marks}) {
  return <svg aria-hidden="true" className="dispatch-mark" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={marks[name]}/></svg>;
}

export default function WorkDispatch({ client, workId, version, revision, drafts, tasks, artifacts, visible,
  requirement = '', onOpenArtifact, teamOpener, onTeamChange, revealPlan,
  onCreate, onAgents, onManageSessions, onOpenRun, onRevision, onNewTask, onParticipants, opener, activity }: {
  client: ApiClient; workId: string; version: number; revision: number; drafts: DispatchDrafts;
  tasks: StageTask[]; artifacts: { id: string; title: string; version: number }[];
  visible: boolean; onCreate: (taskId?: string, fromSession?: WorkSession, forTeam?: boolean, forPlan?:boolean) => void; onAgents: () => void;
  requirement?: string; onOpenArtifact?: (id:string,version:number)=>void; teamOpener?:number; revealPlan?:boolean;
  onTeamChange?: (workId:string,team:WorkTeam|null)=>void;
  onOpenRun: (target: ExecutionTarget) => void; onRevision: (revision: number) => void;
  onManageSessions: () => void; activity: WorkRunActivity[];
  onNewTask?: () => void;
  onParticipants?: (workId:string, participants:Participant[]) => void;
  opener?: { value: DispatchObject; nonce: number } | null;
}) {
  const { locale } = useI18n(); const zh = locale === 'zh-CN'; const l = (en: string, cn: string) => zh ? cn : en;
  const base = executionBase(workId);
  const draft = useSyncExternalStore(drafts.subscribe, () => drafts.get(workId, version));
  const [catalog, setCatalog] = useState<{work:string; items:WorkSession[]; names:Record<string,string>} | null>(null);
  const sessions = catalog?.work === workId ? catalog.items : [];
  const sourceNames = catalog?.work === workId ? catalog.names : {};
  const participantName = (item:WorkSession) => {
    const name=memberLabel(item,sourceNames);
    const duplicate=sessions.some(s=>s.id!==item.id && s.status!=='ARCHIVED' && memberLabel(s,sourceNames)===name);
    return duplicate ? name+' · '+(item.native_session_id || item.id).slice(-8) : name;
  };
  const published = useRef('');
  const memberAccess = (item:WorkSession) => item.desktop ? desktopAccess(item.desktop,zh)
    : item.provider==='DEEPSEEK_HARNESS' || item.provider==='KIMI_CODE' ? l('Text review only','仅文本复核')
    : item.read_only ? l('Read only','只读') : l('Scoped write','范围内写入');
  const displayRecipient = (item:WorkSession) => sessionName(item, sourceNames[item.source_id]);
  const [more, setMore] = useState(false); const [page, setPage] = useState(0);
  const [sharing, setSharing] = useState<boolean | null>(null);
  const [grantBusy, setGrantBusy] = useState(false); const grantLock = useRef(false);
  const [busy, setBusy] = useState(false); const busyLock = useRef(false);
  const [catalogState, setCatalogState] = useState<'loading'|'ready'|'error'>('loading');
  const [refresh, setRefresh] = useState(0); const [notice, setNotice] = useState('');
  const [confirmation, setConfirmation] = useState<string[] | null>(null);
  const [drafting, setDrafting] = useState(false);
  const [customizing, setCustomizing] = useState(false);
  const [teamOpen,setTeamOpen] = useState(false);
  const [reservation,setReservation] = useState<{workId:string;ids:string[]} | null>(null);
  const reserved = reservation?.workId === workId ? reservation.ids : [];
  function updateTeam(id:string,team:WorkTeam|null) {
    setReservation(teamInProgress(team) ? {workId:id,ids:team.session_ids} : null);
    onTeamChange?.(id,team);
  }
  const teamArea = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!teamOpener) return;
    setTeamOpen(true);
    const frame=requestAnimationFrame(()=>{
      const toggle = teamArea.current?.querySelector<HTMLButtonElement>('.team-toggle');
      toggle?.focus({preventScroll:true});
      toggle?.scrollIntoView?.({block:'nearest'});
    });
    return ()=>cancelAnimationFrame(frame);
  },[teamOpener]);
  const input = useRef<HTMLTextAreaElement>(null);
  const alive = useRef(true); const [sharingError, setSharingError] = useState(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const change = (fn: (value: Draft) => Draft) => drafts.update(workId, version, fn);
  const edit = (fn: (value: Draft) => Draft) => { setConfirmation(null); setNotice(''); change(fn); };
  const editRow = (key: string, fn: (value: Assignment) => Assignment) => change(old => ({
    ...old, rows: old.rows.map(row => row.key === key ? fn(row) : row),
  }));
  const fixed = draft.rows.some(row => row.command && !row.run);
  const stale = draft.version !== version;
  const opts: DispatchObject[] = [
    ...tasks.filter(task=>!task.stage?.team_id).map(task => ({ kind: 'task' as const, id: task.id, label: task.title })),
    ...artifacts.map(item => ({ kind: 'artifact' as const, id: item.id, version: item.version, label: item.title })),
  ];
  if (draft.object && !opts.some(item => item.kind === draft.object?.kind && item.id === draft.object.id && item.version === draft.object.version)) opts.push(draft.object);
  const objectKey = (obj?: DispatchObject) => obj ? [obj.kind,obj.id,obj.version ?? ''].join(':') : '';
  const refs: ExecutionContextRef[] = draft.object && draft.object.kind !== 'task'
    ? [{ kind: draft.object.kind, ref_id: draft.object.id, ...(draft.object.version ? {version: draft.object.version} : {}) }] : [];
  const eligible = sessions.filter(item => !reserved.includes(item.id) && canDispatch(item) && !activity.some(run=>run.session_id===item.id && runIsActive(run.state)) &&
    (draft.object?.kind !== 'task' || item.task_id === draft.object.id));
  function chooseObject(object?: DispatchObject) {
    if (fixed || busyLock.current) return;
    setTeamOpen(false);
    edit(old => ({ ...old, object, rows: old.rows.filter(row => !row.run).map(row => ({
      ...row, preview: undefined, error: undefined,
      session: object?.kind === 'task' && sessions.find(item => item.id === row.session)?.task_id !== object.id ? '' : row.session,
    })) }));
    change(old => old.rows.length ? old : { ...old, rows: [freshRow()] });
    setDrafting(true);
    requestAnimationFrame(() => {
      input.current?.focus({preventScroll:true});
      if (window.matchMedia?.('(max-width: 720px)').matches) input.current?.scrollIntoView?.({block:'center'});
    });
  }
  useEffect(() => { setPage(0); setConfirmation(null); setCustomizing(false); setDrafting(false); }, [workId]);
  useEffect(() => {
    if (!opener || draft.opened === opener.nonce) return;
    change(old => ({ ...old, opened: opener.nonce }));
    if (fixed || busyLock.current) { setNotice(l('Finish the pending dispatch before changing its object.', '请先核对待确认的派工，再切换对象。')); return; }
    chooseObject(opener.value);
  }, [opener]);
  useEffect(() => {
    if (!visible) return;
    let live = true, timer:ReturnType<typeof setTimeout>;
    setCatalogState('loading');
    const sources=client.get<{items:{source_id:string;label:string}[]}>('/api/v1/discovery/sources').catch(()=>null);
    async function read() {
      try {
        const pages=await Promise.all(Array.from({length:page+1},(_,i)=>
          client.get<ExecutionPage<unknown>>(base+'/sessions?limit=50&offset='+i*50)));
        const sourceList=await sources;
        if(!live)return;
        if(pages.some(p=>!Array.isArray(p.items)))throw Error('INVALID_SESSION_LIST');
        const byId=new Map<string,WorkSession>();
        for(const result of pages)for(const value of result.items){
          const s=normalizeSession(value);
          if(s.work_id!==workId)throw Error('WRONG_WORK');
          byId.set(s.id,s);
        }
        const names=sourceList && Array.isArray(sourceList.items) ? Object.fromEntries(sourceList.items.map(s=>[s.source_id,s.label])) : {};
        setCatalog({work:workId, items:[...byId.values()], names});
        setMore(pages[pages.length-1].has_more);setCatalogState('ready');
      }catch{if(live)setCatalogState('error');}
      if(live)timer=setTimeout(poll,8000);
    }
    function poll(){
      if(document.visibilityState==='hidden')timer=setTimeout(poll,8000);
      else void read();
    }
    void read();
    return () => { live = false; clearTimeout(timer); };
  }, [client, base, workId, page, refresh, visible]);
  useEffect(() => {
    if (!onParticipants || !visible || catalog?.work !== workId) return;
    const members = catalog.items.filter(s=>s.status!=='ARCHIVED').map(s=>({id:s.id,task_id:s.task_id,name:participantName(s),
      ...(s.desktop ? {desktop:s.desktop,suffix:(s.native_session_id || s.id).slice(-8)} : {})}));
    const identity = JSON.stringify([workId,members]);
    if (identity !== published.current) { published.current = identity; onParticipants(workId,members); }
  }, [catalog, onParticipants, visible, workId]);
  useEffect(() => {
    if (!visible) return;
    let live = true;
    void client.get<{enabled: boolean}>(base + '/context-sharing').then(value => {
      if (typeof value.enabled !== 'boolean') throw new Error('INVALID_GRANT');
      if (live) {setSharing(value.enabled); setSharingError(false);}
    }).catch(() => {if (live) {setSharing(null); setSharingError(true);}});
    return () => { live = false; };
  }, [client, base, visible, revision, refresh]);
  async function grant() {
    if (grantLock.current || sharing === null) return;
    grantLock.current=true; setGrantBusy(true); setConfirmation(null);
    try {
      const result = await client.post<{enabled:boolean;revision:number}>(base+'/context-sharing', {
        request_id: crypto.randomUUID(), expected_revision: revision, enabled: !sharing,
      });
      if (alive.current) {setSharing(result.enabled); onRevision(result.revision); change(old => ({...old,rows:old.rows.map(row => ({...row,preview:undefined}))}));}
    } catch { if (alive.current) { setNotice(l('Sharing change was not confirmed. Reload before trying again.', '共享设置尚未确认，正在重新读取。')); setRefresh(n => n+1); } }
    finally {grantLock.current=false; if(alive.current)setGrantBusy(false);}
  }
  function valid(row: Assignment) {
    return !protectedRow(row) && eligible.some(s => s.id === row.session) &&
      Boolean((row.text || draft.instruction).trim()) &&
      draft.rows.filter(other => !other.run && other.session === row.session).length === 1;
  }
  function reason(err: unknown) {
    const code=err instanceof ApiActionError ? err.reasonCode : null;
    return dispatchFailure(code, zh) || l('Receipt unavailable. Retry to check the same request.', '尚未取得回执。重试将核对同一条请求。');
  }
  async function plan() {
    if (busyLock.current || fixed || stale || !draft.instruction.trim()) return;
    busyLock.current=true; setBusy(true); setConfirmation(null); setNotice('');
    const recipients=draft.rows.filter(row=>!row.run).map(row=>row.session);
    try {
      const result=await client.post<{rows:{session_id:string;input:string}[]}>(base+'/division-preview',{instruction:draft.instruction,session_ids:recipients});
      if (!Array.isArray(result.rows) || result.rows.length!==recipients.length || result.rows.some((r,i)=>r.session_id!==recipients[i] || !r.input?.trim())) throw new Error('INVALID_DRAFT');
      change(old=>({...old, rows:old.rows.map(row=>row.run?row:{...row,text:result.rows.find(r=>r.session_id===row.session)!.input,preview:undefined})}));
      if(alive.current)setCustomizing(true);
    } catch(err) {if(alive.current)setNotice(reason(err));}
    finally {busyLock.current=false;if(alive.current)setBusy(false);}
  }
  async function preview(row:Assignment) {
    if (busyLock.current || fixed || stale || !(row.text || draft.instruction).trim()) return;
    busyLock.current=true; setBusy(true);
    try {
      const value=readSharedContext(await client.post(base+'/context-preview',{input:row.text || draft.instruction,requirement_version:draft.version,context_refs:refs}));
      if(!value)throw new Error('INVALID_CONTEXT');
      editRow(row.key,old=>({...old,preview:value}));
    } catch {editRow(row.key,old=>({...old,preview:{status:'UNAVAILABLE',items:[]}}));}
    finally {busyLock.current=false;if(alive.current)setBusy(false);}
  }
  async function sendRow(row:Assignment) {
    const recipient=sessions.find(s=>s.id===row.session);
    if (!row.command && !recipient) return;
    const command=row.command ?? {request_id:crypto.randomUUID(), expected_revision:recipient!.revision,
      requirement_version:draft.version, input:(row.text||draft.instruction).trim(), context_refs:refs};
    const endpoint = row.endpoint || dispatchEndpoint(workId, recipient!);
    const wake = row.wake || (recipient?.dispatch_readiness?.state === 'CAN_START' ? recipient.dispatch_readiness.source_kind : undefined);
    editRow(row.key,old=>({...old,command,endpoint,wake,pending:true,error:undefined}));
    try {
      const result=await client.post<{run_id:string;session_id:string;revision:number}>(endpoint,command);
      if(!result.run_id || result.session_id!==row.session)throw new Error('INVALID_RECEIPT');
      editRow(row.key,old=>({...old,pending:false,run:result.run_id}));
      if(alive.current)setCatalog(old=>old?.work===workId ? {...old, items:old.items.map(item=>item.id===row.session?{...item,revision:Math.max(item.revision,result.revision)}:item)} : old);
    } catch(err) {
      const rejected=err instanceof ApiActionError && err.status>=400 && err.status<500;
      editRow(row.key,old=>({...old,pending:false,error:reason(err),command:rejected?undefined:command,
        endpoint:rejected?undefined:endpoint,wake:rejected?undefined:wake}));
      if(rejected && alive.current){setPage(0);setRefresh(value=>value+1);}
    }
  }
  async function dispatch(keys:string[], retry=false) {
    if (busyLock.current || grantLock.current || (!retry && (stale || catalogState!=='ready'))) return;
    const rows=draft.rows.filter(row=>keys.includes(row.key) && !row.pending && !row.run && (retry ? row.command : valid(row)));
    if(!rows.length) return;
    busyLock.current=true;setBusy(true);setConfirmation(null);
    try { await Promise.all(rows.map(sendRow)); }
    finally {busyLock.current=false;if(alive.current){setBusy(false);setPage(0);setRefresh(value=>value+1);}}
  }
  const ready=draft.rows.filter(row=>!row.run);
  const single=ready.length===1 && draft.rows.length===1;
  const nextRows = draft.rows.filter(row => !row.run && row.session);
  const participants = sessions.filter(item => item.status !== 'ARCHIVED').sort((a,b)=>{
    if (draft.object?.kind !== 'task') return 0;
    return Number(b.task_id===draft.object.id)-Number(a.task_id===draft.object.id);
  });
  const [allParticipants, setAllParticipants] = useState(false);
  function toggleRecipient(id: string) {
    edit(old => {
      const selected = old.rows.find(row => row.session === id && !row.run);
      if (selected && protectedRow(selected)) return old;
      const rows = old.rows.filter(row => row.session && row !== selected);
      if (!selected) rows.push({ ...freshRow(), session: id });
      return { ...old, rows: rows.length ? rows : [freshRow()] };
    });
  }
  const relevantActivity=activity.filter(item => draft.object?.kind!=='task' || item.task_id===draft.object.id);
  const outstanding=relevantActivity.filter(item=>(runIsActive(item.state) || ['FAILED','INTERRUPTED','UNCERTAIN'].includes(item.state)) &&
    (draft.object?.kind==='task' || draft.rows.some(row=>row.session===item.session_id) ||
      (runIsActive(item.state) && sessions.some(s=>s.id===item.session_id && s.desktop))));
  const finished=relevantActivity.filter(item=>['COMPLETED','CANCELLED'].includes(item.state));
  const stateName = (state:string) => ({
    COMPLETED:l('Execution ended','执行已结束'), CANCELLED:l('Stopped','已停止'),
    WAITING_INPUT:l('Needs input','等你回答'), WAITING_APPROVAL:l('Needs approval','等你审批'),
    UNCERTAIN:l('State unknown','待核对'), FAILED:l('Failed','执行失败'), INTERRUPTED:l('Interrupted','已中断'),
    CANCELLING:l('Stopping','正在停止'), FINALIZING:l('Collecting results','正在收集成果'),
    QUEUED:l('Queued','排队中'), DISPATCHING:l('Dispatching','正在派发'), RUNNING:l('Running','执行中'),
    READY:l('Ready for work','可派工'), CONNECTING:l('Connecting','正在连接'),
    DISCONNECTED:l('Disconnected','已断开'), UNAVAILABLE:l('Unavailable','不可用'),
  } as Record<string,string>)[state] || state;
  const selectedNames = nextRows.map(row=>sessions.find(s=>s.id===row.session)).filter((s):s is WorkSession=>Boolean(s)).map(participantName);
  const step = confirmation || (draft.rows.length && !ready.length) ? 2 : nextRows.length ? 1 : 0;
  const showComposer = participants.length > 0 || drafting || draft.instruction.length > 0 || draft.rows.some(row=>row.session);
  const boundTarget = (recipient?:WorkSession) => draft.object?.label || tasks.find(task=>task.id===recipient?.task_id)?.title || l('Entire work','整个工作');
  const targetLabel = draft.object?.label || [...new Set(nextRows.map(row=>boundTarget(sessions.find(s=>s.id===row.session))))].join('、') || l('Entire work','整个工作');
  function activityButton(item:WorkRunActivity) {
    const recipient=sessions.find(session=>session.id===item.session_id);
    const task=tasks.find(task=>task.id===item.task_id);
    const action = item.state==='WAITING_INPUT' ? l('Answer question','回答问题') : item.state==='WAITING_APPROVAL' ? l('Review request','处理审批')
      : item.state==='COMPLETED' ? l('View result','查看成果') : ['FAILED','INTERRUPTED','UNCERTAIN'].includes(item.state) ? l('Inspect execution','核对执行') : l('View progress','查看进度');
    return <li key={item.id}><span><strong>{recipient ? participantName(recipient) : item.provider}</strong> · {task?.title || l('Entire work','整个工作')}
      <small>{stateName(item.state)} · {formatDateTime(item.updated_at,locale)}</small></span>
      {recipient?.desktop && !task?.stage?.team_id && (recipient.task_id || null)===(item.task_id || null) &&
        <AgentDesktopView client={client} workId={workId} sessionId={item.session_id} runId={item.id}
        name={memberLabel(recipient,sourceNames)} suffix={(recipient.native_session_id || recipient.id).slice(-8)}
        grant={recipient.desktop} active={runIsActive(item.state)} visible={visible && !teamOpen}/>}
      <button type="button" onClick={()=>onOpenRun({sessionId:item.session_id,runId:item.id})}>{action} <span aria-hidden="true">↗</span></button></li>;
  }
  return <section className="desk-command" ref={teamArea} aria-label={l('Work coordination','工作协作')}>
    <header><h2>{l('Dispatch work','派工')}</h2>
      {teamOpen && reserved.length>0 ? <small>{zh?'已授权 '+reserved.length+' 人':reserved.length+' authorized agents'}</small> :
      <button type="button" className="desk-add" disabled={busy} onClick={()=>teamOpen ?
        onCreate(undefined,undefined,true) : onCreate(draft.object?.kind==='task'?draft.object.id:undefined)}>
        <span aria-hidden="true">＋ </span>{l('Add agent','加入 Agent')}
      </button>}
    </header>
    <TeamPanel key={workId} client={client} workId={workId} version={version} revision={revision}
      visible={visible} requirement={requirement} memory={drafts.teams} sessions={sessions} activity={activity}
      expanded={teamOpen} setExpanded={setTeamOpen} sessionName={participantName} onRevision={onRevision} onTeamChange={updateTeam}
      sharing={sharing} ready={catalogState==='ready' && !grantBusy && !busy && !fixed}
      onCreate={from=>onCreate(undefined,from,true)} onOpenRun={onOpenRun} onOpenArtifact={onOpenArtifact}/>
    <div hidden={teamOpen}>
    <ol className="dispatch-route" aria-label={l('Dispatch steps','派工步骤')}>
      {([['person',l('Choose agent','派给谁')],['write',l('Give instructions','做什么')],['send',l('Confirm dispatch','确认派发')]] as const).map(([icon,label],index)=>
        <li key={icon} aria-current={index===step?'step':undefined} className={index<step?'dispatch-done':undefined}>
          <Mark name={index<step?'check':icon}/><span>{label}</span>{index<2 && <Mark name="arrow"/>}
        </li>)}
    </ol>
    {catalogState==='ready' && !participants.length && <div className="dispatch-empty">
      <Mark name="person"/><div><strong>{l('Choose who will do the work','先接入负责这项工作的 Agent')}</strong>
      <small>{tasks.length ? l('Add an agent above and choose the task it can work on.','点「加入 Agent」，选择它要负责的任务。') : l('Add an agent to this work, or create its first task.','可以先加入 Agent，也可以先建一个任务。')}</small></div>
      {!tasks.length && onNewTask && <button type="button" onClick={onNewTask}>{l('Create task','创建任务')}</button>}
      {!drafting && !draft.instruction && <button type="button" onClick={()=>{setDrafting(true);requestAnimationFrame(()=>input.current?.focus());}}>{l('Write a draft','先写指令')}</button>}
    </div>}
    {participants.length > 0 && <div className="dispatch-roster" role="group" aria-label={l('Choose participants','选择协作成员')}>
      {(allParticipants ? participants : participants.slice(0,6)).map(item => {
        const selected = nextRows.some(row=>row.session===item.id);
        const executing = activity.find(row=>row.session_id===item.id && runIsActive(row.state));
        const task = tasks.find(task=>task.id===item.task_id);
        const name = participantName(item);
        const suffix = ' · '+(item.native_session_id || item.id).slice(-8);
        const needsTaskSession = draft.object?.kind === 'task' && draft.object.id !== item.task_id;
        const inTeam = reserved.includes(item.id);
        const readyHere = !inTeam && canDispatch(item) && (!executing || needsTaskSession);
        const readiness = item.dispatch_readiness;
        const connectionLabel = readiness?.state === 'CAN_START' && readiness.source_kind
          ? wakeLabel(readiness.source_kind, zh) : stateName(readiness?.state === 'UNAVAILABLE' ? 'UNAVAILABLE' : item.status);
        const actionName = needsTaskSession
          ? l('Create task session with ', '为此任务接入 ')
          : l('Assign to ', '指派给 ');
        return <button type="button" key={item.id} className="dispatch-person"
          aria-label={actionName+name+' · '+(task?.title || l('Entire work','整个工作'))+(name.endsWith(suffix)?'':suffix)}
          title={[displayRecipient(item), dispatchFailure(readiness?.reason_code, zh)].filter(Boolean).join(' · ')} aria-pressed={selected}
          disabled={busy || fixed || (!readyHere && !selected) || (!needsTaskSession && !selected && draft.rows.filter(row=>row.session).length>=8)}
          onClick={()=>{ if (needsTaskSession) onCreate(draft.object!.id,item); else toggleRecipient(item.id); }}>
          <span aria-hidden="true" className="dispatch-monogram">{(item.nickname || item.provider || 'A').slice(0,1).toUpperCase()}</span>
          <span className="dispatch-person-copy"><strong>{name}</strong>
          <small>{inTeam ? l('Reserved by team','自主协作中') : needsTaskSession && readyHere ? l('Set up for this task','为此任务接入') : (task?.title || l('Entire work','整个工作'))+' · '+(executing ? stateName(executing.state) : connectionLabel)}</small>
          {item.desktop && <small title={desktopLabel(item.desktop,zh)}>{desktopLabel(item.desktop,zh)}</small>}</span>
        </button>;
      })}
      {participants.length>6 && <button type="button" onClick={()=>setAllParticipants(!allParticipants)}>{allParticipants?l('Show fewer','收起'):l('Show all','全部成员')+' · '+participants.length}</button>}
    </div>}
    {outstanding.length>0 && <ul className="dispatch-activity" aria-label={l('Shared progress','共享进度')}>{outstanding.map(activityButton)}</ul>}
    {showComposer && ready.length>0 && !confirmation && <div className="dispatch-compose">
    {selectedNames.length>0 && <div className="dispatch-to"><Mark name="send"/><span>{l('To','收件人')} <strong>{selectedNames.join('、')}</strong></span><Mark name="arrow"/><span>{targetLabel}</span></div>}
    <textarea ref={input} aria-label={l('Work instruction','工作指令')} placeholder={(nextRows.length ? l('Write an instruction for the selected agents…','给选中的 Agent 写一条指令…') : participants.length ? l('Choose an agent above, then give an instruction…','点选上方成员，告诉它要做什么…') : l('Add an agent or draft its first instruction…','加入 Agent，或先写下第一条指令…'))}
      value={draft.instruction} disabled={busy || fixed} maxLength={4000} rows={2} onChange={e=>edit(old=>({...old,instruction:e.target.value,rows:old.rows.map(row=>({...row,preview:undefined}))}))}/>
<div className="dispatch-compose-foot">    <label className="dispatch-object"><select aria-label={l('Work object','工作对象')} value={objectKey(draft.object)} disabled={busy||fixed}
      onChange={e=>chooseObject(opts.find(item=>objectKey(item)===e.target.value))}>
      <option value="">{l('Entire work','整个工作')}</option>
      {opts.map(obj=><option key={objectKey(obj)} value={objectKey(obj)}>{obj.label}{obj.version ? ' · v'+obj.version : ''}</option>)}
    </select></label>
<small>{l('Requirement','要求')} v{draft.version}</small>
      {nextRows.length>0 && <button type="button" className="desk-send" disabled={busy||fixed||stale||catalogState!=='ready'||ready.length===0||!ready.every(valid)||grantBusy}
        onClick={()=>setConfirmation(ready.map(row=>row.key))}>{ready.length>1 ? l('Review parallel dispatch','核对并行派发') : l('Review instruction','核对指令')}</button>}
    </div></div>}
    {stale && <p>{l('Draft requirement','草稿依据要求')} v{draft.version} · {l('Current','当前')} v{version} <button type="button" disabled={busy||fixed} onClick={()=>edit(old=>({...old,version,rows:old.rows.map(row=>({...row,preview:undefined}))}))}>{l('Use current version','采用当前版本')}</button></p>}
    <div className="dispatch-assignments">{draft.rows.filter(row=>row.session && !confirmation?.includes(row.key)).map(row=>{
      const recipient=sessions.find(s=>s.id===row.session); const locked=busy||protectedRow(row);
      return <div className="dispatch-assignment" key={row.key}>
        {!single && <strong className="dispatch-row-label">{recipient ? participantName(recipient) : row.session}</strong>}
        {recipient && (row.text || row.preview) && <small className="dispatch-binding">{boundTarget(recipient)} · {memberAccess(recipient)} · {recipient.scope_root || recipient.scope_id}</small>}
        {(!single && customizing || row.text) && !row.run && <textarea rows={2} maxLength={4000} aria-label={l('Individual instruction','分工指令')} disabled={locked} value={row.text}
          placeholder={l('Use the work instruction, or specify this assignment','沿用工作指令，或填写这一项分工')} onChange={e=>{setConfirmation(null);editRow(row.key,old=>({...old,text:e.target.value,preview:undefined}));}}/>}
        {row.run ? <button type="button" onClick={()=>onOpenRun({sessionId:row.session,runId:row.run!})}>{l('View execution','查看执行')} · {row.run.slice(0,8)}</button> : <>
          {sharing && (row.text||draft.instruction).trim() && <button type="button" className="desk-add" disabled={locked || stale || !(row.text||draft.instruction).trim()} onClick={()=>void preview(row)}>{l('Preview shared material','预览自动附带资料')}</button>}
          {!single && valid(row) && <button type="button" disabled={busy||stale||fixed} onClick={()=>setConfirmation([row.key])}>{l('Dispatch only this row','仅派发这一项')}</button>}
        </>}
        {row.pending && (row.wake ? <DispatchWakeStatus client={client} workId={workId} sessionId={row.session} kind={row.wake}/>
          : <p role="status">{l('Waiting for dispatch receipt','等待派发回执')}</p>)}
        {row.preview && <WorkSharedContext value={row.preview}/>}
        {row.error && <p className="dispatch-error">{row.error} {row.command && <button type="button" disabled={busy} onClick={()=>void dispatch([row.key],true)}>{l('Retry same request','核对并重试')}</button>}</p>}
      </div>;
    })}</div>

    {confirmation && !stale && <div className="dispatch-confirmation">
      <small>{targetLabel} · {l('Requirement','要求')} v{draft.version}</small>
      {draft.rows.filter(row=>confirmation.includes(row.key)).map(row=>{
        const recipient=sessions.find(item=>item.id===row.session);
        return <div key={row.key}><strong>{recipient ? participantName(recipient) : row.session} → {boundTarget(recipient)}</strong>
          {recipient && <small>{memberAccess(recipient)} · {recipient.scope_root || recipient.scope_id}</small>}
          {recipient?.desktop && <small>{l('Background desktop','后台桌面')} · {desktopLabel(recipient.desktop,zh)}</small>}
          {recipient?.dispatch_readiness?.state==='CAN_START' && recipient.dispatch_readiness.source_kind && <small>{wakeLabel(recipient.dispatch_readiness.source_kind,zh)}</small>}
          <p>{(row.text || draft.instruction).trim()}</p></div>;
      })}
      <button type="button" className="desk-send" disabled={busy||!confirmation.every(key=>ready.some(row=>row.key===key&&valid(row)))} onClick={()=>void dispatch(confirmation)}><Mark name="send"/> {l('Confirm dispatch','确认派发')}</button>
      <button type="button" onClick={()=>setConfirmation(null)}>{l('Edit assignments','调整分工')}</button></div>}
    {ready.length===0 && <button type="button" className="desk-send" onClick={()=>edit(old=>({...old,instruction:'',version,rows:[freshRow()]}))}>{l('New instruction','下一条指令')}</button>}
    </div>
    {catalogState==='error' && <small>{l('Could not load recipients.','接收者暂未读到。')} <button type="button" onClick={()=>setRefresh(n=>n+1)}>{l('Reload recipients','重新读取接收者')}</button></small>}
    {more && <button type="button" disabled={catalogState==='loading'} onClick={()=>setPage(n=>n+1)}>{l('More sessions','更多会话')}</button>}
    <div hidden={teamOpen || reserved.length>0}>
    <WorkStagePlan key={workId} client={client} workId={workId} version={version} revision={revision} visible={visible && !teamOpen && !reserved.length} sharing={sharing} reveal={revealPlan}
      tasks={tasks} sessions={sessions} sessionLabel={participantName} activity={activity} onOpenRun={onOpenRun} onRevision={onRevision} onNewTask={onNewTask} onAddAgent={id=>onCreate(id,undefined,false,true)}/>
    </div>
    <div className="dispatch-options">
      {!teamOpen && ready.length>1 && <button type="button" aria-expanded={customizing} disabled={busy||fixed} onClick={()=>setCustomizing(!customizing)}>{l('Individual instructions','分别写分工')}</button>}
      {!teamOpen && ready.length>1 && <button type="button" disabled={busy||fixed||stale||!draft.instruction.trim()||!ready.every(valid)} onClick={()=>void plan()}>{l('Draft division with AI','请 AI 起草分工')}</button>}
      {finished.length>0 && <details className="dispatch-recent"><summary>{l('Recent execution results','最近执行结果')} · {finished.length}</summary>
        <ul className="dispatch-activity">{finished.map(activityButton)}</ul></details>}
      <details><summary>{l('Connections and sharing','接入与共享')}</summary>
        {sessions.some(s=>s.provider!=='KIMI_CODE' && s.status==='DISCONNECTED' && !canDispatch(s)) && <button type="button" onClick={onManageSessions}>{l('Reconnect a session','重连已有会话')}</button>}
        <button type="button" className="desk-add" onClick={onAgents}>{l('Link an observed agent','关联已发现的 Agent')}</button>
        <label><input type="checkbox" checked={sharing===true} disabled={sharing===null||busy||fixed||grantBusy} onChange={()=>void grant()}/>{l('Automatically send relevant excerpts and progress from this work to its agents','允许自动向执行者发送此工作的相关资料与进度')}</label>
        <small>{l('The local vector index belongs to this work. Turning sharing off clears the index and keeps the original material.',
          '本地向量索引按工作隔离。关闭共享时清除索引，原资料保留。')}</small>
        {reserved.length>0 && <p>{l('Changing sharing pauses future team assignments. A new team authorization will be needed.',
          '更改共享设置会暂停团队的后续派工，需按新权限重新授权。')}</p>}
        {sharingError && <button type="button" onClick={()=>setRefresh(n=>n+1)}>{l('Reload sharing setting','重新读取共享设置')}</button>}
      </details>
    </div>
    {notice && <p role="status">{notice}</p>}
  </section>;
}
