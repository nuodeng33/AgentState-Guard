import { ApiRequestError, type ApiClient } from '../api/client';
import { executionBase, normalizeRunEvent, type ExecutionRun, type RunEvent } from '../api/execution';
import { desktopFailure } from '../api/agentDesktop';
import { desktopEvent } from './AgentDesktopView';
import type { TeamStep } from '../api/team';

type Phase = 'commentary'|'partial_answer'|'final_answer';
type Item = string|number;
type Caption = [string,string];
type Step = { step:string; status:'pending'|'inProgress'|'completed' };
export type RunPlan = {seq:number; steps:Step[]; truncated:boolean};
export type RunRow = {
  seq:number; end:number; kind:string; time:string; caption:string;
  group:'report'|'action'|'receipt'; tone?:'result'|'attention';
  text?:string; detail?:string; plan?:RunPlan;
};
export type RunHistory = {after:number; events:RunEvent[]; omitted:number; plan?:RunPlan};
export const historyLimit=500;
export const windowSize=100;
const isPhase=(v:unknown):v is Phase=>v==='commentary'||v==='partial_answer'||v==='final_answer';
const itemId=(v:unknown):v is Item=>typeof v==='string' ? v.trim().length>0 : Number.isSafeInteger(v);

// Core masks sensitive data when writing the journal. Only permitted, public fields are
// rendered, and contiguous text is masked again after joining split stream chunks.
export function publicText(value:string) {
  return value
    .replace(/<(think|thinking|reasoning)\b[^>]*>[\s\S]*?(?:<\/\1>|$)/gi,'')
    .replace(/-----BEGIN (?:\w+ )?PRIVATE KEY-----[\s\S]*?(?:-----END (?:\w+ )?PRIVATE KEY-----|$)/gi,'***')
    .replace(/\b(?:sk-[a-z0-9_-]{10,}|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{16,}|xox[baprs]-[a-z0-9-]{10,}|bearer\s+[a-z0-9_.~+/=-]+)/gi,'***')
    .replace(/(?:\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|session[_-]?token|token|password|client[_-]?secret|secret)|密码|密钥)["']?\s*[:=：]\s*(?:"[^"\n]*"?|'[^'\n]*'?|[^\s,;\]}]+)/gi,'***');
}

/** Summary pages for a previous team can omit role metadata. Never show the orchestration template. */
export function runSummary(run:ExecutionRun,step:TeamStep|undefined,zh:boolean) {
  const input=run.input_summary.trim();
  const role=step?.kind || run.teamRole ||
    (/^You are the team lead A[1-8]\. Plan this round only\./.test(input) ? 'PLAN' :
      input.startsWith('You are the selected lead performing the final review.') ? 'REVIEW' : undefined);
  if(role) {
    const stage={PLAN:zh?'分工':'Planning',EXECUTE:zh?'执行':'Execution',REVIEW:zh?'复核':'Review'}[role];
    if(!step)return stage;
    const round=zh?'第 '+step.round+' 轮':'Round '+step.round;
    const suffix=' · 第 '+step.round+' 轮';
    const title=step.title.endsWith(suffix)?step.title.slice(0,-suffix.length):step.title;
    return [round,stage,publicText(title)].join(' · ');
  }
  if(/^(?:The previous plan exceeded the run limit\.|Your previous response failed format validation\.|ASG team role:)/.test(input))
    return zh?'团队协作':'Team assignment';
  return publicText(input) || run.id;
}

export function readPlan(event:RunEvent):RunPlan | undefined {
  const {steps,kind,truncated}=event.payload;
  if(event.kind!=='STATUS' || kind!=='plan.updated' || !Array.isArray(steps))return;
  const parsed:Step[]=[];
  for(const row of steps.slice(0,32)){
    if(!row || typeof row.step!=='string' || !row.step.trim() ||
      !['pending','inProgress','completed'].includes(row.status))return;
    parsed.push({step:publicText(row.step).slice(0,240),status:row.status});
  }
  return {seq:event.seq,steps:parsed,truncated:truncated===true || steps.length>32};
}

// A bounded live tail is kept independently of the historical page being read.
export async function readRunWindow(client:ApiClient,workId:string,runId:string,after:number) {
  const page=await client.get<{items:unknown[];has_more:boolean;history_status?:string;run_id?:string;work_id?:string}>(
    executionBase(workId)+'/runs/'+encodeURIComponent(runId)+'/events?after='+after+'&limit='+windowSize);
  if(!Array.isArray(page?.items) || page.items.length>windowSize || typeof page.has_more!=='boolean' ||
     page.run_id!=null && page.run_id!==runId || page.work_id!=null && page.work_id!==workId)
    throw new ApiRequestError('Invalid execution history');
  const events=page.items.map(value=>{
    const source=(value as {run_id?:unknown})?.run_id;
    if(source!=null && source!==runId)throw new ApiRequestError('Invalid event source');
    return normalizeRunEvent(value);
  });
  if(events.some((row,i)=>row.seq<=(i?events[i-1].seq:after)))
    throw new ApiRequestError('Invalid execution order');
  return {events,more:page.has_more,summary:page.history_status==='SUMMARY_ONLY'};
}

export function appendRunEvent(state:RunHistory,event:RunEvent) {
  if(event.seq<=state.after)return;
  state.after=event.seq;
  state.events.push(event);
  const plan=readPlan(event);
  if(plan)state.plan=plan;
  if(state.events.length>historyLimit){state.events.shift();state.omitted++;}
}

const stages:Record<Phase,Caption>={
  commentary:['公开汇报','Progress update'], partial_answer:['阶段答复','Partial answer'],
  final_answer:['最终回复','Final reply'],
};
const toolTypes:Record<string,Caption>={
  commandExecution:['命令执行','Command execution'], fileChange:['文件修改','File change'],
  mcpToolCall:['外部工具','External tool'],dynamicToolCall:['工具调用','Tool call'],
  webSearch:['网页检索','Web search'],imageView:['查看图片','View image'],
  imageGeneration:['生成图片','Image generation'],collabAgentToolCall:['成员协作','Agent collaboration'],sleep:['等待','Wait'],
};
const toolStates:Record<string,Caption>={
  inProgress:['执行中','Running'],in_progress:['执行中','Running'],pending:['等待执行','Pending'],
  failed:['失败','Failed'],declined:['已拒绝','Declined'],completed:['已结束','Completed'],
};
const records:Record<string,Caption>={
  INPUT:['已记录本次指令','Instruction recorded'],
  DISPATCH_INTENT:['已记录派工意图，等待接收回执','Dispatch requested, awaiting receipt'],
  DISPATCH_ACCEPTED:['运行已接收','Dispatch acknowledged'],
  PROVIDER_RESULT:['成员回合结束','Agent turn ended'],
  RESPONSE_INTENT:['已记录答复，等待发送','Response recorded, awaiting dispatch'],
  RESPONSE_DISPATCH_INTENT:['正在发送答复','Sending response'],
  RESPONSE_SENT:['答复已发出','Response sent'],
  STEER_INTENT:['你补充的要求','Your guidance'],
  STEER_ACCEPTED:['当前轮次已接收补充要求','Guidance accepted for this turn'],
  STEER_REJECTED:['本次引导未被接收','Guidance rejected'],
  STEER_UNCERTAIN:['引导是否送达待核实','Guidance receipt unconfirmed'],
  CANCEL_REQUESTED:['已请求停止','Stop requested'],CANCEL_SENT:['停止指令已发出','Stop command sent'],
  RECONCILIATION:['已核对原执行状态','Run status reconciled'],
  RUN_COMPLETED:['ASG 确认执行结束','ASG confirmed completion'],
  RUN_FAILED:['执行失败','Execution failed'], RUN_UNCERTAIN:['执行结果待核实','Outcome unconfirmed'],
  RUN_CANCELLED:['执行已停止','Execution stopped'],RUN_INTERRUPTED:['执行中断','Execution interrupted'],
  OUTPUT_TRUNCATED:['输出达到上限，仅保留部分记录','Output limit reached. Some records were omitted.'],
  ERROR:['执行出现错误','Execution error'],
};
const decisions:Record<string,Caption>={
  ALLOW_ONCE:['允许本次','Allow once'],DENY:['拒绝','Deny'],CANCEL:['取消','Cancel'],
};
function caption(dict:Record<string,Caption>,v:unknown,i:number) {
  return typeof v==='string' && Object.prototype.hasOwnProperty.call(dict,v) ? dict[v][i] : undefined;
}

const steerFailures:Record<string,Caption>={
  STEER_UNSUPPORTED:['此成员不支持中途引导。','This agent does not support mid-run guidance.'],
  STEER_RUN_NOT_ACTIVE:['这次执行当前无法接收引导。','This run cannot accept guidance right now.'],
  STEER_TARGET_CHANGED:['执行目标已变化，请核对成员和当前轮次。','The target changed. Check the agent and turn.'],
  STEER_UNCONFIRMED:['有一条引导尚未核实，请先核对回执。','Check the previous guidance receipt first.'],
  STEER_JOURNAL_LIMIT:['执行记录已达上限，无法继续补充。','Run activity is full. No further guidance can be sent.'],
  WORK_REQUIREMENT_CHANGED:['需求已变更，请核对当前轮次。','Requirements changed. Check the current turn.'],
  WORK_STAGE_TASK_CHANGED:['阶段或负责人已变更，请核对任务后再引导。','The stage or assignee changed. Review the task before sending guidance.'],
  STAGE_PLAN_INPUT_CHANGED:['执行计划已变更，请核对当前阶段。','The plan changed. Check the current stage.'],
  EXECUTION_SCOPE_PLACEMENT_CHANGED:['工作目录位置已变更，请核对保护目录。','The workspace moved. Check the protected directory.'],
  WORK_REQUEST_INVALID:['请检查补充要求，最多 4000 字。','Check the guidance. Use up to 4,000 characters.'],
  RUN_REVISION_CONFLICT:['执行状态已变化，请核对最新进度。','The run changed. Check the latest progress.'],
  WORK_CONTENT_SENSITIVE:['补充要求含疑似凭据，请移除后再发送。','Remove possible credentials before sending.'],
  STEER_INPUT_INVALID:['请输入不超过 4000 字的补充要求。','Enter up to 4,000 characters of guidance.'],
};
export function steerFailure(code:unknown,zh:boolean) {
  return caption(steerFailures,code,zh?0:1);
}

function actionLabel(payload:Record<string,unknown>,i:number) {
  const {kind,item_type,title,status}=payload;
  if (['agentMessage','userMessage','reasoning','plan'].includes(String(item_type)))return;
  // Legacy public captions have no item_type. Do not echo arbitrary tool titles,
  // command lines, tool parameters, stdout or approval answers.
  const legacy=title==='Read file' ? ['读取文件','Read file'][i] : undefined;
  const tool=caption(toolTypes,item_type,i) || legacy || ['工具调用','Tool call'][i];
  const result=caption(toolStates,status,i) ||
    (kind==='tool.started' ? ['开始','Started'][i] : kind==='tool.completed' ? ['已结束','Ended'][i] :
      kind==='tool.updated' ? ['状态更新','Updated'][i] : '');
  return [tool,result].filter(Boolean).join(' · ');
}

function isPrivate(p:Record<string,unknown>){
  return p.secret===true || p.private===true || p.replay===true ||
    p.item_type==='reasoning' || p.kind==='reasoning' || (p.phase!=null && !isPhase(p.phase));
}

function teamReport(text:string,role:string|undefined,zh:boolean) {
  if(role!=='PLAN' && role!=='REVIEW')return;
  const value=text.trim().replace(/^\x60{3}(?:json)?\s*|\s*\x60{3}$/gi,'');
  if(!value.startsWith('{'))return;
  try {
    const data=JSON.parse(value);
    if(role==='PLAN' && Array.isArray(data.assignments) && data.assignments.length>0 && data.assignments.length<=8 &&
      data.assignments.every((job:Record<string,unknown>)=>job && typeof job.agent==='string' &&
        /^A[1-8]$/.test(job.agent) && typeof job.title==='string' && typeof job.instruction==='string')){
      return {caption:zh?'带队人分工':'Lead assignments',
        text:data.assignments.map((job:{agent:string;title:string})=>job.agent+' · '+job.title).join('\n'),
        detail:data.assignments.map((job:{agent:string;instruction:string})=>job.agent+' · '+job.instruction).join('\n\n')};
    }
    if(role==='REVIEW' && ['PASS','REVISE'].includes(data.decision) && typeof data.feedback==='string'){
      const decision=data.decision==='PASS' ? (zh?'建议通过':'Recommends approval') : (zh?'要求返工':'Revision requested');
      return {caption:(zh?'带队人复核':'Lead review')+' · '+decision,text:data.feedback,
        detail:typeof data.result==='string' ? data.result : undefined};
    }
  } catch { /* A partial message need not be valid JSON. */ }
}

/** Phase annotations may precede or follow a message. */
function messagePhases(events:RunEvent[]) {
  const phases=new Map<Item,Phase>();
  for(const {kind,payload:p} of events){
    if(!isPrivate(p) && (kind==='TEXT'||(kind==='STATUS'&&p.kind==='message.phase'))&&itemId(p.item_id)&&isPhase(p.phase))
      phases.set(p.item_id,p.phase);
  }
  return phases;
}

export function deliveryEvents(events:RunEvent[]) {
  const phases=messagePhases(events);
  return events.flatMap(event=>{
    const p=event.payload;
    if(event.kind!=='TEXT' || isPrivate(p) || typeof p.text!=='string') return [];
    const phase=itemId(p.item_id) ? phases.get(p.item_id) : isPhase(p.phase) ? p.phase : undefined;
    return [{...event, text:publicText(p.text), phase, progress:phase==='commentary' || phase==='partial_answer'}];
  });
}

/** Present one run only. */
export function journalRows(events:RunEvent[],zh:boolean,role?:string):RunRow[] {
  const i=zh?0:1;
  const phases=messagePhases(events);
  const rows:RunRow[]=[];
  for(let index=0;index<events.length;index++){
    const event=events[index],p=event.payload;
    const {seq,kind}=event;
    const identity={seq,end:seq,time:event.created_at,kind};
    if(isPrivate(p))continue;
    if(['STEER_INTENT','STEER_ACCEPTED','STEER_REJECTED','STEER_UNCERTAIN'].includes(kind)){
      const intent=kind==='STEER_INTENT',warning=kind==='STEER_REJECTED' || kind==='STEER_UNCERTAIN';
      const text=intent && typeof p.input==='string' ? publicText(p.input).slice(0,4000) :
        warning ? steerFailure(p.reason_code,zh) : undefined;
      rows.push({...identity,group:intent || warning ? 'action':'receipt',tone:warning ? 'attention' : undefined,
        caption:records[kind][i],text});
      continue;
    }
    if(kind==='TEXT' || kind==='MESSAGE'){
      if(typeof p.text!=='string' || (kind==='MESSAGE' && p.role && !['assistant','agent'].includes(String(p.role))))continue;
      const item=p.item_id;
      const phase=itemId(item) ? phases.get(item) : isPhase(p.phase) ? p.phase : undefined;
      const parts=[p.text];
      while(kind==='TEXT' && itemId(item)){
        const next=events[index+1];
        if(!next || next.seq!==identity.end+1 || next.kind!=='TEXT' || next.payload.item_id!==item ||
           typeof next.payload.text!=='string' || isPrivate(next.payload))break;
        parts.push(next.payload.text); identity.end=next.seq; index++;
      }
      const text=publicText(parts.join(''));
      if(!text.trim())continue;
      const draft=phase==='partial_answer' && (role==='PLAN' || role==='REVIEW');
      const report=(!phase || phase==='final_answer' || draft) ? teamReport(text,role,zh) : undefined;
      if(draft){
        const label=role==='PLAN' ? (zh?'分工草稿 · 未派发':'Assignment draft · Not dispatched')
          : (zh?'复核草稿 · 未用于验收':'Review draft · Not used for acceptance');
        rows.push({...identity,group:'report',caption:label,text:report?.text || text,detail:report ? text : undefined});
        continue;
      }
      rows.push({...identity,group:'report',tone:phase==='final_answer'?'result':undefined,
        caption:phase ? stages[phase][i] : (zh?'执行输出':'Execution output'),text,...report});
      continue;
    }
    if(kind==='STATUS'){
      const plan=readPlan(event);
      if(plan)rows.push({...identity,group:'receipt',caption:zh?'计划已更新':'Plan updated',plan});
      else if(p.kind==='message.phase' && isPhase(p.phase)) rows.push({...identity,group:'receipt',
        caption:(zh?'消息标记':'Message phase')+' · '+stages[p.phase][i]});
      else if(p.kind==='turn.started')rows.push({...identity,group:'receipt',caption:zh?'成员已开始执行':'Agent turn started'});
      else if(p.kind==='guidance.claimed')rows.push({...identity,group:'receipt',
        caption:zh?'DSH 已在本轮下一步读取引导':'DSH picked up guidance in this turn'});
      continue;
    }
    if(kind==='TOOL' || kind==='DESKTOP' || kind==='FILE_CHANGE' || kind==='APPROVAL' || kind==='QUESTION'){
      const action=kind==='DESKTOP' ? desktopEvent(p,zh) : kind==='TOOL' ? actionLabel(p,i) :
        kind==='FILE_CHANGE' ? (zh?'记录到文件变更':'File change recorded') :
        kind==='APPROVAL' ? (zh?'成员发起审批':'Approval requested') : (zh?'成员提出问题':'Question raised');
      if(!action)continue;
      const saved=p.saved as Record<string,unknown>|undefined;
      const description=kind==='DESKTOP' && p.last_action==='save' && typeof saved?.path==='string' &&
        Number.isSafeInteger(saved.bytes) ? publicText(saved.path)+' · '+saved.bytes+(zh?' 字节':' bytes') :
        kind==='APPROVAL' && p.approval_kind==='command_execution' ? (zh?'命令执行':'Command execution') :
        kind==='APPROVAL' && p.approval_kind==='file_change' ? (zh?'文件修改':'File change') : undefined;
      const detail=kind==='QUESTION' && Array.isArray(p.questions) ?
        p.questions.slice(0,3).filter(q=>q && q.secret!==true && typeof q.question==='string')
          .map(q=>publicText(q.question)).join('\n') : undefined;
      rows.push({...identity,group:'action',caption:action,text:description,
        detail,tone:['failed','declined'].includes(String(p.status))?'attention':undefined});
      continue;
    }
    // RUN_COMPLETED is the end of finalization and may record a failed output check.
    const state=kind==='RUN_COMPLETED' && ['FAILED','CANCELLED','INTERRUPTED','UNCERTAIN'].includes(String(p.state))
      ? 'RUN_'+p.state : kind;
    const mismatch=kind==='OUTPUT_TRUNCATED' && p.reason_code==='EXECUTION_OUTPUT_MISMATCH';
    const title=mismatch ? (zh?'输出不一致，请核对原会话':'Output mismatch. Check the original session.') : caption(records,state,i);
    if(!title)continue;
    const warning=['ERROR','OUTPUT_TRUNCATED','RUN_FAILED','RUN_UNCERTAIN','RUN_INTERRUPTED'].includes(state);
    const code=typeof p.reason_code==='string' && /^[A-Z0-9_]{1,70}$/.test(p.reason_code) ? p.reason_code : '';
    const decision=kind==='RESPONSE_INTENT' && caption(decisions,(p.response as {decision?:unknown}|null)?.decision,i);
    rows.push({...identity,group:warning?'action':'receipt',tone:warning?'attention':undefined,caption:title,
      text:warning && code && !mismatch ? desktopFailure(code,zh) || code : decision || undefined});
  }
  return rows;
}
