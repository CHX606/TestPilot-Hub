import { useEffect, useState, type ReactNode } from 'react';
import { FileText, Loader2, Upload } from 'lucide-react';
import { hubApi } from './api';

type Kind = 'openapi' | 'prd' | 'defects';
interface Source { filename: string; doc_type: string; chunks: number }
const KINDS: Array<{ id: Kind; label: string; format: string; has: (type: string) => boolean }> = [
  { id: 'prd', label: '需求文档', format: 'Markdown', has: (t) => t !== 'openapi' && t !== 'defect' },
  { id: 'openapi', label: '接口文档', format: 'OpenAPI，YAML 或 JSON', has: (t) => t === 'openapi' },
  { id: 'defects', label: '历史缺陷', format: 'JSON 数组', has: (t) => t === 'defect' },
];

/** 后缀能看出类型的就按后缀，点错了栏也不会导错；JSON 两种都可能，看点的是哪一栏 */
const kindOf = (name: string, picked: Kind): Kind => (/\.(md|markdown|txt)$/i.test(name) ? 'prd' : /\.ya?ml$/i.test(name) ? 'openapi' : picked);

function UploadButton({ label, busy, onPick }: { label: string; busy: boolean; onPick: (f: File) => void }) {
  return (
    <label className="btn" aria-disabled={busy || undefined}>
      {busy ? <Loader2 size={14} className="spin" /> : <Upload size={14} />}上传
      <input type="file" hidden aria-label={`上传${label}`} accept=".yaml,.yml,.json,.md,.markdown,.txt" disabled={busy} onChange={(e) => {
        const f = e.target.files?.[0];
        e.target.value = '';
        if (f) onPick(f);
      }} />
    </label>
  );
}

/** 知识库里的资料，按类型分三栏，缺哪种一眼看得出。已有资料时当场问是加进去还是全换掉，不默认清空。children 有资料时才显示。 */
export function KnowledgeDocs({ canEdit, notify, children }: { canEdit: boolean; notify: (text: string, tone?: 'ok' | 'danger') => void; children?: ReactNode }) {
  const [sources, setSources] = useState<Source[] | null>(null);
  const [asking, setAsking] = useState<{ file: File; kind: Kind } | null>(null);
  const [busy, setBusy] = useState<Kind | ''>('');

  useEffect(() => {
    hubApi.knowledgeSources().then((r) => setSources(r.items), (e: Error) => notify(`读取资料失败：${e.message}`, 'danger'));
  }, [notify]);

  const upload = async ({ file, kind }: { file: File; kind: Kind }, replace: boolean) => {
    setAsking(null);
    setBusy(kind);
    try {
      const res = await hubApi.uploadKnowledge({ kind, filename: file.name, content: await file.text(), replace_existing: replace });
      notify(`已导入 ${res.filename}，拆成 ${res.chunks} 段`);
      setSources((await hubApi.knowledgeSources()).items);
    } catch (e) {
      notify(`导入失败：${(e as Error).message}`, 'danger');
    } finally {
      setBusy('');
    }
  };

  if (!sources) return null;
  const pick = (file: File, picked: Kind) => {
    const next = { file, kind: kindOf(file.name, picked) };
    if (sources.length) setAsking(next);
    else void upload(next, false);
  };
  return (
    <>
      {asking && (
        <div className="upload-ask" role="alertdialog" aria-label="怎么导入">
          <span>要导入 <strong>{asking.file.name}</strong>。原来的 {sources.length} 份资料怎么办？</span>
          <div className="btns">
            <button type="button" className="btn primary" onClick={() => void upload(asking, false)}>保留，加进去</button>
            <button type="button" className="btn danger-text" onClick={() => void upload(asking, true)}>全部清掉，只留这份</button>
            <button type="button" className="btn ghost" onClick={() => setAsking(null)}>取消</button>
          </div>
        </div>
      )}
      <div className="shelves">
        {KINDS.map((k) => {
          const mine = sources.filter((s) => k.has(s.doc_type));
          return (
            <section key={k.id} className="shelf" aria-label={k.label}>
              <header>
                <h2>{k.label} {mine.length > 0 && <span className="count">{mine.length}</span>}</h2>
                {canEdit && <UploadButton label={k.label} busy={busy === k.id} onPick={(f) => pick(f, k.id)} />}
              </header>
              {mine.length === 0 ? <p className="muted">还没有{canEdit && ` · ${k.format}`}</p> : (
                <ul>
                  {mine.map((s) => <li key={`${s.filename}:${s.doc_type}`}><FileText size={15} aria-hidden="true" /><span>{s.filename}</span><span className="muted num">{s.chunks} 段</span></li>)}
                </ul>
              )}
            </section>
          );
        })}
      </div>
      {!canEdit && sources.length === 0 && <p className="muted small">测试负责人可以在这里上传。</p>}
      {sources.length > 0 && children}
    </>
  );
}
