import { createContext, useContext } from 'react';
import { createPortal } from 'react-dom';
import { useI18n } from '../i18n/I18nProvider';

// The empty stage map can preview the actual roster without duplicating the dispatch draft.
export const TeamPreviewSlot = createContext<HTMLDivElement|null>(null);

export default function TeamPreview({lead,workers,rounds}:{lead?:string;workers:string[];rounds:number}) {
  const slot=useContext(TeamPreviewSlot);
  const zh=useI18n().locale==='zh-CN';
  if(!slot)return null;
  return createPortal(<figure className="team-preview">
    <figcaption>{zh?'分工预览':'Team preview'}<span>{zh?'尚未授权 · 最多 '+rounds+' 轮':'Not authorized yet · Round limit '+rounds}</span></figcaption>
    <div className="team-preview-route">
      <div>
        <small>{zh?'带队人拆分任务':'Lead plans'}</small>
        <strong>{lead || (zh?'待选带队人':'Choose lead')}</strong>
      </div>
      <div>
        <small>{zh?'成员执行与交接':'Work & handoff'}</small>
        {workers.length ? workers.map(name=><strong key={name}>{name}</strong>) :
          <strong>{zh?'待选执行者':'Choose workers'}</strong>}
      </div>
      <div>
        <small>{zh?'带队人复核':'Lead reviews'}</small>
        <strong>{zh?'通过后保存成果':'Save on pass'}</strong>
      </div>
    </div>
    <p>{zh ? '每步保存断点。可独立的任务并行执行，有依赖的任务按顺序交接。' :
      'Each step saves a checkpoint. Independent tasks run in parallel. Dependent tasks wait for their inputs.'}</p>
  </figure>,slot);
}
