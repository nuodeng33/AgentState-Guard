import { createRef } from 'react';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import WorkDesk from './WorkDesk';
import type { ApiClient } from '../api/client';
import type { WorkArtifactEntry } from './workContentTypes';

const archive: WorkArtifactEntry = { id: 'archive', title: 'Earlier notes', version: 7, requirement_version: 1, created_at: '2026-11-18T18:00:00+08:00' };
const recent: WorkArtifactEntry = { id: 'recent', title: 'Opening script', version: 1, requirement_version: 1, created_at: '2026-11-18T12:00:00Z' };
const work = { id: 'show', title: 'Podcast opening', owner: 'Production',
  requirement: 'Move the host entrance to second three.', requirement_version: 2,
  tasks: [{ id: 'sound', title: 'Check sound cues' }], artifacts: [archive, recent] };

afterEach(cleanup);

it('keeps same-name contributors distinct after archiving both sessions and opening a later team',()=>{
  const onOpenRun=vi.fn();
  const tasks=['red','blue'].map(color=>({id:color,title:color,stage:{
    state:'COMPLETED' as const, team_id:'previous', run_id:color+'-run', session_id:color+'-session',
    agent_name:'Reader',native_id_suffix:'id-'+color, provider:'CODEX',completed_at:'2026-12-27',requirement_version:2,
  }}));
  render(<WorkDesk work={{...work,tasks}} activity={[]} participants={[]} team={null}
    canOpen contents={{open:true,allTasks:false,allArtifacts:false}} onContents={vi.fn()}
    continueButton={createRef()} onContinue={vi.fn()} onOpen={vi.fn()} onOpenRun={onOpenRun}
    onCreate={vi.fn()} previewArtifact={()=>null}/>);
  for (const color of ['red','blue']) {
    expect(screen.getByText('Reader · id-'+color)).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'View run details · Reader · id-'+color+' · '+color}));
    expect(onOpenRun).toHaveBeenLastCalledWith({sessionId:color+'-session',runId:color+'-run'});
  }
});

it('uses team run receipts before the activity list catches up and protects earlier automatic stages',()=>{
  const onOpenRun=vi.fn();
  render(<WorkDesk work={{...work,tasks:[
    {id:'sound',title:'Mix cue',stage:{state:'ACTIVE',team_id:'plan',plan_state:'RUNNING'}},
    {id:'failed',title:'Old cue',stage:{state:'ACTIVE',team_id:'old',plan_state:'FAILED',
      plan_run_id:'failed-run',planned_session_id:'old-worker'}},
    {id:'skipped',title:'Export',stage:{state:'WAITING',team_id:'old',plan_state:'SKIPPED'}},
  ]}} team={{id:'plan',revision:8,state:'ACTIVE',phase:'WORKING',goal:'Finish',criteria:'Timecode',
    round:2,max_rounds:3,requirement_version:2,lead_session_id:'lead',session_ids:['lead','a'],
    members:[{name:'Mix',session_id:'a',read_only:true,provider:'CODEX'}],can_resume:false,
    sharing_enabled:false,result:null,steps:[{task_id:'sound',session_id:'a',title:'Mix cue',round:2,
      kind:'EXECUTE',state:'RUNNING',run_id:'mix-run',run_state:'WAITING_APPROVAL',depends_on:[]}]}}
    activity={[]} canOpen contents={{open:true,allTasks:false,allArtifacts:false}} onContents={vi.fn()}
    continueButton={createRef()} onContinue={vi.fn()} onOpen={vi.fn()} onOpenRun={onOpenRun}
    onAssign={vi.fn()} onCompleteStage={vi.fn()} onAddStage={vi.fn()} onCreate={vi.fn()} previewArtifact={()=>null}/>);
  expect(screen.queryByText('No recorded execution')).toBeNull();
  expect(screen.queryByRole('button',{name:/Complete stage|Plan next stage|Assign task/})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'Review approval · Mix · Mix cue'}));
  expect(onOpenRun).toHaveBeenCalledWith({sessionId:'a',runId:'mix-run'});
  expect(screen.getByText('Attempt failed')).toBeTruthy();
  expect(screen.getByText('Skipped')).toBeTruthy();
  fireEvent.click(screen.getByRole('button',{name:/View reason/}));
  expect(onOpenRun).toHaveBeenCalledWith({sessionId:'old-worker',runId:'failed-run'});
});

it('links a protected app from its workbench stage without reading other screen snapshots',async()=>{
  const get=vi.fn(async()=>({state:'EXPIRED',run_id:'run-b',session_id:'b',screen_id:null,step:4,
    app:'BROWSER',input_path:'page.html',reason_code:'DESKTOP_SNAPSHOT_EXPIRED'}));
  render(<WorkDesk work={work} desktopClient={{get} as unknown as ApiClient}
    participants={[{id:'b',name:'Reader',task_id:'sound',suffix:'suffix-b',desktop:{app:'BROWSER',input_path:'page.html'}}]}
    activity={[{id:'run-b',session_id:'b',provider:'CODEX',state:'COMPLETED',requirement_version:2,task_id:'sound',updated_at:'now'}]}
    canOpen contents={{open:true,allTasks:false,allArtifacts:false}} onContents={vi.fn()}
    continueButton={createRef()} onContinue={vi.fn()} onOpen={vi.fn()} onOpenRun={vi.fn()} onCreate={vi.fn()}
    previewArtifact={()=>null}/>);
  expect(get).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button',{name:/View desktop.*page.html.*suffix-b/}));
  await screen.findByText('The temporary view expired.');
  expect(get.mock.calls).toEqual([['/api/v1/works/show/runs/run-b/desktop']]);
});

it('shows requests for attention separately without reordering parallel stages and opens exact runs and outputs',()=>{
  const onOpenRun=vi.fn(),onAssign=vi.fn(),onOpen=vi.fn(),onRelations=vi.fn();
  const now='2026-11-29T00:00:00Z';
  render(<WorkDesk work={{...work,tasks:[{id:'waiting',title:'Unassigned task'},{id:'sound',title:'Mix cue',assignee:'Alex'},{id:'cut',title:'Final cut'}]}}
    activity={[{id:'done',session_id:'s2',task_id:'cut',state:'COMPLETED',provider:'CODEX',requirement_version:1,updated_at:now},
      {id:'question',session_id:'s1',task_id:'sound',state:'WAITING_INPUT',provider:'CODEX',requirement_version:2,updated_at:now}]}
    participants={[{id:'s1',task_id:'sound',name:'Ubuntu Codex'},{id:'s2',task_id:'cut',name:'Windows Codex'}]}
    outputs={[{run_id:'done',task_id:'cut',artifact_id:'edit',title:'Cut export',version:4}]}
    canOpen contents={{open:true,allTasks:false,allArtifacts:false}} onContents={vi.fn()} continueButton={createRef()} onContinue={vi.fn()}
    previewArtifact={()=>null} onOpen={onOpen} onCreate={vi.fn()} onAssign={onAssign} onOpenRun={onOpenRun} onRelations={onRelations}/>);
  const rows=within(screen.getByRole('region',{name:'Tasks'})).getAllByRole('listitem');
  expect(screen.getByText('Needs your attention')).toBeTruthy();
  expect(within(rows[1]).getByRole('button',{name:'Mix cue'})).toBeTruthy();
  expect(within(rows[1]).getByText(/Owner · Alex/)).toBeTruthy();
  fireEvent.click(within(rows[1]).getByRole('button',{name:/Answer question.*Ubuntu Codex/}));
  expect(onOpenRun).toHaveBeenCalledWith({sessionId:'s1',runId:'question'});
  expect(within(rows[0]).getByText('No recorded execution')).toBeTruthy();
  expect(rows[0].getAttribute('data-linked')).toBe('false');
  fireEvent.click(within(rows[0]).getByRole('button',{name:/Assign task/}));
  expect(onAssign).toHaveBeenCalledWith({kind:'task',id:'waiting',label:'Unassigned task'});
  fireEvent.click(within(rows[2]).getByRole('button',{name:'Cut export v4'}));
  expect(onOpen).toHaveBeenCalledWith({kind:'artifact',ref_id:'edit',version:4},'task-output:cut:edit:4');
  fireEvent.click(screen.getByRole('button',{name:'Open relationship map'}));
  expect(onRelations).toHaveBeenCalledOnce();
});

it('keeps parallel stages, previews a real dependency join and leaves completion under explicit control',()=>{
  const complete=vi.fn(),add=vi.fn();
  render(<WorkDesk work={{...work,tasks:[
    {id:'merge',title:'Master export',depends_on:['video','audio'],stage:{state:'WAITING',plan_state:'WAITING',planned_agent:'Linux editor'}},
    {id:'audio',title:'Audio stem',depends_on:[],stage:{state:'ACTIVE'}},
    {id:'video',title:'Video stem',depends_on:[],stage:{state:'COMPLETED'}},
  ]}} participants={[]} activity={[]} canOpen contents={{open:true,allTasks:false,allArtifacts:false}}
    onContents={vi.fn()} continueButton={createRef()} onContinue={vi.fn()} previewArtifact={()=>null} onOpen={vi.fn()} onCreate={vi.fn()}
    onCompleteStage={complete} onAddStage={add}/>);
  const layers=within(screen.getByRole('region',{name:'Tasks'})).getAllByRole('list');
  const roots=within(layers[0]).getAllByRole('listitem'),child=within(layers[1]).getByRole('listitem');
  expect(roots.map(node=>node.getAttribute('data-stage-node'))).toEqual(['audio','video']);
  expect(child.getAttribute('data-stage-node')).toBe('merge');
  fireEvent.click(within(roots[0]).getByRole('button',{name:'Complete stage'}));
  expect(complete).toHaveBeenCalledWith('audio');
  fireEvent.click(within(roots[1]).getByRole('button',{name:'Add next stage'}));
  expect(add).toHaveBeenCalledWith('video');
  expect(within(child).queryByText(/Linux editor/)).toBeNull();
  fireEvent.click(within(child).getByRole('button',{name:'Preview plan'}));
  expect(within(child).getByText(/Planned agent Linux editor/)).toBeTruthy();
  fireEvent.click(within(child).getByRole('button',{name:'Video stem'}));
  expect(document.activeElement).toBe(within(roots[1]).getByRole('button',{name:'Video stem'}));
});

it('reads only the newest artifact on entry and peeks at other versions on demand', () => {
  const onOpen = vi.fn();
  const previewArtifact = vi.fn((entry: WorkArtifactEntry, mode?: 'excerpt') => <p>
    {entry.id === recent.id && mode === 'excerpt' ? 'The host starts at second six.' : 'Selected original content'}
  </p>);
  render(<WorkDesk work={work} canOpen contents={{ open: true, allTasks: false, allArtifacts: false }}
    onContents={vi.fn()} continueButton={createRef<HTMLButtonElement>()} onContinue={vi.fn()}
    onOpen={onOpen} previewArtifact={previewArtifact} onCreate={vi.fn()} />);

  const requirement = screen.getByRole('button', { name: 'Open Podcast opening' });
  expect(within(requirement).getByText('v2')).toBeTruthy();
  expect(screen.getByText('The host starts at second six.')).toBeTruthy();
  expect(previewArtifact.mock.calls).toEqual([[recent, 'excerpt']]);
  expect(screen.getByRole('button', { name: 'Opening script v1' })).toBeTruthy();
  fireEvent.click(within(screen.getByRole('region', { name: 'Artifacts' })).getByRole('button', { name: 'From requirement v1' }));
  expect(onOpen).toHaveBeenCalledWith({ kind: 'requirement', ref_id: 'show', version: 1 }, 'origin:artifact:recent:1');

  const archived = screen.getByRole('button', { name: 'Earlier notes v7' });
  fireEvent.keyDown(archived, { key: ' ' });
  expect(previewArtifact).toHaveBeenCalledWith(archive);
  const reading = screen.getByRole('region', { name: 'Earlier notes' });
  expect(within(reading).getByText('Selected original content')).toBeTruthy();
  fireEvent.keyDown(reading, { key: 'Escape' });
  expect(screen.queryByRole('region', { name: 'Earlier notes' })).toBeNull();
  expect(document.activeElement).toBe(archived);
});
