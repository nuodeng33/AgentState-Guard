import { useCallback, useEffect, useId, useRef, useState, useSyncExternalStore } from 'react';
import { ApiActionError, type ApiClient } from '../api/client';
import { executionBase, type ExecutionRun, type RunEvent, type WorkSession } from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import { readRunWindow, steerFailure } from './runJournalRows';
import './WorkRunSteer.css';

type Result='ACCEPTED'|'REJECTED'|'UNCERTAIN';
type Receipt={run_id:string; session_id:string; request_id:string; state:Result; reason_code?:string};
type Request={id:string; after:number; state:Result|'SENDING'; reason?:string; more?:boolean; previous?:boolean};
export type SteerDraft={input:string; open:boolean; request?:Request; settledId?:string};
type Memory=Map<string,SteerDraft>;
type Props={
  client:ApiClient; workId:string; session:WorkSession; run:ExecutionRun;
  visible:boolean; disabled:boolean; memory:Memory; events:RunEvent[]; onChanged:()=>void;
};

const empty:SteerDraft={input:'',open:false};
const pending=(r?:Request)=>r?.state==='SENDING' || r?.state==='UNCERTAIN';
const outcomes:Record<string,Result>={
  STEER_ACCEPTED:'ACCEPTED',STEER_REJECTED:'REJECTED',STEER_UNCERTAIN:'UNCERTAIN',
};

function receipt(events:RunEvent[],requestId:string) {
  for(let i=events.length-1;i>=0;i--){
    const event=events[i];
    if(event.payload.request_id!==requestId || !Object.prototype.hasOwnProperty.call(outcomes,event.kind))continue;
    return {state:outcomes[event.kind],reason:typeof event.payload.reason_code==='string' ? event.payload.reason_code : undefined};
  }
}

// A receipt may arrive after the original panel closed and was reopened.
// Notify the current reader of this in-memory draft without reopening its prior view.
type Observer=(draftId:string,refresh:boolean)=>void;
const observers=new WeakMap<Memory,Set<Observer>>();
function subscribe(memory:Memory,notify:Observer) {
  const listeners=observers.get(memory) || new Set<Observer>();
  observers.set(memory,listeners);
  listeners.add(notify);
  return ()=>{listeners.delete(notify);};
}

export default function WorkRunSteer(props:Props) {
  const {workId,session,run,visible}=props;
  if(!visible || session.work_id!==workId || run.session_id!==session.id || !run.id)return null;
  const id=JSON.stringify([workId,session.id,run.id]);
  return <SteerPanel key={id} draftId={id} {...props}/>;
}

function SteerPanel({client,workId,session,run,disabled,memory,events,onChanged,draftId}:Props & {draftId:string}) {
  const zh=useI18n().locale==='zh-CN';
  const area=useId();
  const change=useRef(onChanged);
  change.current=onChanged;
  const listen=useCallback((notify:()=>void)=>subscribe(memory,(key,refresh)=>{
    if(key!==draftId)return;
    notify();
    if(refresh)change.current();
  }),[memory,draftId]);
  const draft=useSyncExternalStore(listen,()=>memory.get(draftId) || empty);
  const {request}=draft;
  const [checking,setChecking]=useState(false);
  const [checked,setChecked]=useState<'failed'|'empty'>();
  const mounted=useRef(true);
  useEffect(()=>{mounted.current=true;return ()=>{mounted.current=false;};},[]);

  function save(value:SteerDraft,refresh=false) {
    memory.set(draftId,value);
    observers.get(memory)?.forEach(fn=>fn(draftId,refresh));
  }

  function finish(id:string,state:Result,reason?:string,refresh=true) {
    const current=memory.get(draftId);
    const command=current?.request;
    if(!current || !command || command.id!==id || !pending(command))return;
    if(command.state===state && command.reason===reason)return;
    save({...current,input:state==='ACCEPTED' && !command.previous?'':current.input,
      settledId:state==='UNCERTAIN'?current.settledId:id,request:{...command,state,reason}},refresh);
  }

  const event=request && pending(request) ? receipt(events,request.id) : null;
  useEffect(()=>{
    if(request && event)finish(request.id,event.state,event.reason);
  },[request,event?.state,event?.reason]);

  // Recover an unresolved intent after a full reload. Never promote an intent
  // or a provider's ordinary text response to an acknowledgment.
  let outstanding:RunEvent|undefined;
  let confirmed=0;
  for(let i=events.length-1;i>=0;i--){
    const row=events[i];
    if(row.kind!=='STEER_INTENT' && !Object.prototype.hasOwnProperty.call(outcomes,row.kind))continue;
    if(row.kind==='STEER_ACCEPTED'||row.kind==='STEER_REJECTED')confirmed=row.seq;
    if((row.kind==='STEER_INTENT'||row.kind==='STEER_UNCERTAIN') &&
       typeof row.payload.request_id==='string' && row.payload.request_id!==request?.id &&
       row.payload.request_id!==draft.settledId)outstanding=row;
    break;
  }
  const recovered=outstanding && typeof outstanding.payload.request_id==='string'
    ? {id:outstanding.payload.request_id,state:'UNCERTAIN' as const,after:outstanding.seq,previous:true} : undefined;
  const check=pending(request)?request:recovered;
  const previousPending=request?.state==='REJECTED' && request.reason==='STEER_UNCONFIRMED' && confirmed<=request.after;
  const supports=session.provider==='CODEX' && session.capabilities.steer===true && request?.reason!=='STEER_UNSUPPORTED';
  const running=run.status==='RUNNING';
  const maySend=supports && running && run.steer_ready===true && session.status==='READY' &&
    Number.isSafeInteger(run.revision) && (run.revision || 0)>0 && !run.pending_responses.length;
  const input=draft.input.trim();
  const ready=maySend && !disabled && !check && !previousPending && !!input && draft.input.length<=4000;

  async function send() {
    if(!ready || memory.get(draftId)!==draft)return;
    const body={request_id:crypto.randomUUID(),expected_revision:run.revision,input};
    const path=executionBase(workId)+'/sessions/'+encodeURIComponent(session.id)+'/runs/'+encodeURIComponent(run.id)+'/steer';
    const after=Math.max(run.last_seq,events[events.length-1]?.seq || 0);
    setChecked(undefined);
    save({...draft,request:{id:body.request_id,after,state:'SENDING'}});
    try {
      const response=await client.post<Receipt>(path,body);
      if(response?.request_id!==body.request_id || response.run_id!==run.id || response.session_id!==session.id ||
          !['ACCEPTED','REJECTED','UNCERTAIN'].includes(response.state)) {
        finish(body.request_id,'UNCERTAIN',undefined,false);
        return;
      }
      finish(body.request_id,response.state,response.reason_code);
    } catch(error) {
      if(error instanceof ApiActionError && error.status>=400 && error.status<500 && error.status!==408){
        finish(body.request_id,'REJECTED',error.reasonCode || undefined,
          error.reasonCode==='RUN_REVISION_CONFLICT'||error.reasonCode==='STEER_UNCONFIRMED');
      } else finish(body.request_id,'UNCERTAIN',undefined,false);
    }
  }

  async function verify() {
    if(!check || checking || disabled || check.state!=='UNCERTAIN')return;
    const id=check.id;
    if(!pending(request)) save({...draft,request:check});
    setChecking(true);setChecked(undefined);
    try {
      const page=await readRunWindow(client,workId,run.id,check.after);
      const result=receipt(page.events,id);
      const current=memory.get(draftId);
      if(!current || current.request?.id!==id || current.request.state!=='UNCERTAIN')return;
      if(result && result.state!=='UNCERTAIN')finish(id,result.state,result.reason);
      else {
        const tail=page.events[page.events.length-1];
        if(mounted.current && !page.more)setChecked('empty');
        save({...current,request:{...current.request,after:tail?.seq ?? check.after,more:!!tail && page.more,
          reason:result?.reason || current.request.reason}});
      }
    } catch {
      if(mounted.current)setChecked('failed');
    } finally {
      if(mounted.current)setChecking(false);
    }
  }

  if(!running && !draft.input && !check)return null;
  if(!supports && !check && !draft.input)return <small className="run-steer-unsupported">{steerFailure('STEER_UNSUPPORTED',zh)}</small>;
  const reason=steerFailure(request?.reason,zh);
  const notice=check?.state==='SENDING' ? (zh?'正在发送补充要求…':'Sending guidance…') :
    check ? (zh?'尚未确认是否送达，已暂停再次发送。':'Delivery is unconfirmed. Further guidance is paused.') :
    !supports ? steerFailure('STEER_UNSUPPORTED',zh) :
    request?.previous ? (zh?'上次引导的回执已核对，详见执行记录。':'Previous receipt checked. See run activity.') :
    request?.reason==='STEER_UNCONFIRMED' && !previousPending ? (zh?'已收到上次引导的回执，这条草稿尚未发送。':'Previous receipt received. This draft is unsent.') :
    request?.state==='ACCEPTED' ? (zh?'当前轮次已接收补充要求，后续进度见执行记录。':
      'Guidance accepted for this turn. See run activity for progress.') :
    request?.state==='REJECTED' ? reason || (zh?'本次引导未被接收，请核对执行状态。':'Guidance rejected. Check the run status.') : '';
  return <section className="run-steer" aria-label={zh?'中途引导':'Mid-run guidance'}>
    <button type="button" aria-controls={area} aria-expanded={draft.open} className="run-steer-toggle"
      onClick={()=>save({...draft,open:!draft.open})}>
      <span aria-hidden="true">{draft.open?'▾':'▸'}</span>
      {zh?'引导当前任务':'Guide current task'}
      {!draft.open && draft.input && !check && <small>{zh?'草稿':'Draft'}</small>}
    </button>
    <div id={area} hidden={!draft.open}>
      <p>{zh?'补充给当前成员，在同一轮继续执行。不会新开任务或重新启动。':
        'Add instructions to this agent’s current turn. The run will continue without restarting.'}</p>
      <label>
        {zh?'补充要求':'Additional instructions'}
        <textarea value={draft.input} rows={3} maxLength={4000} disabled={disabled || !!check || !!previousPending || !maySend}
          placeholder={zh?'例如，保留原稿，另存校对结果。':'For example, keep the original and save the revision separately.'}
          onChange={e=>save({input:e.target.value,open:true,settledId:draft.settledId})}/>
      </label>
      {supports && !check && !previousPending && <div className="run-steer-actions">
        <small>{draft.input.length} / 4000</small>
        <button type="button" disabled={!ready} onClick={()=>void send()}>{zh?'发送引导':'Send guidance'}</button>
      </div>}
      {supports && !maySend && !check && <small>{running ? (zh?'等当前轮次确认接收后再补充。':'Wait for the current turn to be confirmed.') :
        (zh?'这次执行当前无法接收引导，草稿已保留。':'This run cannot accept guidance now. Your draft is retained.')}</small>}
    </div>
    {notice && <div className="run-steer-receipt" data-state={check?.state || request?.state}>
      <span role="status">{notice}</span>
      {previousPending && !check && <button type="button" disabled={disabled} onClick={onChanged}>
        {zh?'刷新执行记录':'Refresh run activity'}
      </button>}
      {check?.state==='UNCERTAIN' && <>
        <small>{zh?'请求':'Request'} · {check.id.slice(-8)}</small>
        {checked==='failed' && <small role="alert">{zh?'无法读取回执，请稍后核对。':'Could not read the receipt. Check again later.'}</small>}
        {checked==='empty' && <small role="status">{zh?'仍无明确回执，请核对原会话。':'Still unconfirmed. Check the original session.'}</small>}
        <button type="button" disabled={disabled || checking} onClick={()=>void verify()}>
          {checking ? zh?'正在核对…':'Checking…' :
            request?.more ? zh?'继续核对回执':'Continue checking' : zh?'核对回执':'Check receipt'}
        </button>
      </>}
    </div>}
  </section>;
}
