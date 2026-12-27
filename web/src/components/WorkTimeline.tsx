import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ApiRequestError, type ApiClient } from '../api/client';
import { mergeTimeline, readTimeline, timelinePath, type TimelineItem, type TimelineLink,
  type TimelineMember, type TimelinePage } from '../api/timeline';
import { useI18n } from '../i18n/I18nProvider';
import { Icon } from '../pages/WorkVisuals';
import type { ExecutionTarget } from './WorkExecutionStatus';
import { teamReason } from './TeamProgress';
import './WorkTimeline.css';

type Props = {
  client: ApiClient;
  workId: string;
  title: string;
  visible: boolean;
  onClose: () => void;
  onOpenRun: (target: ExecutionTarget, opener: HTMLButtonElement) => void;
  onOpenArtifact?: (id: string, version: number) => void;
};

const kinds = {
  GUIDANCE:['中途引导','Guidance'],
  INSTRUCTION: ['指令','Instruction'], ASSIGNMENT: ['分工','Assignment'], HANDOFF: ['交接','Handoff'],
  PROGRESS: ['进展','Progress'], REPORT: ['汇报','Report'], REVIEW: ['复核','Review'],
  QUESTION: ['提问','Question'], APPROVAL: ['审批','Approval'], RESPONSE: ['答复','Response'],
  INTERRUPTION: ['中断','Interruption'], DELIVERY: ['成果','Result'],
};
const states = {
  REJECTED:['未接受','Rejected'],
  RECORDED: ['已记录','Recorded'], QUEUED: ['已排队','Queued'], SENDING: ['发送中','Sending'],
  ACCEPTED: ['运行已接收','Run accepted'], WAITING: ['待处理','Needs attention'], SENT: ['已发送','Sent'],
  COMPLETED: ['已完成','Completed'], FAILED: ['失败','Failed'], CANCELLED: ['已取消','Cancelled'],
  UNCERTAIN: ['待核实','Unconfirmed'], HELD: ['暂停中','On hold'],
};

function status(row: TimelineItem, zh: boolean) {
  if (row.kind==='GUIDANCE' && row.state==='ACCEPTED') return zh?'当前回合已接收':'Accepted in this turn';
  if (row.kind==='DELIVERY' && ['RECORDED','COMPLETED'].includes(row.state)) return zh?'已保存':'Saved';
  if (row.kind==='REVIEW' && row.state==='COMPLETED') return zh?'复核结束':'Review ended';
  if (row.kind==='ASSIGNMENT' && !row.destination && ['RECORDED','QUEUED'].includes(row.state)) {
    return zh?'待派发':'Awaiting dispatch';
  }
  if (row.kind==='QUESTION' && row.state==='WAITING') return zh?'等待回答':'Awaiting reply';
  if (row.kind==='APPROVAL' && row.state==='WAITING') return zh?'等待审批':'Awaiting approval';
  return states[row.state][zh?0:1];
}

function reason(code: string, zh: boolean) {
  if (code==='RUN_RECONCILIATION_REQUIRED') return zh?'运行结果待核对，请查看执行记录。':'Check the execution record to verify the outcome.';
  if (code==='RUN_HANDOFF_CONFIRMED') return zh?'已确认交接，原运行中断。':'Handoff confirmed. The previous run was interrupted.';
  return teamReason(code,zh);
}

function memberLabels(members: TimelineMember[], zh:boolean) {
  const label = (p:TimelineMember) => {
    const provider = p.provider==='DEEPSEEK_HARNESS' ? 'DSH' : p.provider==='CODEX' ? 'Codex' : p.provider;
    const name = p.name.trim();
    const who = !name || name===p.provider || name===provider ? provider : name+' · '+provider;
    return who+' · '+(p.native_id_suffix || p.session_id.slice(-8));
  };
  const counts = new Map<string, number>();
  for (const person of members) counts.set(label(person),(counts.get(label(person)) ?? 0)+1);
  return new Map(members.map(person => {
    const display = label(person)+(counts.get(label(person))!>1 ? ' · '+person.session_id : '');
    return [person.session_id, display + (person.archived ? (zh?'（已归档）':' (archived)') : '')];
  }));
}

function eventTarget(link: TimelineLink): ExecutionTarget {
  const target: ExecutionTarget = {sessionId:link.session_id, runId:link.run_id};
  if (link.event_seq!==null) target.eventSeq=link.event_seq;
  return target;
}

type EntryProps = Pick<Props,'onOpenRun'|'onOpenArtifact'> & {
  row: TimelineItem; labels: Map<string,string>; time: string; zh: boolean;
};

function Entry({row,labels,time,zh,onOpenRun,onOpenArtifact}:EntryProps) {
  const [expanded,setExpanded]=useState(false);
  const {from,to,state,kind,origin,destination,artifact_id,version}=row;
  const sender = from ? labels.get(from) : kind==='INSTRUCTION'||kind==='GUIDANCE'||kind==='RESPONSE' ? (zh?'你':'You') : 'ASG';
  const receiver = to ? labels.get(to) : ['APPROVAL','QUESTION'].includes(kind) ? (zh?'你':'You') : null;
  const attention = ['WAITING','UNCERTAIN','HELD'].includes(state);
  const tone = state==='FAILED'||state==='REJECTED'||kind==='INTERRUPTION' ? 'error' : attention ? 'attention'
    : kind==='DELIVERY' ? 'result' : ['ASSIGNMENT','HANDOFF','INSTRUCTION'].includes(kind) ? 'route' : 'note';
  const draft = row.draft_role;
  const heading = draft==='PLAN' ? (zh?'分工草稿':'Assignment draft')
    : draft==='REVIEW' ? (zh?'复核草稿':'Review draft') : kinds[kind][zh?0:1];
  const duplicate = origin && destination && origin.session_id===destination.session_id &&
    origin.run_id===destination.run_id && origin.event_seq===destination.event_seq;
  const text = draft==='PLAN' ? (zh?'这份草稿未派发。实际分工见派工记录。':'Not dispatched. See the assignments for actual recipients.')
    : draft==='REVIEW' ? (zh?'这份草稿未用于验收。以最终复核记录为准。':'Not used for acceptance. See the final review.')
    : row.text.trim();
  const excerpt = Array.from(text.split('\n',4).join('\n')).slice(0,120).join('').trimEnd();
  const long = excerpt.length < text.length;
  const preview = long && !expanded ? excerpt+'…' : text;
  function open(link:TimelineLink, label:string) {
    const reference = (zh?'运行 ':'Run ') + link.run_id.slice(-8) +
      (link.event_seq!==null ? (zh?' · 事件 #':' · Event #')+link.event_seq : '');
    const person=labels.get(link.session_id);
    return <button type="button" title={reference} aria-label={[label,person,reference].join(' · ')}
      onClick={e=>onOpenRun(eventTarget(link), e.currentTarget)}>{label}
      {link.event_seq!==null && <span className="timeline-ref">#{link.event_seq}</span>}
      <Icon name="expand" size={12}/></button>;
  }
  const review = kind==='APPROVAL' || kind==='QUESTION';
  const sourceAction = review && state==='WAITING' ? (kind==='QUESTION' ? (zh?'去回答':'Reply') : (zh?'去审批':'Review request'))
    : kind==='RESPONSE' ? (zh?'原请求':'Original request')
    : kind==='INTERRUPTION' ? (zh?'查看原因':'View reason')
    : origin?.event_seq ? (zh?'查看原文':'Source event') : (zh?'来源运行':'Source run');
  return <li className="timeline-entry" data-tone={tone} data-timeline-id={row.id}>
    <time dateTime={row.at} title={row.at}>{time}</time>
    <div className="timeline-content">
      <div className="timeline-facts"><strong>{heading}</strong>
        {row.round && !row.task_title?.endsWith('第 '+row.round+' 轮') && <span>{zh?'第 '+row.round+' 轮':'Round '+row.round}</span>}
        <span className="timeline-state">{status(row,zh)}</span>
      </div>
      <div className="timeline-direction"><bdi>{sender}</bdi>
        {receiver && <span className="timeline-receiver"><span className="timeline-arrow" aria-label={zh?'发给':'to'}>→</span><bdi>{receiver}</bdi></span>}
      </div>
      {row.task_title && row.task_title!==text && <div className="timeline-task">{row.task_title}</div>}
      {text ? <p dir="auto">{preview}</p> : kind==='RESPONSE' && <p>{zh?'答复内容不在此展示。':'Response content is not shown here.'}</p>}
      {long && <button type="button" className="timeline-toggle" aria-expanded={expanded}
        onClick={()=>setExpanded(value=>!value)}>{expanded ? (zh?'收起':'Show less') :
          row.truncated ? (zh?'展开摘录':'Expand excerpt') : (zh?'展开全文':'Show full text')}</button>}
      {row.truncated && !draft && <small>{zh?'此处仅显示摘录':'Excerpt only'}</small>}
      {row.reason_code && (attention || tone==='error') && <small title={row.reason_code}>{zh?'原因':'Reason'} · {reason(row.reason_code,zh)}</small>}
      {(origin || destination || (artifact_id && version && onOpenArtifact)) && <div className="timeline-links">
        {origin && open(origin,sourceAction)}
        {destination && !duplicate && open(destination,kind==='RESPONSE' ? (zh?'答复记录':'Response event') :
          kind==='GUIDANCE' ? (zh?'引导回执':'Guidance receipt') :
          (review || kind==='INTERRUPTION') && !origin ? sourceAction :
          (zh?'接收运行':'Receiving run'))}
        {artifact_id && version && onOpenArtifact && <button type="button"
          onClick={()=>onOpenArtifact(artifact_id,version)}>{zh?'打开成果':'Open result'} v{version} <Icon name="expand" size={12}/></button>}
      </div>}
    </div>
  </li>;
}

function transientRead(error:unknown) {
  return error instanceof ApiRequestError && (error.status===503 ||
    error.status===null && (error.reasonCode==='API_REQUEST_TIMEOUT' || error.message==='API unreachable'));
}

type Direction='first'|'earlier'|'reset';

function History({client,workId,visible,member,transfersOnly,onMembers,...actions}:Pick<Props,'client'|'workId'|'visible'|'onOpenRun'|'onOpenArtifact'> & {
  member:string; transfersOnly:boolean; onMembers:(members:TimelineMember[])=>void;
}) {
  const {locale}=useI18n();
  const zh=locale==='zh-CN';
  const [page,setPage]=useState<TimelinePage|null>(null);
  const [busy,setBusy]=useState<'first'|'earlier'|null>(null);
  const [failed,setFailed]=useState<'first'|'earlier'|'cursor'|null>(null);
  const [away,setAway]=useState(false);
  const [newer,setNewer]=useState(false);
  const [lastSync,setLastSync]=useState<Date|null>(null);
  const scroller=useRef<HTMLDivElement>(null);
  const anchor=useRef<{id:string; top:number} | null>(null);
  const latest=useRef<TimelinePage|null>(null);
  const poll=useRef<(direction:Direction)=>void>();
  useLayoutEffect(()=>{
    const box=scroller.current;
    const saved=anchor.current;
    if (!box || !saved) return;
    anchor.current=null;
    const item=Array.from(box.querySelectorAll<HTMLElement>('[data-timeline-id]')).find(n=>n.dataset.timelineId===saved.id);
    if (item) box.scrollTop+=item.getBoundingClientRect().top-saved.top;
  },[page]);

  useEffect(()=>{
    if (!visible) return;
    let running=false,live=true,generation=0,failures=0,timer:ReturnType<typeof setTimeout>;
    let queued:Direction|undefined;
    const refresh=async (direction:Direction='first',source:'open'|'poll'|'manual'='manual')=>{
      if (!live || document.hidden) return;
      if (running) {
        // A silent poll must not swallow a click on Load earlier.
        if (source==='manual' && direction!=='first') queued=direction;
        return;
      }
      const earlier=direction==='earlier';
      const before=earlier ? latest.current?.next_cursor ?? undefined : undefined;
      if (earlier && !before) return;
      clearTimeout(timer);
      const request=++generation;
      let retry=false;
      running=true;
      if (!latest.current) setFailed(null);
      if (source!=='poll') setBusy(earlier?'earlier':'first');
      try {
        const value=await client.get<TimelinePage>(timelinePath(workId,member,before,transfersOnly));
        if (!live || request!==generation || document.hidden) return;
        const incoming=readTimeline(value,workId,member,before);
        const previous=latest.current;
        const combined=mergeTimeline(direction==='reset'?null:previous,incoming,earlier);
        if (!earlier) { failures=0;setLastSync(new Date()); }
        if (JSON.stringify(previous)!==JSON.stringify(combined)) {
          const box=scroller.current;
          if (!earlier && previous && box && box.scrollTop>20) {
            const top=box.getBoundingClientRect().top;
            const item=Array.from(box.querySelectorAll<HTMLElement>('[data-timeline-id]')).find(
              el=>el.getBoundingClientRect().bottom>top);
            if (item) anchor.current={id:item.dataset.timelineId!,top:item.getBoundingClientRect().top};
            if (combined.items[0]?.id!==previous.items[0]?.id) setNewer(true);
          }
          latest.current=combined;
          setPage(combined);
          onMembers(combined.members);
        }
        setFailed(last=>!earlier && direction!=='reset' && (last==='cursor'||last==='earlier') ? last : null);
      } catch (err) {
        if (!live || request!==generation || document.hidden) return;
        retry=source==='open' && !latest.current && transientRead(err);
        if (!earlier && latest.current) failures=Math.min(5,failures+1);
        if (!retry) setFailed(earlier ? err instanceof ApiRequestError && err.reasonCode==='TIMELINE_CURSOR_INVALID' ?
          'cursor':'earlier' : 'first');
      } finally {
        if (live && request===generation) {
          running=false;
          // Only a new, visible selection gets a quick second read. After a
          // failed initial load wait for Retry, without a background retry loop.
          if (retry) timer=setTimeout(()=>void refresh(),600);
          else {
            setBusy(null);
            if (latest.current && !document.hidden) {
              const delay=Math.min(30000,(latest.current.active ? 1000 : 12000)*2**failures);
              timer=setTimeout(()=>void refresh('first','poll'),delay);
              if (queued) {
                const next=queued;
                queued=undefined;
                void refresh(next);
              }
            }
          }
        }
      }
    };
    const visibility=()=>{
      clearTimeout(timer);
      generation++;
      running=false;
      queued=undefined;
      if (!document.hidden) void refresh('first','open');
    };
    document.addEventListener('visibilitychange',visibility);
    poll.current=refresh;
    // Skip a mount immediately superseded by a new selection or StrictMode.
    void Promise.resolve().then(()=>{if (live && !generation) void refresh('first','open');});
    return ()=>{live=false; poll.current=undefined; clearTimeout(timer); document.removeEventListener('visibilitychange',visibility);};
  },[client,workId,visible,member,transfersOnly,onMembers]);

  function jump() {
    if (scroller.current) scroller.current.scrollTop=0;
    setAway(false);
    setNewer(false);
  }
  const labels=memberLabels(page?.members ?? [],zh);
  const date=useMemo(()=>new Intl.DateTimeFormat(locale,{year:'numeric',month:'short',day:'numeric'}),[locale]);
  const clock=useMemo(()=>new Intl.DateTimeFormat(locale,{hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}),[locale]);
  const records=page?.items ?? [];
  return <>
    <div className="timeline-updates">
      <div className="timeline-sync">
        <span>{!page ? (zh?'工作内的公开记录':'Public records in this work') :
          (zh?'已显示 '+records.length+' 条':'Showing '+records.length) + (zh?' · 最新在前':' · Newest first')}</span>
        {page && lastSync && <span className="timeline-sync-time" data-active={page.active && !failed}>
          {page.active && !failed && <>{zh?'自动更新':'Auto-updating'} · </>}
          <time dateTime={lastSync.toISOString()} title={zh?'上次同步成功':'Last successful sync'}>
            {clock.format(lastSync)}
          </time>
        </span>}
      </div>
      {away || newer ? <button type="button" onClick={jump}>{newer ? (zh?'有新记录 ↑':'New entries ↑') :
        (zh?'回到最新 ↑':'Back to latest ↑')}</button> :
        <button type="button" disabled={!!busy} onClick={()=>poll.current?.('first')}>
          {busy==='first' ? (zh?'更新中…':'Updating…') : (zh?'刷新':'Refresh')}</button>}
    </div>
    {failed && <div role="alert" className="timeline-error">
      <span>{failed==='earlier' ? (zh?'未能载入更早的记录。':'Could not load earlier entries.') :
        failed==='cursor' ? (zh?'记录范围已变，请从最新记录重新载入。':'History changed. Reload from the latest entries.') :
        page ? (zh?'更新失败，保留上次读取的记录。':'Update failed. Showing the last available entries.') :
        (zh?'无法读取协作记录。':'Could not read collaboration history.')}</span>
      <button type="button" disabled={!!busy} onClick={()=>{
        if (failed==='cursor') jump();
        poll.current?.(failed==='cursor'?'reset':failed);
      }}>{failed==='cursor' ? (zh?'重新载入':'Reload') : (zh?'重试':'Retry')}</button>
    </div>}
    <div className="timeline-scroll" ref={scroller} onScroll={e=>{
      const up=e.currentTarget.scrollTop>20;
      setAway(up);
      if (!up) setNewer(false);
    }}>
      {!page && !failed && <p role="status" className="timeline-empty">{zh?'正在读取记录…':'Loading history…'}</p>}
      {page && !records.length && <p className="timeline-empty">{transfersOnly ?
        (zh?'当前范围内没有分工或交接记录。':'No assignments or handoffs for this selection.') : member ?
        (zh?'这名成员还没有收发记录。':'No entries for this member yet.') :
        (zh?'还没有协作记录。首次派工后，可以在这里回看指令、交接和复核。':
          'After the first dispatch, instructions, handoffs and reviews will appear here.')}</p>}
      {records.length>0 && <ol aria-label={zh?'按时间排列的协作记录':'Collaboration timeline'}>
        {records.map((row,index)=>{
          const instant=new Date(row.at);
          const day=date.format(instant);
          const start=index===0 || day!==date.format(new Date(records[index-1].at));
          return <TimelineRow key={row.id} row={row} day={start?day:null} labels={labels} zh={zh}
            time={clock.format(instant)} {...actions}/>;
        })}
      </ol>}
      {page?.has_more && failed!=='cursor' && <button type="button" className="timeline-older" disabled={!!busy}
        onClick={()=>poll.current?.('earlier')}>{busy==='earlier' ? (zh?'加载中…':'Loading…') : (zh?'加载更早记录':'Load earlier entries')}</button>}
    </div>
  </>;
}

function TimelineRow({day,...entry}:EntryProps & {day:string|null}) {
  return <>
    {day && <li role="presentation" className="timeline-day"><span>{day}</span></li>}
    <Entry {...entry}/>
  </>;
}

export default function WorkTimeline(props: Props) {
  return <TimelinePanel key={props.workId} {...props}/>;
}

function TimelinePanel({client, workId, title, visible, onClose, onOpenRun,onOpenArtifact}:Props) {
  const zh=useI18n().locale==='zh-CN';
  const [members,setMembers]=useState<TimelineMember[]>([]);
  const [member,setMember]=useState('');
  const [transfersOnly,setTransfersOnly]=useState(false);
  const dialog=useRef<HTMLDialogElement>(null);
  const focus=useRef<HTMLButtonElement|null>(null);
  const heading=useId();
  useLayoutEffect(()=>{
    const node=dialog.current;
    if (!node || !visible) return;
    if (typeof node.showModal==='function') node.showModal();
    else node.setAttribute('open','');
    if (focus.current?.isConnected) focus.current.focus({preventScroll:true});
    return ()=>{
      if (typeof node.close==='function') node.close();
      else node.removeAttribute('open');
    };
  },[visible]);
  const labels=memberLabels(members,zh);
  return <dialog ref={dialog} aria-labelledby={heading} className="work-timeline" aria-modal="true"
    onCancel={ev=>{ev.preventDefault();onClose();}}
    onKeyDown={ev=>{if(ev.key==='Escape'){ev.stopPropagation();ev.preventDefault();onClose();}}}>
    <header className="timeline-heading">
      <div><h2 id={heading}>{zh?'协作记录':'Collaboration history'}</h2><p>{title}</p></div>
      <button type="button" className="work-icon-button" aria-label={zh?'关闭协作记录':'Close collaboration history'}
        onClick={onClose}><Icon name="close" size={17}/></button>
    </header>
    <div className="timeline-filters">
    <label className="timeline-filter"><span>{zh?'筛选成员':'Filter by member'}</span>
      <select value={member} onChange={ev=>{focus.current=null;setMember(ev.target.value);}}>
        <option value="">{zh?'全部成员':'All members'}</option>
        {members.map(person=><option value={person.session_id} key={person.session_id}>
          {labels.get(person.session_id)}</option>)}
      </select>
    </label>
    <button type="button" aria-pressed={transfersOnly} className="timeline-transfers"
      onClick={()=>{focus.current=null;setTransfersOnly(value=>!value);}}>
      {zh?'只看分工与交接':'Assignments and handoffs only'}
    </button>
    </div>
    <History key={member+':'+transfersOnly} member={member} transfersOnly={transfersOnly} onMembers={setMembers} visible={visible} client={client}
      workId={workId} onOpenRun={(target,opener)=>{focus.current=opener;onOpenRun(target,opener);}}
      onOpenArtifact={onOpenArtifact}/>
  </dialog>;
}
