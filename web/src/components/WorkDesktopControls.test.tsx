// @vitest-environment-options {"url":"http://tauri.localhost/"}
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { DesktopStatus } from '../api/desktop';
import WorkMenuBar from './WorkMenuBar';

const ready:DesktopStatus={core_state:'ready',background_count:1,restart_count:0,tray_available:true};

function fixture(initial:DesktopStatus) {
  vi.stubEnv('DEV',false);
  let state=initial;
  const onDesktopReady=vi.fn();
  const invoke=vi.fn(async (name:string)=>{
    if (name==='desktop_retry') state=ready;
    return name==='desktop_status' ? state : true;
  });
  vi.stubGlobal('__TAURI_INTERNALS__',{invoke});
  render(<WorkMenuBar onNewWork={vi.fn()} onDesktopReady={onDesktopReady}/>);
  return {invoke,onDesktopReady};
}

afterEach(()=>{cleanup();vi.unstubAllEnvs();vi.unstubAllGlobals();});

describe('desktop menu',()=>{
  it('offers a tray action and requires confirmation before quitting the local service',async()=>{
    const {invoke}=fixture(ready);
    const tray=await screen.findByRole('button',{name:'Run in background'});
    expect(tray.title).toContain('keeps active work running');
    fireEvent.click(tray);
    await waitFor(()=>expect(invoke).toHaveBeenCalledWith('desktop_background'));
    const dialog=document.querySelector('dialog')!;
    dialog.showModal=()=>{dialog.open=true;};
    dialog.close=()=>{dialog.open=false;};
    fireEvent.click(screen.getByRole('button',{name:'File'}));
    fireEvent.click(screen.getByRole('button',{name:'Quit ASG'}));
    expect(invoke).not.toHaveBeenCalledWith('desktop_quit');
    const confirm=await screen.findByRole('button',{name:'Confirm quit'});
    fireEvent.click(confirm);
    await waitFor(()=>expect(invoke).toHaveBeenCalledWith('desktop_quit'));
  });

  it('explains minimized active work when the tray is unavailable',async()=>{
    fixture({...ready,tray_available:false});
    await screen.findByText('Closing minimizes active work.');
    expect(screen.queryByRole('button',{name:'Run in background'})).toBeNull();
  });

  it('explains a port conflict and refreshes the view after a successful local restart',async()=>{
    const {invoke,onDesktopReady}=fixture({...ready,core_state:'conflict'});
    await screen.findByText(/Port 8787 is busy/);
    expect(screen.queryByRole('button',{name:'Run in background'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Restart local service'}));
    await screen.findByRole('button',{name:'Run in background'});
    expect(invoke).toHaveBeenCalledWith('desktop_retry');
    expect(onDesktopReady).toHaveBeenCalledOnce();
  });
});
