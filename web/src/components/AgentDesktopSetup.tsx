import { useEffect, useId, useState } from 'react';
import type { AgentDesktop, DesktopCapabilities } from '../api/agentDesktop';
import { desktopApp, desktopFailure, desktopIssue, desktopLabel } from '../api/agentDesktop';
import { executionBase } from '../api/execution';
import type { ApiClient } from '../api/client';
import { useI18n } from '../i18n/I18nProvider';
import './AgentDesktopSetup.css';

type Props = {
  client: ApiClient; workId:string; disabled:boolean; readOnly:boolean; value?:AgentDesktop;
  onChange:(desktop?:AgentDesktop)=>void; onReady:(ready:boolean)=>void;
};

export default function AgentDesktopSetup({client,workId,disabled,readOnly,value,onChange,onReady}:Props) {
  const zh=useI18n().locale==='zh-CN';
  const [open,setOpen]=useState(Boolean(value));
  const [catalog,setCatalog]=useState<DesktopCapabilities | 'failed' | null>(null);
  const [attempt,setAttempt]=useState(0);
  const id=useId();
  const enabled=open || !!value;
  useEffect(()=>{
    if (!enabled) return;
    let live=true;
    setCatalog(null);
    void client.get<DesktopCapabilities>(executionBase(workId)+'/desktop-capabilities').then(result=>{
      if (!Array.isArray(result?.apps) || !Number.isSafeInteger(result.max_screens) ||
          !Number.isSafeInteger(result.max_actions) || result.apps.some(entry =>
            !entry || !['NOTEPAD','BROWSER'].includes(entry.app) || typeof entry.available!=='boolean')) throw Error();
      if (live) setCatalog(result);
    }).catch(()=>{ if (live) setCatalog('failed'); });
    return ()=>{live=false;};
  },[client,workId,enabled,attempt]);
  const allowed=!!catalog && catalog!=='failed' && catalog.apps.some(entry=>entry.available && entry.app===value?.app);
  useEffect(()=>{
    onReady(allowed);
    return ()=>onReady(false);
  },[allowed,onReady]);

  const issue=value && desktopIssue(value,readOnly,zh);
  return <div className="agent-desktop-setup">
    <button type="button" className="agent-desktop-choice" aria-expanded={open} aria-controls={id}
      onClick={()=>setOpen(!open)}>
      <span>{zh?'后台桌面（可选）':'Background desktop (optional)'}</span>
      <small>{value ? desktopApp(value.app,zh) : zh?'不使用':'Off'}</small>
      <span aria-hidden="true">{open?'−':'+'}</span>
    </button>
    {open && <div id={id}>
      {!catalog ? <small role="status">{zh?'正在检测本机软件…':'Checking installed apps…'}</small> :
        catalog==='failed' ? <p role="status">{zh?'暂时无法检测。仍可不使用后台桌面加入。':'Check unavailable. You can still join without a desktop.'}
          <button type="button" disabled={disabled} onClick={()=>setAttempt(n=>n+1)}>{zh?'重新检测':'Retry check'}</button>
        </p> : <>
          <div className="agent-app-options" role="group" aria-label={zh?'后台软件':'Background app'}>
            <button type="button" disabled={disabled} aria-pressed={!value} onClick={()=>onChange()}>{zh?'不使用':'Off'}</button>
            {catalog.apps.map(entry=><button type="button" key={entry.app} aria-pressed={value?.app===entry.app}
              disabled={disabled || !entry.available} onClick={()=>{if (value?.app!==entry.app)onChange({app:entry.app});}}>
              {desktopApp(entry.app,zh)}{!entry.available && (zh?' · 不可用':' · Unavailable')}
            </button>)}
          </div>
          {!catalog.apps.some(entry=>entry.available) && <small>
            {desktopFailure(catalog.apps[0]?.reason_code,zh) || (zh?'本机暂无可用的后台软件。':'No background apps available here.')}
          </small>}
          <small>{zh?'支持本机经典版记事本（Win32）和 64 位 Google Chrome。':'Supports local classic Notepad (Win32) and 64-bit Google Chrome.'}</small>
          {value && allowed && <>
            <label>{value.app==='BROWSER' ? (zh?'本地网页':'Local HTML page') : (zh?'打开文本（可选）':'Open text (optional)')}
              <input type="text" maxLength={240} autoComplete="off" disabled={disabled} required={value.app==='BROWSER'}
                placeholder={value.app==='BROWSER'?'report/index.html':zh?'留空新建空白文档':'Leave blank to start empty'}
                value={value.input_path || ''} onChange={event=>onChange({...value,input_path:event.target.value || undefined})}/>
            </label>
            <small>{value.app==='BROWSER'
              ? (zh?'填写保护目录内的相对路径。可操作单个 HTML 文件的表单和按钮，无法联网或加载外部资源。':
                'Use a relative path in the protected folder. Forms and buttons work within one HTML file, without network or external resources.')
              : (zh?'使用保护目录内的相对路径。仅支持 UTF-8 编码的 .txt 和 .md 文件。':
                'Use a relative path in the protected folder. UTF-8 .txt and .md files only.')}</small>
            {value.app==='NOTEPAD' && (readOnly ?
              <small>{zh?'只读会话不能保存新文件。':'Read-only sessions cannot save files.'}</small> :
              <label>{zh?'另存为（可选）':'Save as (optional)'}
                <input type="text" maxLength={120} autoComplete="off" disabled={disabled}
                  placeholder={zh?'根目录内的新文件名，如 记录.md':'New filename at the root, e.g. notes.md'}
                  value={value.output_path || ''} onChange={event=>onChange({...value,output_path:event.target.value || undefined})}/>
                <small>{zh?'留空不保存。只允许新建，不覆盖已有文件。':'Leave blank to skip saving. Only new files can be created.'}</small>
              </label>)}
          </>}
          <small>{zh?'本机最多同时使用 '+catalog.max_screens+' 个桌面，每次运行最多 '+catalog.max_actions+' 步。':
            'Up to '+catalog.max_screens+' concurrent desktops and '+catalog.max_actions+' actions per run.'}</small>
        </>}
    </div>}
    {value && <div className="agent-desktop-consent">
      {!open && <strong>{desktopLabel(value,zh)}</strong>}
      <p>{zh?'授权后，该成员能在独立桌面操作所选软件，并接收其中的文字和控件信息。画面仅在本机临时查看。':
        'This member can operate the app on a separate desktop and receives its text and control details. The view is temporary and local to this device.'}</p>
      {issue && <p role="alert">{issue}</p>}
      {!allowed && !!catalog && <button type="button" disabled={disabled} onClick={()=>onChange()}>{zh?'取消后台桌面':'Remove desktop access'}</button>}
    </div>}
  </div>;
}
