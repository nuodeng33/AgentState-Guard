import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { ApiClient } from '../api/client';
import { runIsActive, type ExecutionRun } from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import type { ExecutionTarget } from './WorkExecutionStatus';
import { journalRows, readRunWindow, windowSize, type RunHistory, type RunPlan, type RunRow } from './runJournalRows';
import './RunJournal.css';

const modes=['reports','actions','all'] as const;
type Mode=typeof modes[number];
type PageRequest={after:number; seq?:number};
type Props={
  client:ApiClient; workId:string; run:ExecutionRun; history:RunHistory;
  role?:string; target?:ExecutionTarget|null;
};
type WindowData={request:PageRequest; page?:Awaited<ReturnType<typeof readRunWindow>>};
const isTarget=(row:RunRow,seq?:number)=>seq!=null && row.seq<=seq && row.end>=seq;
const classes={
  reports:['只看汇报','Reports only'],actions:['含操作','With actions'],all:['加上回执','All receipts'],
};

function Plan({plan,zh,inline=false,ended=false}:{plan:RunPlan;zh:boolean;inline?:boolean;ended?:boolean}) {
  const {steps}=plan;
  if(!steps.length)return <p>{zh?'本次计划已清空。':'The plan was cleared.'}</p>;
  const current=steps.find(s=>s.status==='inProgress') || steps.find(s=>s.status==='pending');
  const done=steps.filter(s=>s.status==='completed').length;
  const label=inline ? (zh?'当时的计划':'Plan at this step') :
    ended ? (zh?'最后上报的计划':'Last reported plan') : (zh?'执行计划':'Execution plan');
  return <details className="run-plan">
    <summary>
      <strong>{label}</strong> <span>{done} / {steps.length}{plan.truncated?' +':''}</span>
      {!inline && current && !ended && <small>
        {current.status==='inProgress' ? zh?'进行中':'In progress' : zh?'待执行':'Next'} · {current.step}
      </small>}
    </summary>
    <ol>{steps.map((s,i)=><li key={i} data-stage={s.status}>
      <span aria-hidden="true">{s.status==='completed'?'✓':i+1}</span>
      <span>{s.step}</span>
      <small>{s.status==='completed' ? zh?'已完成':'Done' :
        (ended || inline) ? zh?'未报完成':'Not confirmed' :
        s.status==='inProgress' ? zh?'进行中':'Active' : zh?'待执行':'Pending'}</small>
    </li>)}</ol>
    {plan.truncated && <small>{zh?'计划较长，这里只收到了部分步骤。':'Only part of this plan was recorded.'}</small>}
  </details>;
}

function Entry({row,selected,zh,clock}:{row:RunRow;selected:boolean;zh:boolean;clock:Intl.DateTimeFormat}){
  const [expanded,setExpanded]=useState(false);
  const long=(row.text?.length || 0)>520 || (row.text?.split('\n',11).length || 0)>10;
  const time=Date.parse(row.time);
  const sequence=row.end===row.seq ? String(row.seq) : row.seq+'–'+row.end;
  const original=useId();
  return <article className="work-run-event" tabIndex={selected?-1:undefined} data-category={row.group}
    data-tone={row.tone} data-located={selected || undefined} data-seq={row.seq} data-end={row.end}>
    <strong>{row.caption}</strong>
    <small>{zh ? '#'+sequence : sequence+' · '+(row.kind==='DESKTOP'?'Desktop':row.kind)}</small>
    {Number.isFinite(time) && <time dateTime={row.time} title={row.time}>{clock.format(time)}</time>}
    {row.text && <div id={original} className="run-message-text" data-cut={(long&&!expanded)||undefined}>{row.text}</div>}
    {long && <button type="button" aria-controls={original} aria-expanded={expanded}
      onClick={()=>setExpanded(v=>!v)}>{expanded ? zh?'收起原文':'Show less' : zh?'展开原文':'Show full text'}</button>}
    {row.detail && <details className="run-report-detail">
      <summary>{zh?'查看详细内容':'View details'}</summary><div>{row.detail}</div>
    </details>}
    {row.plan && <Plan plan={row.plan} zh={zh} inline/>}
  </article>;
}

function requestFor({target,run}:Pick<Props,'target'|'run'>):PageRequest|null{
  const seq=target?.eventSeq;
  if(!seq || seq<=0 || !Number.isSafeInteger(seq) || target?.runId!==run.id || target.sessionId!==run.session_id)return null;
  return {seq,after:Math.max(0,seq-1-windowSize/2)};
}

export default function RunJournal({client,workId,run,history,role,target}:Props) {
  const {locale}=useI18n();
  const zh=locale==='zh-CN';
  const clock=useMemo(()=>new Intl.DateTimeFormat(locale,{hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}),[locale]);
  const [request,setRequest]=useState<PageRequest|null>(()=>requestFor({target,run}));
  const previous=useRef(target);
  const [mode,setMode]=useState<Mode>(()=>request?'all':'actions');
  const [response,setResponse]=useState<WindowData|null>(null);
  const [following,setFollowing]=useState(true);
  const feed=useRef<HTMLDivElement>(null);
  const container=useRef<HTMLElement>(null);
  const located=useRef<{request:PageRequest; row?:number; buffered:boolean}|null>(null);
  const summary=run.history_status==='SUMMARY_ONLY';
  const seq=request?.seq;
  const buffered=!!seq && history.events.some(event=>event.seq===seq);
  const needsPage=!!request && !buffered && !summary;
  const loaded=response && response.request===request ? response : null;
  const page=needsPage?loaded?.page:null;
  const reading=needsPage && !loaded;
  const error=needsPage && !!loaded && !page;
  const events=summary ? [] : needsPage ? page?.events || [] : history.events;

  useLayoutEffect(()=>{
    if(target===previous.current)return;
    previous.current=target;
    const next=requestFor({target,run});
    setRequest(next);
    setMode(next?'all':'actions');
    setFollowing(true);
  },[target,run]);

  useEffect(()=>{
    if(!needsPage || !request)return;
    let active=true;
    void readRunWindow(client,workId,run.id,request.after).then(page=>{
      if(active)setResponse({request,page});
    }).catch(()=>{if(active)setResponse({request});});
    return ()=>{active=false;};
  },[client,workId,run.id,request,needsPage]);

  const rows=useMemo(()=>journalRows(events,zh,role),[events,zh,role]);
  const visible=rows.filter(row=>mode==='all' || row.group==='report' || mode==='actions' && row.group==='action');
  const match=visible.find(row=>isTarget(row,seq));
  const newest=visible[visible.length-1];
  const firstSeq=events[0]?.seq || 0;
  const lastSeq=events[events.length-1]?.seq || 0;
  const older=!summary && (needsPage ? (request?.after || 0)>0 : history.omitted>0 || firstSeq>1);
  const newer=page?.more || needsPage && !!lastSeq && lastSeq<history.after;
  const active=runIsActive(run.status) && run.status!=='UNCERTAIN';
  const hiddenMessages=rows.length-visible.length;
  const hiddenTarget=!!seq && !match && rows.some(row=>isTarget(row,seq));

  useLayoutEffect(()=>{
    const list=feed.current;
    if(!list)return;
    if(request) {
      if(reading || (located.current?.request===request && located.current.row===match?.seq &&
        located.current.buffered===buffered))return;
      located.current={request,row:match?.seq,buffered};
      const entry=list.querySelector<HTMLElement>('[data-located=true]');
      const pending=run.pending_responses.some(item=>item.event_seq===request.seq) &&
        (run.status==='WAITING_INPUT' || run.status==='WAITING_APPROVAL');
      if(entry){
        list.scrollTop=Math.max(0,entry.offsetTop-8);
        if(!pending)entry.focus({preventScroll:true});
      } else list.scrollTop=0;
      if(!pending)container.current?.scrollIntoView?.({block:'nearest'});
    } else {
      located.current=null;
      if(following) {
        const last=list.lastElementChild;
        list.scrollTop=last instanceof HTMLElement && last.offsetHeight>list.clientHeight ?
          Math.max(0,last.offsetTop-8) : list.scrollHeight;
      }
    }
  },[request,reading,following,mode,match?.seq,buffered,newest?.seq,newest?.end,newest?.text]);

  function latest() {
    setRequest(null);setFollowing(true);
    if(feed.current)feed.current.scrollTop=feed.current.scrollHeight;
  }
  function filter(next:Mode) {
    setMode(next);
    if(seq && !needsPage)setRequest(null);
    setFollowing(true);
  }
  function openPage(after:number){
    setMode('all');setRequest({after});setFollowing(false);
  }
  const title=useId();
  return <section className="run-journal" ref={container} aria-labelledby={title}>
    {!request && history.plan && <Plan plan={history.plan} zh={zh} ended={!active}/>}
    <header>
      <strong id={title}>{zh?'执行过程':'Run activity'}</strong>
      <small>{zh?'运行':'Run'} · <bdi>{run.id.slice(-8)}</bdi></small>
      {(request || !following) && <button type="button" onClick={latest}>{zh?'回到最新':'Jump to latest'} ↓</button>}
    </header>
    <div className="run-journal-modes" role="group" aria-label={zh?'记录范围':'Records to show'}>
      {modes.map(key=><button key={key} type="button" aria-pressed={mode===key} onClick={()=>filter(key)}>
        {classes[key][zh?0:1]}</button>)}
    </div>
    {(older || newer || request) && <div className="run-history-range">
      {older && !reading && !error && <button type="button" onClick={()=>openPage(Math.max(0,
        (needsPage && request ? request.after : firstSeq-1)-windowSize))}>{zh?'更早记录':'Earlier records'}</button>}
      {request && firstSeq>0 && <small>{match ? (zh?'已定位 #':'Located #')+seq : '#'+firstSeq+'–'+lastSeq}</small>}
      {newer && !!lastSeq && <button type="button" onClick={()=>openPage(lastSeq)}>{zh?'较新记录':'Newer records'}</button>}
    </div>}
    {error && <p role="alert">{zh?'历史记录暂时不可用。':'History unavailable.'}
      <button type="button" onClick={()=>setRequest(request ? {...request} : null)}>{zh?'重新读取':'Retry history'}</button></p>}
    {reading && <p role="status">{zh?'正在定位记录…':'Finding records…'}</p>}
    {(summary || page?.summary) ? <p role="status">{zh?'这次运行只保留了摘要，详细记录已不可用。':
      'Only the summary remains for this run. Detailed records are unavailable.'}</p> :
      !reading && !error && seq && !match && <p role="status">
        {hiddenTarget ? zh?'所选记录已被筛选条件隐藏。':'The selected record is filtered out.' :
          zh?'未找到可公开展示的第 '+seq+' 条记录。':'No public record available for event #'+seq+'.'}
      </p>}
    <div ref={feed} className="work-run-events" role="log" aria-label={zh?'执行输出':'Execution output'} aria-live="off"
      onScroll={e=>{
        if(request)return;
        const list=e.currentTarget;
        setFollowing(list.scrollHeight-list.scrollTop-list.clientHeight<36);
      }}>
      {visible.map(row=><Entry key={row.seq} row={row} selected={isTarget(row,seq)} zh={zh} clock={clock}/>)}
    </div>
    {!visible.length && !seq && !summary && !page?.summary && !reading && !error && <p role="status">
      {request ? zh?'本页没有符合条件的公开记录。':'No matching public records on this page.' :
        active ? zh?'等待成员公开汇报。':'Waiting for a public update.' :
        zh?'本次运行没有可显示的公开汇报。':'No public update was recorded for this run.'}
      {hiddenMessages>0 && <button type="button" onClick={()=>filter('all')}>{zh?'查看其他记录':'See other records'}</button>}
    </p>}
  </section>;
}
