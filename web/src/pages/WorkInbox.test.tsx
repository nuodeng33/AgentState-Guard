import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ApiClient } from '../api/client';
import { readInbox, type InboxEntry, type WorkInbox as Snapshot } from '../api/workInbox';
import WorkInbox from './WorkInbox';
import WorkOverview from './WorkOverview';

const row: InboxEntry = {
  id:'run/check',category:'ATTENTION',target:'RUN',work_id:'episode',work_title:'New episode',
  title:'Ending',agent:'Editor',state:'WAITING_INPUT',reason_code:null,updated_at:'2026-12-26T11:00:00Z',
  task_id:'caption',team_id:'team-a',run_id:'check',session_id:'writer',artifact_id:null,version:null,
};
function snapshot(...items:InboxEntry[]):Snapshot {
  return {items,counts:{ATTENTION:items.filter(i=>i.category==='ATTENTION').length,
    RUNNING:items.filter(i=>i.category==='RUNNING').length,
    REVIEW:items.filter(i=>i.category==='REVIEW').length},has_more:false};
}

const parallel:InboxEntry = {...row,id:'run/mix',run_id:'mix',session_id:'mixer',agent:'Mixer',title:'Theme',category:'RUNNING',state:'RUNNING'};
const final:InboxEntry = {...row,id:'result/saved',work_id:'other',work_title:'Other work',title:'Notes',agent:'DEEPSEEK_HARNESS',
  state:'COMPLETED',category:'REVIEW',target:'ARTIFACT',artifact_id:'report',version:3,reason_code:'TEAM_RESULT_SAVED'};

function fixture(initial:Snapshot) {
  const get=vi.fn(async (_path:string)=>initial);
  const props={client:{get} as unknown as ApiClient,onSelect:vi.fn(),visible:true};
  return {get,props};
}

afterEach(cleanup);

describe('work activity across projects',()=>{
  it('keeps each concurrent run, the named agent and exact saved version actionable',async()=>{
    const {props}=fixture(snapshot(row,parallel,final));
    render(<WorkInbox {...props}/>);
    const answer=await screen.findByRole('button',{name:'Answer · New episode · Ending · Editor · Needs your answer'});
    fireEvent.click(answer);
    fireEvent.click(screen.getByRole('button',{name:/View progress · New episode · Theme · Mixer/}));
    fireEvent.click(screen.getByRole('button',{name:/Open result · Other work · Notes · DSH/}));
    expect(props.onSelect.mock.calls).toEqual([[row],[parallel],[final]]);
    expect(screen.getByText('Notes · v3')).toBeTruthy();
    expect(screen.getAllByRole('listitem')).toHaveLength(3);
  });

  it('queries all actions of a category and ignores a late response for a prior filter',async()=>{
    const all=snapshot(row,parallel,final);
    const {props,get}=fixture(all);
    render(<WorkInbox {...props}/>);
    const running=await screen.findByRole('button',{name:'Running 1'});
    let release!:(v:Snapshot)=>void;
    get.mockReturnValueOnce(new Promise(resolve=>{release=resolve;}))
      .mockResolvedValueOnce({...all,items:[final]});
    fireEvent.click(running);
    expect(get).toHaveBeenLastCalledWith('/api/v1/works/inbox?limit=50&offset=0&category=RUNNING');
    fireEvent.click(screen.getByRole('button',{name:'Ready for review 1'}));
    await screen.findByText('Notes · v3');
    await act(async()=>release({...all,items:[parallel]}));
    expect(screen.queryByText('Theme')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Clear filter'}));
    await waitFor(()=>expect(screen.getAllByRole('listitem')).toHaveLength(3));
    expect(get).toHaveBeenLastCalledWith('/api/v1/works/inbox?limit=50&offset=0');
  });

  it('expands six rows and pages on the server without treating one work as one task',async()=>{
    const rows=Array.from({length:50},(_,i)=>({...parallel,id:'run/'+i,run_id:'run-'+i,title:'Task '+i}));
    const {props,get}=fixture({...snapshot(...rows),has_more:true});
    render(<WorkInbox {...props}/>);
    await screen.findByText('Task 0');
    expect(screen.getAllByRole('listitem')).toHaveLength(6);
    fireEvent.click(screen.getByRole('button',{name:'Show 44 more'}));
    expect(screen.getAllByRole('listitem')).toHaveLength(50);
    get.mockResolvedValueOnce(snapshot(row));
    fireEvent.click(screen.getByRole('button',{name:'Next page'}));
    await screen.findByText('Ending');
    expect(get).toHaveBeenLastCalledWith('/api/v1/works/inbox?limit=50&offset=50');
    fireEvent.click(screen.getByRole('button',{name:'Previous page'}));
    await screen.findByText('Task 0');
  });

  it('allows recent work to open even if progress is unavailable, and retries without dispatching',async()=>{
    const {props,get}=fixture(snapshot(row));
    get.mockRejectedValueOnce(Error('private detail'));
    const onOpen=vi.fn();
    render(<WorkOverview {...props} items={[{id:row.work_id,title:row.work_title,owner:'Editor',requirement_version:4,updated_at:row.updated_at}]}
      onOpen={onOpen} onCreate={vi.fn()} onMore={vi.fn()} more={false}/>);
    const retry=await screen.findByRole('button',{name:'Retry progress'});
    expect(screen.queryByText(/private detail/)).toBeNull();
    fireEvent.click(screen.getByRole('link',{name:/Open work|Resume work/}));
    expect(onOpen).toHaveBeenCalledWith(row.work_id);
    fireEvent.click(retry);
    await screen.findByText('Ending');
    expect(props.onSelect).not.toHaveBeenCalled();
  });

  it('suspends reads offscreen and preserves the last known action on network loss',async()=>{
    const {props,get}=fixture(snapshot(row));
    const view=render(<WorkInbox {...props} visible={false}/>);
    expect(get).not.toHaveBeenCalled();
    view.rerender(<WorkInbox {...props}/>);
    await screen.findByText('Ending');
    get.mockRejectedValueOnce(Error('network'));
    fireEvent(document,new Event('visibilitychange'));
    await screen.findByText(/Showing earlier progress/);
    expect(screen.getByText('Ending')).toBeTruthy();
  });

  it('rejects missing targets, mixed filters and navigation outside the work namespace',()=>{
    for(const value of [{...row,work_id:'../x'},{...row,session_id:null},{...final,version:0}])
      expect(()=>readInbox(snapshot(value))).toThrow(/Invalid work inbox/);
    expect(()=>readInbox(snapshot(row,row))).toThrow(/Invalid/);
    expect(()=>readInbox(snapshot(row),'REVIEW')).toThrow(/Invalid/);
  });
});
