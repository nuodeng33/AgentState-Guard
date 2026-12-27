import {act,cleanup,fireEvent,render,screen,within} from '@testing-library/react';
import {afterEach,describe,expect,it,vi} from 'vitest';
import type {ApiClient} from '../api/client';
import type {ExecutionRun,RunEvent} from '../api/execution';
import {I18nProvider} from '../i18n/I18nProvider';
import {appendRunEvent,deliveryEvents,journalRows,readRunWindow,runSummary,type RunHistory} from './runJournalRows';
import RunJournal from './RunJournal';

const at='2026-12-27T10:04:07.000Z';
const run:ExecutionRun={id:'r1',session_id:'s1',requirement_version:3,status:'RUNNING',
  input_summary:'Review',last_seq:8,coverage:null,change_refs:[],pending_responses:[],created_at:at};
const event=(seq:number,kind:string,payload:Record<string,unknown>={}):RunEvent=>({seq,kind,payload,created_at:at});
const text=(seq:number,body:string,id?:string,phase?:string)=>event(seq,'TEXT',{text:body,item_id:id,phase});
const phase=(seq:number,id:string,value:string)=>event(seq,'STATUS',{kind:'message.phase',item_id:id,phase:value});
const step=(seq:number,label:string,status:string)=>event(seq,'STATUS',{kind:'plan.updated',
  steps:[{step:label,status}],truncated:seq===1});
const history=(events:RunEvent[])=>{
  const state:RunHistory={after:0,omitted:0,events:[]};
  events.forEach(row=>appendRunEvent(state,row));
  return state;
};
const target=(n:number)=>({sessionId:'s1',runId:'r1',eventSeq:n});
function setup(events:RunEvent[]){
  const get=vi.fn(async (_path:string):Promise<unknown>=>({items:[],has_more:false}));
  return {get,props:{client:{get} as unknown as ApiClient,workId:'w',run,history:history(events)}};
}
afterEach(cleanup);

describe('public execution records',()=>{
  it('keeps guidance and its separate receipts locatable without including them in deliverables',()=>{
    const events=[
      event(1,'STEER_INTENT',{input:'Keep the original. API_KEY=hidden',request_id:'opaque-id'}),
      event(2,'STEER_ACCEPTED',{input:'hidden',request_id:'opaque-id'}),
      event(3,'STEER_REJECTED',{reason_code:'STEER_TARGET_CHANGED',message:'hidden'}),
      event(4,'STEER_UNCERTAIN',{reason_code:'hidden'}),
      event(5,'STEER_INTENT',{input:'hidden',secret:true}),
    ];
    const rows=journalRows(events,false);
    expect(rows[0]).toMatchObject({seq:1,group:'action',text:'Keep the original. ***'});
    expect(rows[1]).toMatchObject({seq:2,group:'receipt',caption:'Guidance accepted for this turn'});
    expect(rows[2]).toMatchObject({seq:3,tone:'attention',text:'The target changed. Check the agent and turn.'});
    expect(rows[3]).toMatchObject({seq:4,tone:'attention',caption:'Guidance receipt unconfirmed'});
    expect(JSON.stringify(rows)).not.toMatch(/hidden|opaque-id/);
    expect(deliveryEvents(events)).toEqual([]);
    const {props}=setup(events);
    render(<I18nProvider systemLanguage="zh-CN"><RunJournal {...props} target={target(2)}/></I18nProvider>);
    expect(screen.getByText('当前轮次已接收补充要求').closest('article')?.dataset.located).toBe('true');
    expect(screen.getByText('Keep the original. ***')).toBeTruthy();
  });

  it('hides internal instructions for archived roles and preserves ordinary task names',()=>{
    expect(runSummary({...run,input_summary:'You are the team lead A1. Plan this round only. Do not execute work.'},undefined,true)).toBe('分工');
    expect(runSummary({...run,input_summary:'You are the selected lead performing the final review. Check...'},undefined,true)).toBe('复核');
    expect(runSummary({...run,input_summary:'Your previous response failed format validation. Return only a valid JSON object.'},undefined,true)).toBe('团队协作');
    expect(runSummary({...run,input_summary:'核对海湾市集开场时间'},undefined,true)).toBe('核对海湾市集开场时间');
  });
  it('joins only contiguous chunks with the same item, honors late and early phases and keeps legacy output neutral',()=>{
    const rows=journalRows([
      phase(1,'alpha','commentary'),text(2,'Working ','alpha'),text(3,'on it','alpha'),
      text(4,'Draft','beta','partial_answer'),text(5,'Complete','omega'),phase(6,'omega','final_answer'),
      text(7,'Legacy','unmarked'),text(8,'Unknown'),text(9,'Unrelated'),
    ],false);
    expect(rows.filter(row=>row.group==='report').map(row=>[row.seq,row.end,row.caption,row.text])).toEqual([
      [2,3,'Progress update','Working on it'],[4,4,'Partial answer','Draft'],[5,5,'Final reply','Complete'],
      [7,7,'Execution output','Legacy'],[8,8,'Execution output','Unknown'],[9,9,'Execution output','Unrelated'],
    ]);
  });

  it('never presents private reasoning, raw tool content or response values as public text',()=>{
    const rows=journalRows([
      event(1,'REASONING',{text:'nonpublic'}),event(2,'HISTORY',{text:'nonpublic'}),
      event(3,'TOOL',{title:'nonpublic',item_type:'commandExecution',text:'nonpublic',arguments:'nonpublic',kind:'tool.started'}),
      event(4,'STATUS',{title:'nonpublic',text:'nonpublic',kind:'plan.updated',steps:[{step:'nonpublic',status:'private'}]}),
      event(5,'MESSAGE',{role:'system',text:'nonpublic'}),event(6,'INPUT',{input:'nonpublic'}),
      event(7,'RESPONSE_INTENT',{response:{secret:'nonpublic'},text:'nonpublic'}),
      event(8,'QUESTION',{questions:[{secret:true,text:'nonpublic'}]}),
      event(9,'TEXT',{text:'nonpublic',secret:true}),
      text(10,'API_KEY=abcd','secret'),text(11,'efghijkl','secret'),
      text(12,'Token: hiddenvalue123','other'),text(13,'Public note'),
    ],false);
    expect(JSON.stringify(rows)).not.toMatch(/nonpublic|abcdefghijkl|hiddenvalue/);
    expect(rows.find(row=>row.seq===3)?.caption).toBe('Command execution · Started');
    expect(rows.find(row=>row.seq===13)?.text).toBe('Public note');
  });

  it('renders the final team decision and handoff fields without treating a draft as an approved decision',()=>{
    const assessment=JSON.stringify({decision:'PASS',title:'Timing',feedback:'Both captions checked.',result:'Delivers both files.'});
    const review=journalRows([text(1,assessment,'draft','commentary'),text(2,assessment,'result','final_answer')],true,'REVIEW');
    expect(review[0].caption).toBe('公开汇报');
    const draft=journalRows([text(1,assessment,'before','partial_answer')],true,'REVIEW')[0];
    expect(draft).toMatchObject({caption:'复核草稿 · 未用于验收',text:'Both captions checked.',detail:assessment});
    expect(draft.tone).toBeUndefined();
    expect(review[1]).toMatchObject({caption:'带队人复核 · 建议通过',text:'Both captions checked.',detail:'Delivers both files.'});
    expect(journalRows([text(1,JSON.stringify({assignments:[{agent:'A3',title:'Check',instruction:'Check the note.'}]}))],true,'PLAN')[0])
      .toMatchObject({caption:'带队人分工',text:'A3 · Check',detail:'A3 · Check the note.'});
  });

  it('keeps only a public question and the decision verb, excluding private fields and tool arguments',()=>{
    const rows=journalRows([
      event(1,'QUESTION',{questions:[{question:'Which target?'},{secret:true,question:'hidden value'}]}),
      event(2,'APPROVAL',{approval_kind:'file_change',command:'hidden value'}),
      event(3,'RESPONSE_INTENT',{response:{decision:'ALLOW_ONCE',answers:{target:'hidden value'}}}),
      event(4,'TEXT',{text:'hidden value',phase:'analysis'}),
      text(5,'<think>hidden value</think>Public answer','end','final_answer'),
    ],true);
    expect(JSON.stringify(rows)).not.toContain('hidden value');
    expect(rows.map(row=>row.text || row.detail)).toEqual(['Which target?','文件修改','允许本次','Public answer']);
  });

  it('distinguishes delivery intent, a dispatch acknowledgment, a provider result and a failed file check',()=>{
    const rows=journalRows([
      event(1,'DISPATCH_INTENT',{command:'unsafe'}),event(2,'DISPATCH_ACCEPTED'),
      event(3,'PROVIDER_RESULT',{status:'completed',text:'not a report'}),
      event(4,'RUN_COMPLETED',{state:'FAILED',reason_code:'DESKTOP_OUTPUT_MISSING'}),
      event(5,'OUTPUT_TRUNCATED',{reason_code:'EXECUTION_OUTPUT_MISMATCH'}),
    ],true);
    expect(rows.map(row=>row.caption)).toEqual(['已记录派工意图，等待接收回执','运行已接收','成员回合结束','执行失败','输出不一致，请核对原会话']);
    expect(rows[3].text).toContain('未找到约定的新文件');
    expect(JSON.stringify(rows)).not.toMatch(/unsafe|not a report/);
  });

  it('replaces the plan, retains it after the live tail rolls over, and deduplicates replay',()=>{
    const state=history([step(1,'First draft','inProgress'),step(2,'Check sound','completed')]);
    appendRunEvent(state,step(2,'Duplicate','pending'));
    for(let n=3;n<=510;n++)appendRunEvent(state,text(n,'Update'));
    expect(state.plan?.steps).toEqual([{step:'Check sound',status:'completed'}]);
    expect(state.events.length).toEqual(500);
    expect(state.omitted).toBe(10);
  });

  it('localizes the current plan, public reports, receipts and source text expansion',()=>{
    const {props}=setup([step(1,'确认入场时间','inProgress'),text(2,'正在核对。','first','commentary'),
      event(3,'DESKTOP',{app:'NOTEPAD',last_action:'save',step:4,saved:{path:'final.txt',bytes:122}}),
      text(4,'通知内容'.repeat(190),'final','final_answer'),event(5,'PROVIDER_RESULT')]);
    render(<I18nProvider systemLanguage="zh-CN"><RunJournal {...props}/></I18nProvider>);
    expect(screen.getByText('执行计划')).toBeTruthy();
    expect(screen.getByText('进行中 · 确认入场时间')).toBeTruthy();
    expect(screen.getByText('公开汇报')).toBeTruthy();
    expect(screen.getByText('最终回复')).toBeTruthy();
    expect(screen.getByText('final.txt · 122 字节')).toBeTruthy();
    expect(screen.queryByText('成员回合结束')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'只看汇报'}));
    expect(screen.queryByText('final.txt · 122 字节')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'展开原文'}));
    expect(screen.getByRole('button',{name:'收起原文'}).getAttribute('aria-expanded')).toBe('true');
    fireEvent.click(screen.getByRole('button',{name:'加上回执'}));
    expect(screen.getByText('成员回合结束')).toBeTruthy();
    expect(screen.getByText('计划已更新')).toBeTruthy();
  });

  it('matches an event inside a grouped reply and keeps it pinned while later events arrive',()=>{
    const rows=[text(1,'One ','x'),text(2,'reply','x')];
    const {props,get}=setup(rows);
    const selected=target(2);
    const view=render(<RunJournal {...props} target={selected}/>);
    const entry=screen.getByText('One reply').closest('article');
    expect(entry?.dataset.located).toBe('true');
    expect(entry?.dataset.end).toBe('2');
    expect(document.activeElement).toBe(entry);
    view.rerender(<RunJournal {...props} history={history([...rows,event(3,'PROVIDER_RESULT')])} target={selected}/>);
    expect(document.activeElement).toBe(entry);
    expect(get).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:/Jump to latest/}));
    expect(entry?.dataset.located).toBeUndefined();
  });

  it('fetches the exact older window, keeps subsequent requests separate and returns to the live tail',async()=>{
    const {props,get}=setup([text(1060,'Latest update')]);
    let release!:(v:unknown)=>void;
    get.mockImplementationOnce(()=>new Promise(resolve=>{release=resolve;}))
      .mockResolvedValueOnce({items:[{seq:300,type:'DISPATCH_ACCEPTED',payload:{},observed_at:at}],has_more:true});
    const view=render(<RunJournal {...props} target={target(75)}/>);
    expect(get.mock.calls[0][0]).toBe('/api/v1/works/w/runs/r1/events?after=24&limit=100');
    view.rerender(<RunJournal {...props} target={target(300)}/>);
    const receipt=await screen.findByText('Dispatch acknowledged');
    expect(receipt.closest('article')?.dataset.located).toBe('true');
    expect(get.mock.calls[1][0]).toBe('/api/v1/works/w/runs/r1/events?after=249&limit=100');
    await act(async()=>release({items:[text(75,'Unrelated earlier request')],has_more:true}));
    expect(screen.queryByText('Unrelated earlier request')).toBeNull();
    expect(screen.getByText('Located #300')).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:/Jump to latest/}));
    expect(within(screen.getByRole('log')).getByText('Latest update')).toBeTruthy();
  });

  it('does not substitute an adjacent event for a missing or unavailable one',async()=>{
    const {props,get}=setup([text(501,'Latest')]);
    get.mockResolvedValueOnce({items:[text(42,'Unrelated event')],has_more:false});
    const view=render(<RunJournal {...props} target={target(41)}/>);
    await screen.findByText('No public record available for event #41.');
    expect(screen.getByText('Unrelated event').closest('article')?.dataset.located).toBeUndefined();
    view.rerender(<RunJournal {...props} run={{...run,history_status:'SUMMARY_ONLY'}} target={target(42)}/>);
    expect(screen.queryByText('Latest')).toBeNull();
    expect(screen.getByText(/Only the summary remains/)).toBeTruthy();
    expect(get).toHaveBeenCalledOnce();
  });

  it('rejects unordered or duplicate cursors in historical responses',async()=>{
    const {props,get}=setup([]);
    get.mockResolvedValueOnce({items:[text(5,'One'),text(5,'Another')],has_more:false});
    await expect(readRunWindow(props.client,'w','r',3)).rejects.toThrow('Invalid execution order');
    get.mockResolvedValueOnce({items:[{...text(4,'Wrong run'),run_id:'elsewhere'}],has_more:false});
    await expect(readRunWindow(props.client,'w','r',3)).rejects.toThrow('Invalid event source');
  });
});
