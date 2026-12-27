import { useRef, useState } from 'react';
import { ApiActionError, ApiRequestError, type ApiClient } from '../api/client';
import { executionBase, type WorkSession } from '../api/execution';
import { desktopFailure } from '../api/agentDesktop';
import { useI18n } from '../i18n/I18nProvider';
import type { WorkSessionMemory } from './WorkSessions';
import AgentDialog from './AgentDialog';

type Props={
  session:WorkSession; client:ApiClient; workId:string; memory:WorkSessionMemory;
  occupied:boolean; disabled:boolean; onChanged:()=>void;
};
type Receipt={session_id:string; state:string; revision:number; archived:boolean};

export default function CodexThreadActions({session,client,workId,memory,occupied,disabled,onChanged}:Props) {
  const zh=useI18n().locale==='zh-CN';
  const [target,setTarget]=useState<string|null>(null);
  const [issue,setIssue]=useState('');
  const [reload,setReload]=useState(false);
  const [busy,setBusy]=useState(false);
  const flight=useRef(false);
  const thread=session.codex_thread;
  const native=session.native_session_id;
  if (session.provider!=='CODEX' || !native || !thread?.owned || session.work_id!==workId)return null;
  const archive=thread.archive_state!=='ARCHIVED';
  const unavailable=thread.archive_state==='UNAVAILABLE' || session.status==='UNAVAILABLE';
  const blocked=occupied || !['READY','DISCONNECTED','ARCHIVED'].includes(session.status);
  const action=archive ? (zh?'同时归档到 Codex':'Archive in Codex too') : (zh?'恢复到 Codex':'Restore in Codex');
  const state=unavailable ? (zh?'Codex 归档状态不可用':'Codex archive state unavailable') :
    !archive ? (zh?'已在 Codex 归档':'Archived in Codex') :
    thread.archive_state==='RESTORED' ? (zh?'已恢复到 Codex':'Restored in Codex') :
    (zh?'Codex 对话':'Codex thread');
  const binding=JSON.stringify([workId,session.id,session.revision,native,archive]);
  const stored=workId+':'+session.id+':codex-archive';
  const title=thread.title || session.nickname || 'Codex';
  const ready=!unavailable && !blocked && !disabled && !busy && session.revision>0;
  const close=()=>setTarget(null);

  async function apply(){
    if (!ready || target!==binding || flight.current || reload)return;
    flight.current=true;
    setBusy(true);setIssue('');
    const prior=memory.commands.get(stored);
    const request=prior?.signature===binding ? prior : {signature:binding,payload:{
      request_id:crypto.randomUUID(),expected_revision:session.revision,expected_thread_id:native,confirmed:true,archived:archive,
    }};
    memory.commands.set(stored,request);
    try {
      const receipt=await client.post<Receipt>(executionBase(workId)+'/sessions/'+encodeURIComponent(session.id)+'/codex-archive',request.payload);
      if(receipt?.session_id!==session.id || receipt.state!=='ARCHIVED' ||
          !Number.isSafeInteger(receipt.revision) || receipt.archived!==archive)throw Error();
      if(memory.commands.get(stored)===request)memory.commands.delete(stored);
      close(); onChanged();
    } catch(error) {
      if(error instanceof ApiActionError && error.status>=400 && error.status<500 &&
         memory.commands.get(stored)===request)memory.commands.delete(stored);
      const reason=error instanceof ApiActionError || error instanceof ApiRequestError ? error.reasonCode : null;
      setReload(!!reason && ['CODEX_ARCHIVE_UNCERTAIN','CODEX_THREAD_CHANGED','CODEX_THREAD_BUSY','CODEX_THREAD_UNAVAILABLE','SESSION_REVISION_CONFLICT'].includes(reason));
      setIssue(desktopFailure(reason,zh) || (zh?'未收到匹配的回执，请刷新会话后核对 Codex 状态。':
        'No matching receipt. Reload the session to check the Codex thread.'));
    } finally { flight.current=false; setBusy(false); }
  }

  return <section className="work-codex-thread" aria-label={zh?'Codex 对话管理':'Codex thread controls'}>
    <div><strong>{title}</strong><small>{state} · {native.slice(-8)}</small></div>
    {!unavailable && <button type="button" disabled={!ready} onClick={()=>{if(!reload)setIssue('');setTarget(binding);}}
      aria-haspopup="dialog">{action}</button>}
    {blocked && !unavailable && <p>{zh?'执行或团队占用结束后可整理这条对话。':'Available after the run and team release this session.'}</p>}
    {target===binding && !unavailable && <AgentDialog title={action+(zh?'？':'?')} kind="archive" onClose={close}>
      <dl>
        <dt>{zh?'成员':'Agent'}</dt><dd>{session.nickname || session.provider}</dd>
        <dt>{zh?'对话':'Thread'}</dt><dd>{title}{!title.endsWith(native.slice(-8)) && <> · <bdi>{native.slice(-8)}</bdi></>}</dd>
        <dt>{zh?'环境':'Source'}</dt><dd>{session.source_id}</dd>
        <dt>{zh?'目录':'Folder'}</dt><dd><bdi>{session.scope_root || session.scope_id}</bdi></dd>
      </dl>
      <p>{archive ? (zh?'ASG 会话和 Codex 原对话都会归档。同一对话下的子对话也可能一并归档。':
        'Archives both the ASG session and the original Codex thread. Its child threads may also be archived.') :
        (zh?'仅恢复 Codex 中的对话。ASG 会话仍处于归档状态，不恢复派工权限。':
          'Restores the conversation in Codex only. The ASG session stays archived with dispatch disabled.')}</p>
      {issue && <p role="alert">{issue}</p>}
      <footer>
        <button type="button" onClick={close}>{zh?'取消':'Cancel'}</button>
        {reload ? <button type="button" className="agent-confirm" onClick={()=>{close();onChanged();}}>
          {zh?'刷新会话':'Reload session'}
        </button> : <button type="button" disabled={!ready} className="agent-confirm" onClick={()=>void apply()}>
          {busy ? zh?'正在核对…':'Checking…' : archive ? zh?'确认归档':'Confirm archive' : zh?'确认恢复':'Confirm restore'}
        </button>}
      </footer>
    </AgentDialog>}
  </section>;
}
