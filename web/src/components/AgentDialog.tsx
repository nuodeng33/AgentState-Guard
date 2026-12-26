import { useEffect, useId, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { useI18n } from '../i18n/I18nProvider';
import './AgentDialog.css';

export default function AgentDialog({title,kind,onClose,children}:{
  title:string; kind:'archive'|'screen'; onClose:()=>void; children:ReactNode;
}) {
  const zh=useI18n().locale==='zh-CN';
  const heading=useId();
  const dialog=useRef<HTMLDialogElement>(null);
  useEffect(()=>{
    const el=dialog.current!;
    if (el.showModal) el.showModal();
    else el.open=true;
    return ()=>{ if(el.open)el.close?.(); };
  },[]);
  return createPortal(<dialog className="agent-dialog" data-kind={kind} ref={dialog} aria-labelledby={heading}
    onKeyDown={e=>e.stopPropagation()} onCancel={e=>{e.preventDefault();onClose();}}>
    <header><h2 id={heading}>{title}</h2>
      <button type="button" autoFocus aria-label={zh?'关闭':'Close'} onClick={onClose}>×</button>
    </header>
    {children}
  </dialog>,document.body);
}
