import {useEffect, useId, useRef, useState} from 'react';
import {ApiActionError, type ApiClient} from '../api/client';
import {executionBase, type WorkSession} from '../api/execution';
import {readTeamSnapshot, teamInProgress, type TeamSnapshot, type TeamInstruction, type TeamRequest, type WorkTeam} from '../api/team';
import {useI18n} from '../i18n/I18nProvider';
import type {ExecutionTarget, WorkRunActivity} from './WorkExecutionStatus';
import TeamBrief from './TeamBrief';
import TeamProgress, {teamReason, teamStatus} from './TeamProgress';
import './TeamPanel.css';

export type TeamDraft = {brief: TeamInstruction; pending?: TeamRequest; editing?: boolean};

type Props = {
  client: ApiClient; workId:string; version:number; revision:number; requirement:string;
  sessionName:(s:WorkSession)=>string; sessions:WorkSession[]; activity:WorkRunActivity[];
  visible:boolean; expanded:boolean; setExpanded:(open:boolean)=>void;
  sharing:boolean|null; ready:boolean; memory:Map<string,TeamDraft>;
  onCreate:(from?:WorkSession)=>void; onOpenRun:(target:ExecutionTarget)=>void;
  onOpenArtifact?:(id:string,version:number)=>void; onRevision:(revision:number)=>void;
  onTeamChange:(workId:string,team:WorkTeam|null)=>void;
};

function freshDraft(requirement:string, version:number):TeamDraft {
  return {brief:{goal:requirement.length <= 4000 ? requirement : '',criteria:'',requirement_version:version,
    session_ids:[],lead_session_id:null,max_rounds:3}};
}

export default function TeamPanel({client,workId,version,revision,requirement,sessions,sessionName,activity,
  visible,expanded,setExpanded,sharing,ready,memory,onCreate,onOpenRun,onOpenArtifact,onRevision,onTeamChange}:Props) {
  const zh=useI18n().locale==='zh-CN';
  const endpoint=executionBase(workId)+'/team';
  const panelId=useId();
  const [draft,setDraft] = useState(() => memory.get(workId) || freshDraft(requirement,version));
  const [snapshot,setSnapshot]=useState<TeamSnapshot|null>(null);
  const [failed,setFailed]=useState(false);
  const [rejected,setRejected]=useState('');
  const [sending,setSending]=useState(false);
  const [refresh,setRefresh]=useState(0);
  const generation=useRef(0);
  const submitting=useRef(false);
  const live=useRef(true);
  const seen=useRef(false);
  const callbacks=useRef({onRevision,setExpanded,onTeamChange});
  callbacks.current={onRevision,setExpanded,onTeamChange};
  const team=snapshot?.team;
  const ongoing=teamInProgress(team);
  const recording=!!draft.pending || sending;

  useEffect(()=>{
    if(team!==undefined)callbacks.current.onTeamChange(workId,team);
  },[team,workId]);

  function keep(next: TeamDraft) {
    memory.set(workId,next);
    setDraft(next);
  }

  useEffect(()=>{
    live.current=true;
    return ()=>{live.current=false;};
  },[]);

  useEffect(()=>{
    if(!visible || sending)return;
    let disposed=false;
    let timer:ReturnType<typeof setTimeout>;
    let reading=false;
    async function read(){
      if(disposed || reading || document.hidden)return;
      const seq=++generation.current;
      reading=true;
      try {
        const value=readTeamSnapshot(await client.get<TeamSnapshot>(endpoint),workId);
        if(disposed || generation.current!==seq)return;
        setSnapshot(old=>JSON.stringify(old)===JSON.stringify(value)?old:value);
        setFailed(false);
        if(value.work_revision>revision)callbacks.current.onRevision(value.work_revision);
        if(!seen.current && teamInProgress(value.team)) {
          callbacks.current.setExpanded(true);
        }
        seen.current=true;
      } catch {
        if(!disposed && generation.current===seq)setFailed(true);
      } finally {
        reading=false;
        if(!disposed && (expanded || ongoing))timer=setTimeout(()=>void read(),3000);
      }
    }
    function visibility(){
      clearTimeout(timer);
      if(!document.hidden)void read();
    }
    document.addEventListener('visibilitychange',visibility);
    void read();
    return ()=>{disposed=true;clearTimeout(timer);document.removeEventListener('visibilitychange',visibility);};
  },[client,endpoint,workId,visible,expanded,ongoing,sending,refresh,revision]);

  async function send(command:TeamRequest){
    if(submitting.current)return;
    submitting.current=true;
    ++generation.current;
    setSending(true);
    setRejected('');
    keep({...draft,pending:command});
    try {
      const value=readTeamSnapshot(await client.post<TeamSnapshot>(command.path,command.body),workId);
      if(!value.team)throw Error('MISSING_TEAM');
      if(!live.current)return;
      setSnapshot(value);
      setFailed(false);
      keep(freshDraft(requirement,version));
      if(value.work_revision>revision)onRevision(value.work_revision);
    } catch(error) {
      if(!live.current)return;
      if(error instanceof ApiActionError && error.status>=400 && error.status<500) {
        setRejected(teamReason(error.reasonCode || undefined, zh) || (zh ? '请核对当前工作和成员。' : 'Check the work and selected members.'));
        keep({...draft,pending:undefined});
      }
    } finally {
      submitting.current=false;
      if(live.current){setSending(false);setRefresh(n=>n+1);}
    }
  }

  function start(brief:TeamInstruction){
    if(ongoing || !ready || recording || failed || sharing===null || !snapshot)return;
    void send({path:endpoint,body:{...brief,request_id:crypto.randomUUID(),expected_revision:revision,consent:true}});
  }

  function control(action:'stop'|'pause'|'resume'){
    if(!team || recording || failed)return;
    void send({path:endpoint+'/'+encodeURIComponent(team.id)+'/'+action,
      body:{request_id:crypto.randomUUID(),expected_revision:team.revision}});
  }

  function name(id:string){
    const recorded = team?.members?.find(member=>member.session_id===id);
    if (recorded?.name) {
      const repeated = team?.members?.some(member=>member.session_id!==id && member.name===recorded.name);
      return repeated ? recorded.name+' · '+(recorded.native_id_suffix || id.slice(-8)) : recorded.name;
    }
    const session=sessions.find(s=>s.id===id);
    if(!session)return id.slice(0,8);
    const label=sessionName(session);
    return sessions.some(s=>s.id!==id && sessionName(s)===label) ? label+' · '+(session.native_session_id || id).slice(-8) : label;
  }

  const showProgress=team && (ongoing || !draft.editing);
  const shortStatus=showProgress ? teamStatus(team,zh) :
    (zh?'选定成员后，自动分工、交接和复核':'Choose members to plan, hand off and review');
  return <section className="team-panel" data-team-state={team?.state}>
    <button type="button" className="team-toggle" aria-expanded={expanded} aria-controls={panelId}
      aria-label={zh?'自主协作':'Autonomous team'}
      onClick={()=>setExpanded(!expanded)}>
      <svg aria-hidden="true" width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="1.6">
        <path d="M12 7H8a3 3 0 0 0-3 3v10m15-13h4a3 3 0 0 1 3 3v10M9 24h14"/>
        <circle cx="16" cy="7" r="4" fill="currentColor"/><circle cx="5" cy="24" r="3.5"/><circle cx="27" cy="24" r="3.5"/>
      </svg>
      <span><strong>{zh?'自主协作':'Autonomous team'}</strong>
        <small aria-live="polite">{shortStatus}</small></span>
      <span className="team-toggle-arrow" aria-hidden="true">›</span>
    </button>

    <div id={panelId} hidden={!expanded} className="team-content">
      {failed && <p role="alert">{zh ? '团队状态暂时无法更新。' : 'Could not refresh the team.'}
        <button type="button" onClick={()=>setRefresh(n=>n+1)}>{zh?'重新读取':'Reload team'}</button></p>}
      {draft.pending && !sending && <p role="alert">{zh ? '尚未收到回执。可用原请求核对，避免重复派发。' : 'Receipt missing. Check the same request to avoid a second dispatch.'}
        <button type="button" onClick={()=>void send(draft.pending!)}>{zh?'核对原请求':'Check original request'}</button></p>}
      {!snapshot && !failed && <p role="status">{zh?'正在读取团队…':'Loading team…'}</p>}
      {snapshot && (showProgress ?
        <TeamProgress client={client} workId={workId} team={team} activity={activity} name={name} disabled={recording || failed}
          visible={visible && expanded}
          onControl={control} onOpenRun={onOpenRun} onOpenArtifact={onOpenArtifact}
          onNew={()=>keep({...freshDraft(requirement,version),editing:true})}/> :
        <TeamBrief client={client} workId={workId} revision={revision} version={version} sharing={sharing} sessions={sessions} expanded={expanded}
          previous={team || undefined}
          activity={activity} sessionName={sessionName} draft={draft.brief} ready={ready && !failed} disabled={recording}
          onEdit={brief=>{keep({brief,editing:true});setRejected('');}} onAdd={onCreate} onStart={start}/>)}
      {sending && <p role="status">{zh?'正在核对回执…':'Checking receipt…'}</p>}
      {rejected && <p role="alert">{rejected}</p>}
    </div>
  </section>;
}
