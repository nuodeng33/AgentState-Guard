import { useEffect, useId, useRef, useState } from 'react';
import type { ApiClient } from '../api/client';
import { executionBase } from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import './TeamFilePreview.css';

type CheckedFile = {
  path: string; state: string; run_id: string | null; version_id: string | null; sha256: string | null;
};
type Props = { client: ApiClient; workId: string; teamId: string; check: CheckedFile };
type Snapshot = CheckedFile & {
  text: string | null; html: string | null; bytes: number; reason_code?: string;
};
type View = 'source' | 'wide' | 'phone';

// srcdoc inherits the host CSP. Tauri assigns a per-page nonce to the style
// in index.html. Only apply it to the style tags emitted by Core's allowlist.
function snapshotDocument(html: string) {
  const nonce = document.getElementById('asg-preview-style')?.nonce;
  return nonce && /^[0-9a-zA-Z+/_=-]{1,128}$/.test(nonce)
    ? html.replace(/<style>/g, '<style nonce="' + nonce + '">')
    : html;
}

export default function TeamFilePreview({client, workId, teamId, check}: Props) {
  const zh = useI18n().locale === 'zh-CN';
  const [opened, setOpened] = useState<string | null>(null);
  const key = JSON.stringify([workId, teamId, check.path, check.run_id, check.version_id, check.sha256]);
  if (check.state !== 'PASSED' || !check.run_id || !check.version_id || !check.sha256) return null;
  return <>
    <button type="button" className="team-preview-file" aria-haspopup="dialog"
      aria-label={(zh ? '查看已核验文件 ' : 'View checked file ') + check.path}
      onClick={() => setOpened(key)}>{zh ? '查看文件' : 'View file'}</button>
    {opened === key && <SnapshotReader key={key} client={client} workId={workId} teamId={teamId}
      check={check} close={() => setOpened(null)}/>}
  </>;
}

function SnapshotReader({client, workId, teamId, check, close}: Props & {close: () => void}) {
  const zh = useI18n().locale === 'zh-CN';
  const ref = useRef<HTMLDialogElement>(null);
  const heading = useId();
  const [file, setFile] = useState<Snapshot | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const [view, setView] = useState<View>('source');
  const {path, version_id: version, run_id: run, sha256: hash} = check;
  useEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  useEffect(() => {
    let active = true;
    setFailed(false);
    const query = new URLSearchParams({path, version_id: version!, run_id: run!});
    const url = executionBase(workId) + '/team/' + encodeURIComponent(teamId) + '/file?' + query;
    client.get<Snapshot>(url).then(value => {
      if (!active) return;
      if (value?.state !== 'PASSED' || value.path !== path || value.sha256 !== hash ||
          value.version_id !== version || value.run_id !== run ||
          (value.text !== null && typeof value.text !== 'string') ||
          (value.html !== null && typeof value.html !== 'string')) throw new Error('File changed');
      setFile(value.html ? {...value, html: snapshotDocument(value.html)} : value);
      setView(value.html ? 'wide' : 'source');
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [client, workId, teamId, path, version, run, hash, retry]);
  const options = [['wide', zh ? '桌面' : 'Desktop'], ['phone', zh ? '手机' : 'Phone'],
    ['source', zh ? '原文' : 'Source']] as const;
  return <dialog className="team-snapshot" ref={ref} aria-labelledby={heading}
    onCancel={ev => { ev.preventDefault(); close(); }} onKeyDown={ev => ev.stopPropagation()}>
    <div className="team-snapshot-layout">
      <div className="team-snapshot-title">
        <div><small>{zh ? '交付文件 · 已保存版本' : 'Delivered file · Saved version'}</small>
          <h2 id={heading}>{path}</h2></div>
        <button type="button" autoFocus onClick={close}>{zh ? '关闭' : 'Close'}</button>
      </div>
      {file?.html && <div role="group" aria-label={zh ? '预览尺寸' : 'Preview size'} className="team-snapshot-controls">
        {options.map(([mode,label]) => <button type="button" key={mode} aria-pressed={view===mode}
          onClick={()=>setView(mode)}>{label}</button>)}
        <span>{zh ? '静态预览，脚本与外部资源已停用' : 'Static preview · Scripts and external resources blocked'}</span>
      </div>}
      <div className="team-snapshot-body">
        {failed ? <div role="alert">{zh ? '无法核实这份文件，未打开预览。' : 'The file could not be verified.'}
          <button type="button" onClick={()=>setRetry(i=>i+1)}>{zh ? '重新读取' : 'Retry'}</button></div>
          : !file ? <p role="status">{zh ? '正在读取保存的版本…' : 'Reading the saved version…'}</p>
          : file.text === null ? <p>{zh ? '已核验文件，当前仅预览 512 KiB 以内的 UTF-8 文本。' :
            'File checked. Preview supports UTF-8 text up to 512 KiB.'}</p>
          : file.html && view !== 'source' ?
            <iframe sandbox="" referrerPolicy="no-referrer" title={(zh ? '受限预览 ' : 'Isolated preview ') + path}
              className={view === 'phone' ? 'team-snapshot-phone' : undefined} srcDoc={file.html}/>
            : <pre tabIndex={0}>{file.text}</pre>}
      </div>
      <div className="team-snapshot-details">
        {file && <span>{file.bytes.toLocaleString(zh?'zh-CN':'en-US')} {zh ? '字节' : 'bytes'}</span>}
        <code title={hash!}>SHA-256 {hash}</code>
      </div>
    </div>
  </dialog>;
}
