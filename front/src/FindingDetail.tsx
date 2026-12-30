import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, Check, ChevronLeft, ChevronRight, Copy, Link2, ListChecks, ListPlus, RotateCw, Undo2 } from 'lucide-react';
import { bugUrl } from './bugLink';
import { fieldText, gotText, moduleText, mustText, NO_MODULE, SEV, STATUS, ticketText } from './bugText';
import { copyText } from './clipboard';
import { personName, timeAgo } from './format';
import type { OpenFinding } from './FindingBoard';
import { FindingCode } from './FindingCode';
import { BadStep, Rule, Steps, Trust } from './FindingEvidence';
import { huntApi, type Finding, type FindingStatus } from './huntApi';
import { Picker } from './Picker';
import { StatusPill } from './ui';

export interface CardActions {
  busy: boolean;
  people: Record<string, string>;
  onHandle: (f: Finding, status: FindingStatus, note?: string) => void;
  onRecheck: (f: Finding) => void;
  onRegression: (f: Finding, on: boolean) => void;
  onAssign: (f: Finding, owner: string) => void;
  /** 没填代码目录时没有，也就不显示 */
  onLocate?: (f: Finding) => void;
  locating: boolean;
  notify: (text: string, tone?: 'ok' | 'danger') => void;
}

const logText = (x: Finding['log'][number]) => {
  if (x.what === 'owner') return x.to ? `指派给 ${personName(x.to)}` : '取消了指派';
  if (x.what === 'regression') return x.to === 'on' ? '加入了回归' : '移出了回归';
  if (x.what === 'check') return x.to === 'ERROR' ? `复测没跑成：${x.note}` : `复测：${x.to === 'FIXED' ? `修好了${x.note ? `（${x.note}）` : ''}` : `还在，${x.now}`}`;
  return `改成“${STATUS[x.to as FindingStatus]?.label ?? x.to}”${x.note ? `：${x.note}` : ''}`;
};

/** 一处不对一行：查的是什么、应该是多少、实际是多少 */
function Compare({ f }: { f: Finding }) {
  const got = f.status === 'FIXED' ? '修之前' : '实际';
  return (
    <table className="bug-compare">
      <thead><tr><th scope="col">哪里不对</th><th scope="col">应该</th><th scope="col">{got}</th></tr></thead>
      <tbody>
        {f.failed.map((x, i) => (
          <tr key={i}>
            <th scope="row">{x.why || fieldText(x)}{x.why && <span>{fieldText(x)}</span>}</th>
            <td className="want" data-label="应该">{mustText(x)}</td>
            <td className="got" data-label={got}>{gotText(x)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** 顺着看的人心里的问题排：真的假的、错在哪、哪一步。 */
function Facts({ f, base, busy, locating, onLocate, notify }: CardActions & { f: Finding; base: string }) {
  const why = f.status === 'REJECTED' || f.unsure ? f.reason.replace(/^需要人工确认：/, '') : '';
  return (
    <>
      {f.impact && <p className="bug-impact">{f.impact}</p>}
      <Trust f={f} />
      {why && <p className="bug-callout"><strong>{f.status === 'REJECTED' ? '没采纳的理由' : '需要你确认'}</strong>{why}</p>}
      {f.failed.length > 0 && <Compare f={f} />}
      {f.kind === 'web' && (
        <a className="bug-shot" href={huntApi.shotUrl(f.finding_id)} target="_blank" rel="noreferrer">
          <img src={huntApi.shotUrl(f.finding_id)} alt={`问题截图：${f.title}`} loading="lazy" onError={(e) => (e.currentTarget.parentElement!.hidden = true)} />
        </a>
      )}
      <BadStep f={f} base={base} notify={notify} />
      {onLocate && f.trace.length > 0 && <FindingCode f={f} busy={busy} locating={locating} onLocate={onLocate} />}
      {f.trace.length > 1 && (
        <details className="bug-more" open>
          <summary>完整复现步骤（{f.trace.length} 步）</summary>
          <Steps trace={f.trace} bad={f.failed.map((x) => x.step)} base={base} notify={notify} />
        </details>
      )}
      {f.twins.length > 0 && (
        <details className="bug-more">
          <summary>同类还有 {f.twins.length} 条</summary>
          {f.twins.map((t, i) => (
            <div key={i} className="bug-twin"><p>{t.title}</p><p className="muted small">{t.reason}</p><Steps trace={t.trace} bad={t.failed.map((x) => x.step)} base={base} notify={notify} /></div>
          ))}
        </details>
      )}
    </>
  );
}

/** 右边一栏：怎么处理、归谁、凭什么、还牵扯哪些。 */
function Side({ f, siblings, onOpen, ...actions }: CardActions & { f: Finding; siblings: Finding[]; onOpen: OpenFinding }) {
  return (
    <aside className="finding-side">
      <Actions f={f} {...actions} />
      {(f.status === 'OPEN' || f.status === 'CONFIRMED') && <Picker value={f.owner} showLabel label="负责人" disabled={actions.busy} onChange={(v) => actions.onAssign(f, v)} options={[{ value: '', label: '没指派' }, ...Object.entries(actions.people).map(([value, label]) => ({ value, label }))]} />}
      {f.rule && <Rule f={f} />}
      {f.suggestion && <p className="bug-rule"><span className="muted">排查方向</span>{f.suggestion}</p>}
      {siblings.length > 0 && (
        <details className="bug-more">
          <summary>同在 {moduleText(f)} 的还有 {siblings.length} 个没修好</summary>
          <ul className="bug-log">
            {siblings.map((x) => <li key={x.finding_id}><button type="button" className="link" onClick={() => onOpen(x, [f, ...siblings])}>{x.title}</button><span className="sev-tag" data-sev={x.severity}>{SEV[x.severity].label}</span></li>)}
          </ul>
        </details>
      )}
      {f.log.length > 0 && (
        <details className="bug-more" open>
          <summary>处理记录（{f.log.length}）</summary>
          <ul className="bug-log">
            {[...f.log].reverse().map((x, i) => <li key={i}><span>{x.by && `${personName(x.by)} `}{logText(x)}</span><span className="muted">{timeAgo(x.at)}</span></li>)}
          </ul>
        </details>
      )}
    </aside>
  );
}

function IgnoreForm({ f, onDone, onHandle }: { f: Finding; onDone: () => void; onHandle: CardActions['onHandle'] }) {
  const [note, setNote] = useState('');
  return (
    <form className="bug-actions" onSubmit={(e) => { e.preventDefault(); onHandle(f, 'IGNORED', note.trim()); onDone(); }}>
      <label className="sr-only" htmlFor={`ig-${f.finding_id}`}>为什么不算问题</label>
      <input id={`ig-${f.finding_id}`} autoFocus maxLength={500} placeholder="为什么不算问题？以后就不会再报" value={note} onChange={(e) => setNote(e.target.value)} />
      <button type="submit" className="btn primary" disabled={!note.trim()}>确定</button>
      <button type="button" className="btn ghost" onClick={onDone}>取消</button>
    </form>
  );
}

function Actions({ f, busy, onHandle, onRecheck, onRegression, notify }: CardActions & { f: Finding }) {
  const [ignoring, setIgnoring] = useState(false);
  const live = f.status === 'OPEN' || f.status === 'CONFIRMED';
  if (ignoring) return <IgnoreForm f={f} onHandle={onHandle} onDone={() => setIgnoring(false)} />;
  if (f.status === 'REJECTED') return <div className="bug-actions"><button type="button" className="btn" disabled={busy} onClick={() => onHandle(f, 'OPEN')}><Undo2 size={14} />是问题，捡回来</button></div>;
  return (
    <div className="bug-actions">
      {f.status === 'OPEN' && <button type="button" className="btn primary" disabled={busy} onClick={() => onHandle(f, 'CONFIRMED')}><Check size={14} />确认是问题</button>}
      {f.status !== 'OPEN' && f.status !== 'IGNORED' && !f.in_regression && <button type="button" className={`btn${f.status === 'FIXED' ? ' primary' : ''}`} disabled={busy} title="以后每次回归都重放一遍，看有没有复发" onClick={() => onRegression(f, true)}><ListPlus size={14} />加入回归</button>}
      <button type="button" className="btn" disabled={busy} title="用新数据重放一遍，不用 AI，不花钱" onClick={() => onRecheck(f)}><RotateCw size={14} />再测一次</button>
      <button type="button" className="btn" onClick={async () => {
        if (await copyText(ticketText(f))) notify('已复制，可以直接贴到缺陷系统里');
        else notify('浏览器不让复制，请手动选中', 'danger');
      }}><Copy size={14} />复制缺陷单</button>
      {live && <button type="button" className="btn ghost" disabled={busy} onClick={() => setIgnoring(true)}>不算问题</button>}
      {f.in_regression && <button type="button" className="btn ghost" disabled={busy} onClick={() => onRegression(f, false)}>移出回归</button>}
      {!live && <button type="button" className="btn ghost" disabled={busy} onClick={() => onHandle(f, 'OPEN')}>重新打开</button>}
    </div>
  );
}

/** 点开一条后的整页，盖在看板上面：退回时看板还停在原来的位置。方向键能一条接一条地看。 */
export function FindingPage({ f, at, total, base, siblings, onOpen, onClose, onStep, ...actions }: CardActions & { f: Finding; at: number; total: number; base: string; siblings: Finding[]; onOpen: OpenFinding; onClose: () => void; onStep: (by: 1 | -1) => void }) {
  const box = useRef<HTMLElement | null>(null);
  useEffect(() => {
    box.current?.focus();
    if (box.current) box.current.scrollTop = 0;
  }, [f.finding_id]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).closest('input, textarea, [role="menu"]')) return;
      if (e.key === 'Escape') onClose();
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') onStep(e.key === 'ArrowRight' ? 1 : -1);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, onStep]);
  return (
    <section className="bug-page" role="dialog" aria-modal="true" aria-label={f.title} tabIndex={-1} ref={box}>
      <header>
        <button type="button" className="btn ghost" title="返回（Esc）" onClick={onClose}><ArrowLeft size={16} />返回</button>
        <span className="finding-id mono">{f.finding_id}</span>
        <span className="finding-tools">
          <button type="button" className="icon-btn" title="复制这条的链接" aria-label="复制链接" onClick={async () => ((await copyText(bugUrl(f.finding_id))) ? actions.notify('链接已复制，同事打开就是这一条') : actions.notify('浏览器不让复制，请从地址栏复制', 'danger'))}><Link2 size={16} /></button>
          {total > 1 && <span className="finding-at num">{at + 1} / {total}</span>}
          <button type="button" className="icon-btn" title="上一条（←）" aria-label="上一条" disabled={at <= 0} onClick={() => onStep(-1)}><ChevronLeft size={16} /></button>
          <button type="button" className="icon-btn" title="下一条（→）" aria-label="下一条" disabled={at >= total - 1} onClick={() => onStep(1)}><ChevronRight size={16} /></button>
        </span>
      </header>
      <div className="finding-body" key={f.finding_id}>
        <div className="finding-main">
          <div className="finding-meta">
            <span className="sev-tag" data-sev={f.severity}>{SEV[f.severity].label}</span>
            <StatusPill status={f.status} map={STATUS} />
            {!NO_MODULE.includes(f.module) && <span>{moduleText(f)}</span>}
            {f.in_regression && <span className="in-regression"><ListChecks size={14} />已加入回归</span>}
          </div>
          <h2>{f.title}</h2>
          <Facts f={f} base={base} {...actions} />
        </div>
        <Side f={f} siblings={siblings} onOpen={onOpen} {...actions} />
      </div>
    </section>
  );
}
