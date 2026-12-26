import type { TeamFileRule, TeamInstruction } from '../api/team';
import type { WorkSession } from '../api/execution';
import { useI18n } from '../i18n/I18nProvider';
import './TeamRequirements.css';

type Writer = Pick<WorkSession,'id'> & {name:string; output?:string|null};
const matches=(writer:Writer, path:string)=>!writer.output || writer.output===path;
type Props = {
  draft: TeamInstruction;
  writers: Writer[];
  disabled: boolean;
  change: (changes: Partial<TeamInstruction>) => void;
};

export function defaults(brief: TeamInstruction) {
  return {
    runs: brief.max_runs ?? 12 * brief.max_rounds,
    parallel: Math.max(1, Math.min(brief.max_parallel ?? 4, brief.session_ids.length)),
  };
}

export function fileIssue(files: TeamFileRule[], writers: Writer[], zh: boolean): string {
  if (!files.length) return '';
  if (files.length>12) return zh ? '最多检查 12 个文件。请移除其余文件。' : 'Remove files to keep at most 12 checks.';
  if (!writers.length) return zh ? '检查交付文件需要至少一个可写的 Codex 成员。' : 'Checking files needs a Codex member with write access.';
  if (files.some(f=>f.session_id && !writers.some(w=>w.id===f.session_id)))
    return zh ? '有文件的执行者未被选中。请重新指定。' : 'Select a current writer for each file.';
  if (files.some(f=>f.path.length>240 || /[\\:*?"<>|\p{C}]/u.test(f.path) || f.path.split('/').some(part=>
      !part || part!==part.trim() || part.endsWith('.') || /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i.test(part))))
    return zh ? '请填相对路径，例如 report/index.html。不要使用绝对路径或 ..。' :
      'Use a relative file path such as report/index.html. Do not use absolute paths or .. segments.';
  if (new Set(files.map(f=>f.path.toLowerCase())).size !== files.length)
    return zh ? '检查项里有重名文件。' : 'Remove duplicate file names.';
  if (files.some(f=>!writers.some(w=>(!f.session_id || f.session_id===w.id) && matches(w,f.path))))
    return zh ? '记事本只能交付已授权的文件名。请核对路径或另选执行者。' :
      'Notepad can export only its authorized filename. Check the path or choose another writer.';
  if (files.some(f=>f.contains && !f.contains.trim()))
    return zh ? '请填入要检查的正文片段，或将其留空。' : 'Enter the required text or leave it blank.';
  return '';
}

export default function TeamRequirements({draft, writers, disabled, change}: Props) {
  const zh = useI18n().locale==='zh-CN';
  const files = draft.files ?? [];
  const { runs, parallel } = defaults(draft);
  const error = fileIssue(files, writers, zh);
  function update(index:number, patch: Partial<TeamFileRule>) {
    change({files: files.map((f,i)=>i===index ? {...f,...patch} : f)});
  }
  return <div className="team-conditions">
    <details open={draft.files!==undefined || undefined}>
      <summary>{zh ? '交付文件' : 'Deliverable files'} <small>{draft.files===undefined ?
        (zh ? '自动识别' : 'Detect automatically') :
        files.length ? (zh ? files.length+' 个检查项' : files.length+' checks') :
        (zh ? '仅复核文字' : 'Text review only')}</small></summary>
      <p>{zh ? '在选定成员的目录版本中检查新建或修改的非空文件。核对授权前会显示识别到的文件名。' :
        'Check selected folders for new or updated non-empty files. Detected names are shown before authorization.'}</p>
      {writers.filter(w=>w.output).map(w=><small key={w.id}>{w.name} · {zh?'只可另存为 ':'Can export only '}<bdi>{w.output}</bdi></small>)}
      {files.map((f,i)=><fieldset key={i} disabled={disabled} className="team-expected">
        <legend>{zh ? '文件 '+(i+1) : 'File '+(i+1)}</legend>
        <label>{zh ? '文件路径' : 'Relative path'}
          <input value={f.path} maxLength={240} placeholder="report/index.html" autoComplete="off"
            onChange={e=>update(i,{path:e.target.value})}/></label>
        <label>{zh ? '在哪个成员的目录检查' : 'Check in'}
          <select value={f.session_id ?? ''} onChange={e=>update(i,{session_id:e.target.value||undefined})}>
            <option value="">{zh ? '任意已选的可写目录' : 'Any selected writable folder'}</option>
            {f.session_id && !writers.some(w=>w.id===f.session_id && matches(w,f.path)) &&
              <option disabled value={f.session_id}>{zh?'请重新指定':'Choose again'}</option>}
            {writers.filter(w=>matches(w,f.path)).map(w=><option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
        </label>
        <label>{zh ? '正文必须包含（可选）' : 'Required text (optional)'}
          <input value={f.contains||''} autoComplete="off" maxLength={256} placeholder={zh ? '仅 UTF-8 文本' : 'UTF-8 files only'}
            onChange={e=>update(i,{contains:e.target.value || undefined})}/></label>
        <button type="button" aria-label={(zh?'移除文件 ':'Remove file ')+(i+1)}
          onClick={()=>change({files:files.filter((_,index)=>index!==i)})}>{zh?'移除':'Remove'}</button>
      </fieldset>)}
      <div className="team-actions">
        {files.length<12 && <button type="button" disabled={disabled} onClick={()=>change({files:[...files,{path:''}]})}>
          {zh ? '添加文件检查' : 'Add file check'}
        </button>}
        {draft.files===undefined ? <button type="button" disabled={disabled}
          onClick={()=>change({files:[]})}>{zh ? '仅复核文字' : 'Text review only'}</button> :
          <button type="button" disabled={disabled} onClick={()=>change({files:undefined})}>
            {zh ? '恢复自动识别' : 'Reset to automatic'}</button>}
      </div>
    </details>
    {error && <p role="alert">{error}</p>}
    <details className="team-limits">
      <summary>{zh ? '运行限制' : 'Run limits'}
        <small>{draft.session_ids.length<2 ? (zh?'最多 '+runs+' 次 · 自动并行':runs+' runs · Auto parallelism') :
          zh ? '最多 '+runs+' 次 · 并行 '+parallel+' 项' : runs+' runs · '+parallel+' in parallel'}</small>
      </summary>
      <div className="team-budget-inputs">
        <label>{zh?'总运行上限':'Total run limit'}
          <select disabled={disabled} value={draft.max_runs || ''} onChange={e=>change({max_runs:Number(e.target.value)||undefined})}>
            <option value="">{zh?'自动 · '+(12*draft.max_rounds):'Auto · '+(12*draft.max_rounds)}</option>
            {Array.from({length:94},(_,i)=><option key={i} value={i+3}>{i+3}</option>)}
          </select>
        </label>
        <label>{zh?'并行上限':'Parallel limit'}
          <select disabled={disabled || draft.session_ids.length<2} value={draft.max_parallel || ''}
            onChange={e=>change({max_parallel:Number(e.target.value)||undefined})}>
            <option value="">{zh?'自动':'Auto'}</option>
            {Array.from({length:draft.session_ids.length},(_,i)=><option key={i} value={i+1}>{i+1}</option>)}
          </select>
        </label>
      </div>
      <p>{zh ? '分工、执行、复核和返工都计入总次数。达到上限后停止派工。实际费用由模型服务决定。共享目录的任务依次执行。' :
        'Planning, execution, review and revisions all count. Dispatch stops at the limit. Actual charges depend on the provider. Shared folders run sequentially.'}</p>
    </details>
  </div>;
}
