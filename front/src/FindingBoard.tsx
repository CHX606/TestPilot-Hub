import { useMemo, useState } from 'react';
import type { Severity, Finding, FindingStatus } from './huntApi';
import { moduleText, SEV } from './bugText';
import type { CardActions } from './FindingDetail';
import { personName } from './format';
import { Picker } from './Picker';
import { Avatar } from './ui';

type Only = 'all' | Severity | 'unsure' | 'mine' | 'new';
/** 打开一条时把同一列一起交出去，详情里才能一条接一条地翻 */
export type OpenFinding = (f: Finding, among: Finding[]) => void;
const asks = (f: Finding) => f.unsure && f.status === 'OPEN';
const FIRST = 8; // 一列先放这么多，免得几十条把下面的内容全挤没
const COLUMNS: Array<{ id: FindingStatus; label: string; empty: string; drop: string }> = [
  { id: 'OPEN', label: '待确认', empty: '没有等你看的问题', drop: '放回待确认' },
  { id: 'CONFIRMED', label: '等修复', empty: '确认过的问题会到这里', drop: '确认是问题' },
  { id: 'FIXED', label: '已修好', empty: '复测通过后自动到这里', drop: '复测一次，真的修好了才会留下' },
];

/** 缺陷看板：三列就是一个问题的一生。拖到“已修好”不是改个状态，而是当场复测。 */
export function FindingBoard({ items, me, lastHunt, actions, openId, onOpen }: { items: Finding[]; me: string; lastHunt: string; actions: CardActions; openId: string; onOpen: OpenFinding }) {
  const [only, setOnly] = useState<Only>('all');
  const [module, setModule] = useState('');
  const [drag, setDrag] = useState<Finding | null>(null);
  const [over, setOver] = useState('');
  const [full, setFull] = useState<FindingStatus[]>([]);
  const fits = (f: Finding, by: Only) => by === 'all' || (by === 'unsure' ? f.unsure && f.status === 'OPEN' : by === 'mine' ? f.owner === me : by === 'new' ? f.hunt_id === lastHunt : f.severity === by);
  const tabs = ([['all', '全部'], ['critical', SEV.critical.label], ['major', SEV.major.label], ['minor', SEV.minor.label], ['unsure', '需要确认'], ['mine', '指派给我'], ['new', '上次新发现']] as Array<[Only, string]>)
    .map(([id, label]) => ({ id, label, n: items.filter((f) => fits(f, id)).length }))
    .filter((t) => t.id === only || t.id === 'all' || (t.n && (t.id !== 'new' || t.n < items.length)));
  const modules = useMemo(() => [...new Set(items.map(moduleText))].sort(), [items]);
  const picked = modules.includes(module) ? module : '';
  const shown = items.filter((f) => fits(f, only) && (!picked || moduleText(f) === picked));
  const drop = (to: FindingStatus) => {
    if (drag && drag.status !== to && !actions.busy) (to === 'FIXED' ? actions.onRecheck(drag) : actions.onHandle(drag, to));
    setDrag(null);
    setOver('');
  };
  return (
    <>
      <div className="board-filter">
        <div className="seg" role="radiogroup" aria-label="只看">
          {tabs.map((t) => <button key={t.id} type="button" role="radio" aria-checked={only === t.id} onClick={() => setOnly(t.id)}>{t.label} <span>{t.n}</span></button>)}
        </div>
        {modules.length > 1 && <Picker value={picked} label="功能模块" onChange={setModule} options={[{ value: '', label: '全部模块' }, ...modules.map((m) => ({ value: m, label: m }))]} />}
      </div>
      <div className="board">
        {COLUMNS.map((c) => {
          const own = shown.filter((f) => f.status === c.id);
          const cards = full.includes(c.id) ? own : own.slice(0, FIRST);
          return (
            <section key={c.id} aria-label={c.label} data-col={c.id} data-over={over === c.id || undefined}
              onDragOver={(e) => { e.preventDefault(); setOver(c.id); }} onDragLeave={() => setOver('')} onDrop={(e) => { e.preventDefault(); drop(c.id); }}>
              <h3>{c.label} <span className="num">{own.length}</span></h3>
              {drag && drag.status !== c.id && <p className="board-hint">{c.drop}</p>}
              {/* 拖动刚开始就改页面，浏览器会当场取消这次拖动，所以等一拍再显示提示 */}
              {cards.map((f) => (
                <button key={f.finding_id} type="button" className="slip" data-bug={f.finding_id} draggable aria-pressed={openId === f.finding_id}
                  onDragStart={(e) => { e.dataTransfer.setData('text/plain', f.finding_id); window.setTimeout(() => setDrag(f)); }} onDragEnd={() => { setDrag(null); setOver(''); }} onClick={() => onOpen(f, own)}>
                  <span className="slip-title">{f.severity === 'critical' && <span className="sev-tag" data-sev="critical">{SEV.critical.label}</span>}{f.title}</span>
                  {f.impact && <span className="slip-impact">{f.impact}</span>}
                  {(asks(f) || f.twins.length > 0) && (
                    <span className="slip-foot">
                      {asks(f) && <span className="ask">需要人工确认</span>}
                      {f.twins.length > 0 && <span>同类 {f.twins.length + 1} 条</span>}
                    </span>
                  )}
                  {f.owner && <span className="slip-owner" title={personName(f.owner)}><Avatar name={personName(f.owner)} size={22} /><span className="sr-only">{personName(f.owner)}</span></span>}
                </button>
              ))}
              {own.length > FIRST && <button type="button" className="board-more" onClick={() => setFull((x) => (x.includes(c.id) ? x.filter((y) => y !== c.id) : [...x, c.id]))}>{full.includes(c.id) ? '收起' : `还有 ${own.length - FIRST} 个`}</button>}
              {!own.length && !drag && <p className="board-empty">{items.some((f) => f.status === c.id) ? '这个条件下没有' : c.empty}</p>}
            </section>
          );
        })}
      </div>
    </>
  );
}
