import { useState } from 'react';
import { Loader2, Search } from 'lucide-react';
import { DOC_TYPE } from './format';
import { KnowledgeDocs } from './KnowledgeDocs';
import type { KnowledgeSearchResponse } from './types';
import { Empty } from './ui';

function Hit({ h, detail }: { h: KnowledgeSearchResponse['hits'][number]; detail: boolean }) {
  const [open, setOpen] = useState(false);
  const score = h.rerank_score ?? h.rrf_score;
  return (
    <li className="hit">
      <div className="hit-head">
        <strong>{h.section_title}</strong>
        <span className="tag subtle">{DOC_TYPE[h.doc_type] ?? h.doc_type}</span>
        {h.module && h.module !== h.section_title && <span className="tag subtle">{h.module}</span>}
        {detail && score != null && <span className="hit-score num muted">相关度 {score.toFixed(3)}</span>}
      </div>
      {h.endpoint_path && (
        <div className="mono muted small">
          {h.http_method} {h.endpoint_path}
        </div>
      )}
      <p className={`prose hit-body${open ? '' : ' clamp-3'}`}>{h.content}</p>
      {h.content.length > 160 && (
        <button type="button" className="link" onClick={() => setOpen((v) => !v)}>
          {open ? '收起' : '展开'}
        </button>
      )}
    </li>
  );
}

export function KnowledgeView({
  canEdit,
  notify,
  onSearch,
}: {
  canEdit: boolean;
  notify: (text: string, tone?: 'ok' | 'danger') => void;
  onSearch: (p: { query: string; rewrite: boolean; dedup: boolean; rerank: boolean }) => Promise<KnowledgeSearchResponse | null>;
}) {
  const [query, setQuery] = useState('');
  const [rewrite, setRewrite] = useState(true);
  const [dedup, setDedup] = useState(true);
  const [rerank, setRerank] = useState(true);
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<KnowledgeSearchResponse | null>(null);
  /** 打开“高级”的人才关心分数和耗时 */
  const [detail, setDetail] = useState(false);

  const run = async () => {
    if (!query.trim()) return;
    setBusy(true);
    try {
      setRes(await onSearch({ query: query.trim(), rewrite, dedup, rerank }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="desk">
      <header className="desk-head">
        <h1>知识库</h1>
      </header>
      <KnowledgeDocs canEdit={canEdit} notify={notify}>
      <section className="section">
      <h2>查一条规则</h2>
      <form
        className="kb-search"
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <div className="kb-input">
          <Search size={16} aria-hidden="true" />
          <label htmlFor="kb-query" className="sr-only">
            搜索需求、接口和历史缺陷
          </label>
          <input
            id="kb-query"
            value={query}
            placeholder="搜索需求、接口和历史缺陷"
            onChange={(e) => setQuery(e.target.value)}
          />
          <button type="submit" className="btn primary" disabled={busy || !query.trim()}>
            {busy && <Loader2 size={14} className="spin" />}
            搜索
          </button>
        </div>
        {/* 检索参数默认都开着，平时不用动，收进“高级”里 */}
        <details className="search-advanced" onToggle={(e) => setDetail(e.currentTarget.open)}>
          <summary>高级</summary>
          <div className="options">
            <label className="check" htmlFor="kb-rewrite">
              <input id="kb-rewrite" type="checkbox" checked={rewrite} onChange={(e) => setRewrite(e.target.checked)} />
              换个说法再搜一遍
            </label>
            <label className="check" htmlFor="kb-dedup">
              <input id="kb-dedup" type="checkbox" checked={dedup} onChange={(e) => setDedup(e.target.checked)} />
              同一章节最多两条
            </label>
            <label className="check" htmlFor="kb-rerank">
              <input id="kb-rerank" type="checkbox" checked={rerank} onChange={(e) => setRerank(e.target.checked)} />
              按相关度重新排序
            </label>
          </div>
        </details>
      </form>

      {res && (
        <>
          {detail && (
            <p className="muted small">
              用时 {Math.round(res.latency_ms)} 毫秒{res.queries_used.length > 1 && `，换了 ${res.queries_used.length} 种说法去搜`}
            </p>
          )}
          {res.hits.length === 0 ? (
            <Empty title="没有找到相关内容" />
          ) : (
            <ol className="hits">
              {res.hits.map((h) => (
                <Hit key={h.chunk_id} h={h} detail={detail} />
              ))}
            </ol>
          )}
        </>
      )}
      </section>
      </KnowledgeDocs>
    </div>
  );
}
