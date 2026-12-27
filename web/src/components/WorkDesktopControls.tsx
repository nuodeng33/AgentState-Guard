import { useEffect, useId, useRef, useState } from 'react';
import { getDesktopStatus, isDesktop, sendDesktopAction, type DesktopStatus } from '../api/desktop';
import { useI18n } from '../i18n/I18nProvider';
import './WorkDesktopControls.css';

export function useDesktopStatus() {
  const [status, setStatus] = useState<DesktopStatus | null>(null);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    if (!isDesktop()) return;
    let live = true, busy = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function poll() {
      if (!live || document.hidden || busy) return;
      busy = true;
      try {
        const current = await getDesktopStatus();
        if (live) setStatus(old => JSON.stringify(old) === JSON.stringify(current) ? old : current);
      } catch {
        if (live) setStatus(null);
      } finally {
        busy = false;
        if (live && !document.hidden) timer = setTimeout(poll, 3000);
      }
    }
    function resume() { clearTimeout(timer); void poll(); }
    document.addEventListener('visibilitychange', resume);
    void poll();
    return () => { live = false; clearTimeout(timer); document.removeEventListener('visibilitychange', resume); };
  }, [refresh]);
  return {status, check: () => setRefresh(x => x+1)};
}

export default function WorkDesktopControls({status, check, disabled, quitting, closeQuit}: {
  status: DesktopStatus; check: () => void; disabled: boolean; quitting: boolean; closeQuit: () => void;
}) {
  const zh = useI18n().locale === 'zh-CN';
  const [busy,setBusy] = useState(false);
  const [failed,setFailed] = useState(false);
  const ref = useRef<HTMLDialogElement>(null);
  const title = useId();
  const tray = status.tray_available;
  const ready = status.core_state === 'ready';
  const retry = status.core_state === 'conflict' || status.core_state === 'stopped';
  const explanation = status.core_state === 'conflict'
    ? (zh ? '端口 8787 已被占用。请关闭冲突程序后重试。' : 'Port 8787 is busy. Close the conflicting app before retrying.')
    : (zh ? '本机服务已停止。' : 'Local service stopped.');
  async function apply(command: Parameters<typeof sendDesktopAction>[0]) {
    if (busy) return;
    setBusy(true); setFailed(false);
    try { await sendDesktopAction(command); }
    catch { setFailed(true); }
    finally { setBusy(false); check(); }
  }
  useEffect(() => {
    const dialog = ref.current;
    if (quitting && dialog && !dialog.open) dialog.showModal();
    else if (!quitting && dialog?.open) dialog.close();
  },[quitting]);
  const problem = failed && <span role="alert">{zh ? '未能确认操作，请核对托盘。' : 'Action unconfirmed. Check the tray.'}</span>;
  return <div className="work-native">
    {ready && !tray && (status.background_count ?? 0)>0 &&
      <small role="status">{zh ? '任务进行中，关窗会最小化。' : 'Closing minimizes active work.'}</small>}
    {ready ? tray && <button type="button" className="work-menu-trigger work-native-hide"
      disabled={disabled || busy} onClick={() => void apply('desktop_background')}
      aria-label={zh ? '后台继续' : 'Run in background'}
      title={zh ? '收至系统托盘继续运行。任务进行中关窗也会收至托盘，空闲时关窗退出。双击托盘图标返回，右键可退出。'
        : 'Keep working in the tray. Closing the window keeps active work running and exits when idle. Double-click the tray icon to return or right-click to quit.'}>
      <svg width="17" height="17" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.55"
        strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 12v4h14v-4M10 3v9m-4-4 4 4 4-4"/>
      </svg>
      <span>{zh ? '后台继续' : 'Run in background'}</span>
    </button> :
      retry ? <div className="work-native-retry"><span role="status">{explanation}</span>
        <button type="button" className="work-menu-trigger" disabled={disabled || busy} onClick={() => void apply('desktop_retry')}>
          {zh ? '重启本机服务' : 'Restart local service'}
        </button></div> : <small role="status">{status.core_state === 'starting' ?
        (zh ? '正在启动本机服务…' : 'Starting local service…') : (zh ? '正在恢复本机服务…' : 'Restarting local service…')}</small>}
    {!quitting && problem}
    <dialog aria-labelledby={title} ref={ref} onCancel={closeQuit}>
      <h2 id={title}>{zh ? '退出 ASG？' : 'Quit ASG?'}</h2>
      <p>{zh ? '退出将停止本机服务，中断正在运行的任务。重新打开后可能需要核对执行结果。'
        : 'Quitting stops the local service and interrupts active runs. You may need to verify their status when you return.'}</p>
      {ready && tray && <p>{zh ? '希望任务继续运行，可以选择「后台继续」。' :
        'Choose “Run in background” to keep work running.'}</p>}
      {problem}
      <div>
        <button className="work-menu-trigger" type="button" disabled={busy} onClick={closeQuit}>{zh ? '取消' : 'Cancel'}</button>
        <button className="work-menu-trigger" type="button" disabled={busy} onClick={() => void apply('desktop_quit')}>
          {zh ? '确认退出' : 'Confirm quit'}
        </button>
      </div>
    </dialog>
  </div>;
}
