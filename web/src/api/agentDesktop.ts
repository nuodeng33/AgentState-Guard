export type DesktopApp = 'NOTEPAD' | 'BROWSER';
export type AgentDesktop = { app: DesktopApp; input_path?: string | null; output_path?: string | null };
export type DesktopCapabilities = {
  apps: {app: DesktopApp; available: boolean; reason_code: string}[];
  max_screens: number; max_actions: number;
};
export type CodexThread = {
  owned: boolean; title: string | null;
  archive_state: 'LOCAL' | 'ARCHIVED' | 'RESTORED' | 'UNAVAILABLE';
};

export function desktopApp(app: DesktopApp, zh: boolean) {
  return app==='NOTEPAD' ? (zh?'记事本':'Notepad') : (zh?'离线浏览器':'Offline browser');
}

export function desktopLabel(desktop: AgentDesktop, zh: boolean) {
  const input = desktop.input_path || (zh?'空白文档':'Blank document');
  return desktopApp(desktop.app,zh)+' · '+input+(desktop.output_path?' → '+desktop.output_path:'');
}

export function desktopAccess(grant: AgentDesktop, zh: boolean) {
  if (grant.app==='BROWSER') return zh?'仅操作网页':'Page controls only';
  return grant.output_path ? (zh?'仅另存指定文件':'Save to the named file only') :
    (zh?'不保存文件':'No file export');
}

export function desktopIssue(grant: AgentDesktop, readOnly: boolean, zh: boolean) {
  const input=grant.input_path || '', output=grant.output_path || '';
  const pathValid=(path: string)=> !/[\\:*?"<>|\p{C}]/u.test(path) &&
    path.split('/').every(part=>part && part===part.trim() && !part.endsWith('.') &&
      !/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i.test(part));
  if (input && (!pathValid(input) || input.length>240)) {
    return zh?'请输入保护目录内的相对路径，子目录用 / 分隔。':'Use a relative path inside the protected folder, separated with /.';
  }
  if (grant.app==='BROWSER' && !/\.html?$/i.test(input)) {
    return zh?'请指定本地的 .html 或 .htm 文件。':'Choose a local .html or .htm file.';
  }
  if (grant.app==='NOTEPAD' && input && !/\.(txt|md)$/i.test(input)) {
    return zh?'记事本只能打开 UTF-8 编码的 .txt 或 .md 文件。':'Notepad accepts UTF-8 .txt or .md files only.';
  }
  if (output && (readOnly || grant.app!=='NOTEPAD' || !pathValid(output) ||
      output.length>120 || output.includes('/') || output.startsWith('.') || !/\.(txt|md)$/i.test(output) ||
      output.toLowerCase()===input.toLowerCase())) {
    return zh?'请填写保护目录下的新文件名，例如 记录.md。不能覆盖已有文件。':
      'Choose a new .txt or .md filename in the protected folder. Existing files cannot be overwritten.';
  }
  return '';
}

export function readDesktop(value: unknown): AgentDesktop | undefined {
  const d=value as AgentDesktop | undefined;
  if (!d || !['NOTEPAD','BROWSER'].includes(d.app) ||
      [d.input_path,d.output_path].some(p=>p!=null && typeof p!=='string')) return;
  return {app:d.app,input_path:d.input_path || null,output_path:d.output_path || null};
}

export function readThread(value: unknown): CodexThread | undefined {
  const thread=value as CodexThread | undefined;
  if (!thread || typeof thread.owned!=='boolean' ||
      !['LOCAL','ARCHIVED','RESTORED','UNAVAILABLE'].includes(thread.archive_state)) return;
  return {owned:thread.owned,archive_state:thread.archive_state,
    title:typeof thread.title==='string' ? thread.title.slice(0,300) : null};
}

export function desktopFailure(code:string|null|undefined,zh:boolean) {
  const messages:Record<string,[string,string]>={
    DESKTOP_PERMISSION_INVALID:['后台软件权限与目录不匹配，请核对文件和读写范围。','Check the app, folder, and write permissions.'],
    DESKTOP_APP_UNAVAILABLE:['当前设备无法启动该后台软件。','This device cannot start the app.'],
    DESKTOP_INPUT_UNAVAILABLE:['无法打开指定文件，请检查路径、格式和保护目录。','Check the input path, format and protected folder.'],
    DESKTOP_OUTPUT_EXISTS:['输出文件已存在，请换一个新文件名。','The output already exists. Choose a new name.'],
    DESKTOP_NOT_USED:['成员没有实际操作已授权的后台软件，请核对执行记录。','The agent did not use the authorized desktop. Check its run.'],
    DESKTOP_EVIDENCE_INVALID:['后台操作记录不完整，无法确认执行结果。','The desktop record is incomplete. The outcome could not be verified.'],
    DESKTOP_OUTPUT_MISSING:['未找到约定的新文件，请检查另存记录。','The requested output was not found. Check the save action.'],
    DESKTOP_OUTPUT_UNAVAILABLE:['无法在授权目录中新建文件，请检查目录和写入权限。','The file could not be created. Check folder access.'],
    EXECUTION_PROVIDER_SESSION_ID_MISMATCH:['实际会话与所选成员不一致，已拦截。请核对会话编号。','The session does not match the selected member. Check the session ID.'],
    EXECUTION_STORE_IDENTITY_CHANGED:['连接的会话库与所选会话库不一致，已拦截。','The connected session library does not match your selection.'],
    SESSION_WORKSPACE_MISMATCH:['会话目录与授权目录不一致，请核对工作位置。','The thread and the authorized folder differ. Check the workspace.'],
    DESKTOP_OUTPUT_CHANGED:['文件与后台桌面另存的版本不一致，请核对改动。','The output differs from the saved desktop version. Check the changes.'],
    DESKTOP_SESSION_RESERVED:['这条对话已绑定专用后台桌面，请返回原成员或新建会话。','This thread is bound to a background desktop. Return to that member or start a new session.'],
    DESKTOP_LIMIT:['正在使用的后台桌面已达上限，请等其他桌面结束。','All background desktops are busy. Wait for one to close.'],
    DESKTOP_ACTION_LIMIT:['本次桌面已达到操作次数上限。','This desktop reached its action limit.'],
    DESKTOP_STOPPED:['本次后台桌面已结束。','This background desktop was stopped.'],
    DESKTOP_TARGET_MISMATCH:['桌面对象已变化，请重新核对本次运行。','The desktop changed. Check this run again.'],
    DESKTOP_NOT_AUTHORIZED:['这次运行没有后台桌面权限。','This run has no desktop grant.'],
    DESKTOP_ACTION_TIMEOUT:['软件没有及时响应，请检查本次运行。','The app timed out. Check the run.'],
    DESKTOP_CONTENT_INVALID:['内容不符合该软件的格式或长度要求。','The content has an unsupported size or format.'],
    DESKTOP_FRAME_INVALID:['暂时无法核验画面，请重新读取。','Could not verify the view. Retry to refresh.'],
    DESKTOP_OPEN_FIRST:['成员尚未打开后台桌面。','The member has not opened the desktop yet.'],
    DESKTOP_CLOSED:['后台桌面已关闭。','The background desktop closed.'],
    DESKTOP_IDLE_TIMEOUT:['桌面长时间未操作，已关闭。','The desktop closed after inactivity.'],
    DESKTOP_SNAPSHOT_EXPIRED:['临时画面已过期。','The temporary view expired.'],
    CODEX_THREAD_NOT_OWNED:['只能管理由 ASG 创建的 Codex 对话。','Only threads created by ASG can be managed.'],
    CODEX_THREAD_CHANGED:['Codex 对话已变化，请刷新后重新核对。','The Codex thread changed. Reload and check again.'],
    CODEX_THREAD_BUSY:['对话仍在使用中，结束执行后再试。','The thread is in use. Retry after the run finishes.'],
    CODEX_THREAD_UNAVAILABLE:['暂时无法读取 Codex 对话，请检查会话库。','Cannot read the Codex thread. Check the session store.'],
    CODEX_ARCHIVE_UNCERTAIN:['无法确认 Codex 是否已更新，请刷新会话并核对源对话。','Could not confirm the Codex change. Reload and check the original thread.'],
    CODEX_ARCHIVE_CONFIRM_REQUIRED:['请重新核对并确认这条 Codex 对话。','Check and confirm this Codex thread again.'],
    CODEX_THREAD_MAINTENANCE_FAILED:['Codex 未确认此次操作，请刷新并核对对话状态。','Codex did not confirm the action. Reload to check the thread.'],
  };
  if (code && Object.prototype.hasOwnProperty.call(messages,code)) return messages[code][zh?0:1];
  if (code?.startsWith('PRIVATE_BROWSER_')) return zh?'离线浏览器未能完成操作，请核对页面和控件。':'Check the offline page and its controls.';
  if (code?.startsWith('PRIVATE_DESKTOP_')) return zh?'私有记事本无法继续操作，请检查运行记录。':'The private editor stopped. Check the run log.';
  return '';
}
