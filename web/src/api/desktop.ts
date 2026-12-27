import { isPackagedTauri } from './url';

type Command = 'desktop_status' | 'desktop_background' | 'desktop_quit' | 'desktop_retry';
type Shell = Window & { __TAURI_INTERNALS__?: {invoke: (name: Command) => Promise<unknown>} };
export type DesktopStatus = {
  tray_available: boolean;
  core_state: 'starting' | 'ready' | 'restarting' | 'stopped' | 'conflict';
  restart_count: number;
  background_count: number | null;
};

export function isDesktop() {
  return typeof window !== 'undefined' && !import.meta.env.DEV && isPackagedTauri(window.location);
}

// No plug-in, global bridge, or browser fallback. A failed host check must not send
// a session request to an unrelated process which happens to own the loopback port.
async function invoke(command: Command) {
  const ipc = isDesktop() && (window as Shell).__TAURI_INTERNALS__;
  if (!ipc) throw new Error('DESKTOP_UNAVAILABLE');
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      ipc.invoke(command),
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new Error('DESKTOP_UNAVAILABLE')), 2500);
      }),
    ]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

export async function getDesktopStatus(): Promise<DesktopStatus> {
  const s = await invoke('desktop_status') as DesktopStatus;
  if (!s || typeof s.tray_available !== 'boolean' ||
      !['starting','ready','restarting','stopped','conflict'].includes(s.core_state) ||
      !Number.isSafeInteger(s.restart_count) || s.restart_count < 0 ||
      !(s.background_count === null || Number.isSafeInteger(s.background_count) && s.background_count >= 0)) {
    throw new Error('DESKTOP_UNAVAILABLE');
  }
  return s;
}

export async function sendDesktopAction(command: Exclude<Command, 'desktop_status'>) {
  const result = await invoke(command);
  if (result !== true && !(command === 'desktop_quit' && result == null)) throw new Error('DESKTOP_NOT_APPLIED');
}
