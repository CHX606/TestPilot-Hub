import { useState } from 'react';
import { Plus } from 'lucide-react';
import { NOTE_STATUS, personName, timeAgo } from './format';
import type { ExperienceNote } from './types';
import { Empty, StatusPill } from './ui';

type Filter = 'all' | 'PENDING_REVIEW' | 'PUBLISHED' | 'DRAFT' | 'FROZEN';
const FILTERS: Array<{ id: Filter; label: string }> = [
  { id: 'all', label: '全部' },
  ...(['PENDING_REVIEW', 'PUBLISHED', 'DRAFT', 'FROZEN'] as const).map((id) => ({ id, label: NOTE_STATUS[id].label })),
];
/** 等人处理的排前面，没采纳的垫底 */
const ORDER = FILTERS.map((f) => f.id as string);

export function TeamView({
  notes,
  viewerId,
  canReview,
  soleLead = false,
  busy,
  onReview,
  onCreate,
}: {
  notes: ExperienceNote[];
  viewerId: string;
  canReview: boolean;
  soleLead?: boolean;
  busy: string | null;
  onReview: (n: ExperienceNote, action: 'approve' | 'freeze') => void;
  onCreate: (p: { title: string; content: string; module: string; version: string; share: boolean; everywhere: boolean }) => Promise<boolean>;
}) {
  const [adding, setAdding] = useState(false);
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [module, setModule] = useState('');
  const [version, setVersion] = useState('');
  const [share, setShare] = useState(true);
  const [everywhere, setEverywhere] = useState(false);

  const [filter, setFilter] = useState<Filter>('all');
  const count = (id: Filter) => (id === 'all' ? notes.length : notes.filter((n) => n.status === id).length);
  const shown = notes.filter((n) => filter === 'all' || n.status === filter).sort((a, b) => ORDER.indexOf(a.status) - ORDER.indexOf(b.status));

  const card = (n: ExperienceNote) => (
    <li key={n.note_id} className={`memory${n.status === 'FROZEN' ? ' dim' : ''}`}>
      <div className="memory-main">
        <div className="memory-title">
          <strong>{n.title}</strong>
          {n.module && n.module !== 'general' && <span className="tag">{n.module}</span>}
          <span className="tag subtle">{n.applicable_version}</span>
          {n.tenant_id === '*' && <span className="tag subtle">所有系统</span>}
        </div>
        <p className="prose">{n.content}</p>
        <div className="memory-meta muted">
          <StatusPill status={n.status} map={NOTE_STATUS} />
          {personName(n.owner_id)} · {timeAgo(n.updated_at)}
        </div>
      </div>
      {n.status === 'PENDING_REVIEW' && canReview && (
        <div className="memory-actions">
          <button
            type="button"
            className="btn primary"
            disabled={(n.owner_id === viewerId && !soleLead) || Boolean(busy)}
            title={n.owner_id === viewerId && !soleLead ? '不能发布自己提交的经验，需要另一位测试负责人审核' : undefined}
            onClick={() => onReview(n, 'approve')}
          >
            发布
          </button>
          <button type="button" className="btn ghost" disabled={Boolean(busy)} onClick={() => onReview(n, 'freeze')}>不采纳</button>
        </div>
      )}
    </li>
  );

  return (
    <div className="desk">
      <header className="desk-head">
        <h1>团队经验</h1>
        <button type="button" className="btn primary" onClick={() => setAdding((v) => !v)}>
          <Plus size={14} />
          记一条经验
        </button>
      </header>

      {adding && (
        <form
          className="memory-form"
          onSubmit={async (e) => {
            e.preventDefault();
            if (await onCreate({ title: title.trim(), content: content.trim(), module: module.trim(), version: version.trim(), share, everywhere })) {
              setTitle('');
              setContent('');
              setAdding(false);
            }
          }}
        >
          <div className="field-row">
            <div className="field grow">
              <label htmlFor="note-title">标题</label>
              <input
                id="note-title"
                required
                minLength={2}
                value={title}
                placeholder="导入接口要同时验证 Idempotency-Key 重放"
                onChange={(e) => setTitle(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="note-module">模块</label>
              <input id="note-module" placeholder="可以不填" value={module} onChange={(e) => setModule(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="note-version">适用版本</label>
              <input id="note-version" placeholder="可以不填" value={version} onChange={(e) => setVersion(e.target.value)} />
            </div>
          </div>
          <div className="field">
            <label htmlFor="note-content">内容</label>
            <textarea
              id="note-content"
              required
              minLength={4}
              rows={3}
              value={content}
              placeholder="同一个 Key 连续提交两次，第二次必须返回相同的 imported_rows 且不重复入库。"
              onChange={(e) => setContent(e.target.value)}
            />
          </div>
          <div className="form-actions">
            <label className="check" htmlFor="note-everywhere">
              <input id="note-everywhere" type="checkbox" checked={everywhere} onChange={(e) => setEverywhere(e.target.checked)} />
              所有系统都适用
            </label>
            <label className="check" htmlFor="note-share">
              <input id="note-share" type="checkbox" checked={share} onChange={(e) => setShare(e.target.checked)} />
              分享给团队（需审核）
            </label>
            <button type="button" className="btn ghost" onClick={() => setAdding(false)}>
              取消
            </button>
            <button type="submit" className="btn primary" disabled={busy === 'note'}>
              保存
            </button>
          </div>
        </form>
      )}

      {notes.length > 0 && (
        <div className="board-filter"><div className="seg" role="radiogroup" aria-label="按状态筛选">
          {FILTERS.filter((f) => f.id === 'all' || count(f.id) > 0).map((f) => (
            <button key={f.id} type="button" role="radio" aria-checked={filter === f.id} onClick={() => setFilter(f.id)}>{f.label} <span>{count(f.id)}</span></button>
          ))}
        </div></div>
      )}
      {shown.length > 0 ? <ul className="memories">{shown.map(card)}</ul> : notes.length === 0 ? (
        <Empty title="还没有经验">测试时踩过的坑、容易漏的点，记下来大家都能用上。</Empty>
      ) : <Empty title="这一类现在没有了" />}
    </div>
  );
}
