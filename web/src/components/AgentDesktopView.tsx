import { useEffect, useRef, useState } from 'react';
import { ApiActionError, ApiRequestError, type ApiClient } from '../api/client';
import { desktopApp, desktopFailure, desktopLabel, type AgentDesktop } from '../api/agentDesktop';
import { executionBase } from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import { formatDateTime } from '../i18n/format';
import AgentDialog from './AgentDialog';

const states={
  READY:['等待成员打开','Waiting for the agent'], OPENING:['正在打开','Opening'],
  OPEN:['使用中','In use'], CLOSED:['已关闭','Closed'], FAILED:['未能完成','Failed'],
  EXPIRED:['画面已过期','View expired'], STOPPED:['已手动结束','Stopped manually'],
};
const actions={
  open:['打开','Opened'],read:['读取','Read'],click:['点击','Clicked'],fill:['填写','Filled in'],
  set_text:['设置文本','Set text'],append:['追加文本','Appended text'],save:['保存','Saved'],close:['关闭','Closed'],
};

export function desktopEvent(data:Record<string,unknown>,zh:boolean) {
  if ((data.app!=='BROWSER' && data.app!=='NOTEPAD') || typeof data.last_action!=='string' ||
      !Object.prototype.hasOwnProperty.call(actions,data.last_action) || !Number.isSafeInteger(data.step)) return '';
  return [desktopApp(data.app,zh),zh?'第 '+data.step+' 步':'Step '+data.step,
    actions[data.last_action as keyof typeof actions][zh?0:1],
    typeof data.reason_code==='string' && desktopFailure(data.reason_code,zh)].filter(Boolean).join(' · ');
}
type Frame=AgentDesktop & {
  run_id:string; session_id:string; screen_id:string|null; state:keyof typeof states;
  last_action:keyof typeof actions|null; step:number; reason_code:string|null; width:number|null; height:number|null;
  updated_at:string|null; png_base64:string|null;
};
type Props={
  client:ApiClient; workId:string; runId:string; sessionId:string;
  name:string; suffix:string; grant:AgentDesktop; active:boolean; visible?:boolean;
};
const levels=[50,75,100,125,150,200,250,300];
const canOperate=(frame:Pick<Frame,'state'>)=>['READY','OPENING','OPEN'].includes(frame.state);
const mismatch=()=>new ApiRequestError('Unexpected desktop target',null,'DESKTOP_TARGET_MISMATCH');

export default function AgentDesktopView(props:Props) {
  const zh=useI18n().locale==='zh-CN';
  const [view,setView]=useState<string|null>(null);
  const {workId,sessionId,runId,grant,name,suffix,visible=true}=props;
  const key=JSON.stringify([workId,sessionId,runId,grant.app,grant.input_path,grant.output_path]);
  useEffect(()=>{ if (!visible || view!==key) setView(null); },[key,visible]);
  const identity=name.endsWith(' · '+suffix) ? name : name+' · '+suffix;
  const label=desktopLabel(grant,zh)+' · '+identity+' · '+runId.slice(-8);
  return <>
    <button type="button" className="agent-screen-link" aria-haspopup="dialog" title={label}
      aria-label={(zh?'查看桌面':'View desktop')+' · '+label} onClick={()=>setView(key)}>
      <svg aria-hidden="true" width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6">
        <rect x="2" y="3" width="16" height="11" rx="2"/><path d="M10 14v3M6 17h8M5 6h3"/>
      </svg>
      {zh?'查看桌面':'View desktop'}
    </button>
    {visible && view===key && <DesktopWindow {...props} name={identity} key={key} onClose={()=>setView(null)}/>}
  </>;
}

function DesktopWindow({client,workId,runId,sessionId,name,grant,active,onClose}:Props & {onClose:()=>void}) {
  const {locale}=useI18n();
  const zh=locale==='zh-CN';
  const path=executionBase(workId)+'/runs/'+encodeURIComponent(runId)+'/desktop';
  const [status,setStatus]=useState<Omit<Frame,'png_base64'> | null>(null);
  const [failure,setFailure]=useState('');
  const [painted,setPainted]=useState(false);
  const [zoom,setZoom]=useState(100);
  const [confirm,setConfirm]=useState<string|null>(null);
  const [stopping,setStopping]=useState(false);
  const [refresh,setRefresh]=useState(0);
  const screen=useRef<HTMLCanvasElement>(null);
  const bound=useRef<string|null>(null);
  const stop=useRef<(()=>void) | null>(null);

  useEffect(()=>{
    const canvas=screen.current!;
    let live=true, generation=0, stoppingNow=false;
    let timer:ReturnType<typeof setTimeout> | undefined;
    function erase() {
      canvas.width=canvas.height=0;
      if(live)setPainted(false);
    }
    const current=(seq:number)=>live && seq===generation && !document.hidden;
    async function read(ending=false) {
      if(!live || document.hidden || (ending && (!bound.current || stoppingNow)))return;
      clearTimeout(timer);
      const seq=++generation;
      try {
        if (ending) { stoppingNow=true; setStopping(true); }
        const frame=ending ? await client.post<Frame>(path+'/stop',{request_id:crypto.randomUUID(),screen_id:bound.current})
          : await client.get<Frame>(path);
        if(!current(seq)) return;
        if (frame?.run_id!==runId || frame.session_id!==sessionId || frame.app!==grant.app ||
            (frame.input_path || null)!==(grant.input_path || null) || (frame.output_path || null)!==(grant.output_path || null) ||
            (frame.screen_id!=null && (typeof frame.screen_id!=='string' || !frame.screen_id.trim())) ||
            (bound.current && frame.screen_id && bound.current!==frame.screen_id) ||
            !Object.prototype.hasOwnProperty.call(states,frame.state) || !Number.isSafeInteger(frame.step) || frame.step<0 ||
            (frame.last_action!=null && !Object.prototype.hasOwnProperty.call(actions,frame.last_action)) ||
            (frame.updated_at!=null && typeof frame.updated_at!=='string') ||
            (ending && canOperate(frame))) throw mismatch();
        if(frame.screen_id) bound.current=frame.screen_id;
        const {png_base64,...metadata}=frame;
        if(png_base64 && frame.state!=='EXPIRED') {
          if(!frame.screen_id || typeof png_base64!=='string' || png_base64.length>4*1024*1024 ||
              !png_base64.startsWith('iVBORw0KGgo') || !frame.width || !frame.height) throw mismatch();
          // Keep image bytes in this request only. No URL, persisted data or relaxed image CSP.
          const bytes=Uint8Array.from(atob(png_base64),char=>char.charCodeAt(0));
          const header=new DataView(bytes.buffer);
          if(header.getUint32(16)!==frame.width || header.getUint32(20)!==frame.height ||
             frame.width*frame.height>16_777_216) throw mismatch();
          const image=await createImageBitmap(new Blob([bytes],{type:'image/png'}));
          try {
            if (!current(seq))return;
            if (image.width!==frame.width || image.height!==frame.height)throw mismatch();
            const context=canvas.getContext('2d');
            if (!context)throw Error();
            canvas.width=image.width;
            canvas.height=image.height;
            context.drawImage(image,0,0);
            setPainted(true);
          } finally {image.close();}
        } else erase();
        setStatus(metadata);
        setFailure('');
        if(canOperate(frame) && (active || frame.state!=='READY'))timer=setTimeout(()=>void read(),1200);
        // A closed view is retained only until Core expires its temporary frame.
        else if(frame.state==='CLOSED' && png_base64)timer=setTimeout(()=>void read(),15000);
      } catch(error) {
        if(!current(seq))return;
        erase(); setStatus(null); setConfirm(null);
        const reason=error instanceof ApiRequestError || error instanceof ApiActionError ? error.reasonCode : null;
        setFailure(desktopFailure(reason,zh) || (ending ?
          (zh?'尚未确认桌面是否结束，请重新读取状态。':'Stop not confirmed. Check the current status.') :
          (zh?'暂时无法读取桌面。请重新读取或检查这次运行。':'View unavailable. Retry or check the run.')));
      } finally {
        if (ending) {stoppingNow=false;if (live)setStopping(false);}
      }
    }
    function visibility() {
      ++generation;
      clearTimeout(timer);
      erase(); setStatus(null); setConfirm(null);
      if (!document.hidden)void read();
    }
    stop.current=()=>void read(true);
    document.addEventListener('visibilitychange',visibility);
    void read();
    return ()=>{
      live=false; ++generation;
      stop.current=null; clearTimeout(timer); erase();
      document.removeEventListener('visibilitychange',visibility);
    };
  },[client,path,runId,sessionId,grant.app,grant.input_path,grant.output_path,zh,active,refresh]);

  const screenId=status?.screen_id;
  const canStop=!!screenId && status && canOperate(status);
  const index=zh?0:1;
  const reason=desktopFailure(status?.reason_code,zh);
  return <AgentDialog title={(zh?'后台桌面':'Background desktop')+' · '+desktopApp(grant.app,zh)} kind="screen" onClose={onClose}>
    <div className="agent-screen-info">
      <strong><bdi>{name}</bdi></strong>
      <span>{zh?'运行':'Run'} <bdi>{runId.slice(-8)}</bdi></span>
      {screenId && <span>{zh?'桌面':'Desktop'} <bdi>{screenId.slice(-8)}</bdi></span>}
      <span className="agent-frame-status" data-state={status?.state}>{status?.reason_code==='DESKTOP_IDLE_TIMEOUT'
        ? (zh?'空闲超时':'Idle timeout') : status && states[status.state][index]}</span>
    </div>
    <div className="agent-screen-info">
      <bdi>{grant.input_path || (zh?'空白文档':'Blank document')}{grant.output_path && ' → '+grant.output_path}</bdi>
      {status && status.step>0 && <span>{zh?'第 '+status.step+' 步':'Step '+status.step}
        {status.last_action && ' · '+actions[status.last_action][index]}</span>}
      {status?.updated_at && Number.isFinite(Date.parse(status.updated_at)) &&
        <time dateTime={status.updated_at}>{formatDateTime(status.updated_at,locale)}</time>}
    </div>
    <div className="agent-screen-stage" data-zoom={zoom}>
      <canvas hidden={!painted} ref={screen} role="img" aria-label={desktopLabel(grant,zh)}/>
      {!painted && (failure ? <div role="alert">{failure}</div> : <div role="status">
        {reason || (status ? states[status.state][index] : zh?'正在读取临时画面…':'Loading local view…')}
      </div>)}
    </div>
    {painted && reason && <p role="status">{reason}</p>}
    <div className="agent-screen-tools">
      {painted && <div role="group" aria-label={zh?'画面缩放':'Desktop zoom'}>
        <button type="button" disabled={zoom===levels[0]} aria-label={zh?'缩小画面':'Zoom out'} onClick={()=>setZoom(levels[levels.indexOf(zoom)-1])}>−</button>
        <button type="button" aria-label={zh?'适应宽度':'Fit width'} onClick={()=>setZoom(100)}>{zoom}%</button>
        <button type="button" disabled={zoom===levels[levels.length-1]} aria-label={zh?'放大画面':'Zoom in'} onClick={()=>setZoom(levels[levels.indexOf(zoom)+1])}>＋</button>
      </div>}
      {failure && <button type="button" onClick={()=>{setFailure('');setRefresh(n=>n+1);}}>{zh?'重新读取':'Retry'}</button>}
      <small>{zh?'临时画面仅在本机查看，关闭预览不会停止运行。':'Local temporary view. Closing it keeps the run active.'}</small>
      {canStop && confirm!==screenId && <button type="button" disabled={stopping} onClick={()=>setConfirm(screenId)}>
        {zh?'结束本次桌面':'End this desktop'}</button>}
    </div>
    {canStop && confirm===screenId && <footer>
      <p>{zh?'结束后，该成员无法在本次运行中重新打开桌面。':'The agent cannot reopen this desktop during the current run.'}</p>
      <button type="button" disabled={stopping} onClick={()=>setConfirm(null)}>{zh?'取消':'Cancel'}</button>
      <button type="button" disabled={stopping} className="agent-confirm" onClick={()=>stop.current?.()}>{zh?'确认结束':'Confirm end'}</button>
    </footer>}
  </AgentDialog>;
}
