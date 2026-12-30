import { FileCode2, Loader2 } from 'lucide-react';
import type { CodePlace, Finding } from './huntApi';

function Snippet({ p }: { p: CodePlace }) {
  return (
    <div className="code-place">
      <div className="code-file"><FileCode2 size={14} aria-hidden="true" /><code>{p.file}:{p.line}</code></div>
      <pre>
        {p.code.split('\n').map((row, i) => (
          <span key={i} data-hit={p.from + i === p.line || undefined}><i>{p.from + i}</i>{row || ' '}{'\n'}</span>
        ))}
      </pre>
      {p.why && <p className="muted small">{p.why}</p>}
    </div>
  );
}

/** 这个问题是哪段代码造成的。只帮忙定位，算不算 bug 还是看文档。 */
export function FindingCode({ f, busy, locating, onLocate }: { f: Finding; busy: boolean; locating: boolean; onLocate: (f: Finding) => void }) {
  const button = (text: string) => (
    <button type="button" className={f.code ? 'link' : 'btn'} disabled={busy} title="会把相关的代码片段发给你配置的大模型" onClick={() => onLocate(f)}>
      {locating && <Loader2 size={14} className="spin" />}{locating ? '正在看代码，大约一分钟' : text}
    </button>
  );
  if (!f.code) return <div className="bug-code">{button('找找是哪段代码造成的')}</div>;
  return (
    <section className="bug-code">
      <h3>{f.code.sure ? '是这段代码造成的' : '可能和这段代码有关，还没完全确认'} {button('再找一次')}</h3>
      {f.code.cause && <p>{f.code.cause}</p>}
      {f.code.places.map((p) => <Snippet key={`${p.file}:${p.line}`} p={p} />)}
      {f.code.fix && <p><span className="muted">建议怎么改　</span>{f.code.fix}</p>}
    </section>
  );
}
