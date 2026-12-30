import { useEffect, useMemo, useState } from 'react';
import { ChevronRight, Loader2, Plus, Search } from 'lucide-react';
import {
  DIMENSION,
  DOC_TYPE,
  SUITE_STATUS,
  personName,
  timeAgo,
} from './format';
import { TYPE_LABEL } from './SuiteHead';
import type { TestSuite } from './types';
import { Empty, StatusPill } from './ui';

type Filter = 'all' | 'review' | 'live' | 'other';
const FILTERS: Array<{ id: Filter; label: string; match: (s: TestSuite) => boolean }> = [
  { id: 'all', label: '全部', match: () => true },
  { id: 'review', label: '待评审', match: (s) => s.status === 'PENDING_REVIEW' },
  { id: 'live', label: '已启用', match: (s) => s.status === 'APPROVED' },
  { id: 'other', label: '其他', match: (s) => !['PENDING_REVIEW', 'APPROVED'].includes(s.status) },
];

export function Collapsible({ title, count, children }: { title: string; count?: number; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <section className="block">
      <button type="button" className="block-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <ChevronRight size={14} className={`chev${open ? ' open' : ''}`} />
        {title}
        {count != null && <span className="count">{count}</span>}
      </button>
      {open && <div className="block-body">{children}</div>}
    </section>
  );
}

function CaseRow({ c, index, onOpenBug }: { c: TestSuite['cases'][number]; index: number; onOpenBug?: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <li className={`case${open ? ' open' : ''}`}>
      <button type="button" className="case-head" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <span className="case-no num">{index + 1}</span>
        <span className="case-title">{c.title}</span>
        <span className="tag">{DIMENSION[c.dimension] ?? c.dimension}</span>
      </button>
      {open && (
        <div className="case-body">
          {c.endpoint && <div className="mono muted">{c.endpoint}</div>}
          {c.preconditions && (
            <p className="prose">
              <span className="label">前置条件</span>
              {c.preconditions}
            </p>
          )}
          {c.steps.length > 0 && (
            <ol className="case-steps">
              {c.steps.map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ol>
          )}
          <p className="prose">
            <span className="label">预期</span>
            {c.expected_result}
          </p>
          {onOpenBug && <button type="button" className="link" onClick={() => onOpenBug(c.case_id)}>打开这个 bug</button>}
        </div>
      )}
    </li>
  );
}

export function SuiteList({ suites, custom, onSelect, onNew }: { suites: TestSuite[]; custom: boolean; onSelect: (id: string) => void; onNew: () => void }) {
  const [filter, setFilter] = useState<Filter>('all');
  const [q, setQ] = useState('');
  const shown = useMemo(() => {
    const f = FILTERS.find((x) => x.id === filter)!;
    const qq = q.trim().toLowerCase();
    return suites
      .filter(f.match)
      .filter((s) => !qq || s.title.toLowerCase().includes(qq))
      .sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  }, [suites, filter, q]);

  return (
    <div className="desk">
      <header className="desk-head">
        <h1>测试套件</h1>
        <div className="btns"><button type="button" className="btn primary" data-guide="suite-new" onClick={onNew}><Plus size={15} />生成新套件</button></div>
      </header>
      {suites.length > 0 && (
        <div className="board-filter">
          <div className="seg" role="radiogroup" aria-label="按状态筛选">
            {FILTERS.map((f) => (
              <button key={f.id} type="button" role="radio" aria-checked={filter === f.id} onClick={() => setFilter(f.id)}>
                {f.label} <span>{suites.filter(f.match).length}</span>
              </button>
            ))}
          </div>
          <div className="search">
            <Search size={14} aria-hidden="true" />
            <label htmlFor="suite-search" className="sr-only">搜索套件</label>
            <input id="suite-search" type="search" placeholder="搜索" value={q} onChange={(e) => setQ(e.target.value)} />
          </div>
        </div>
      )}
      <ul className="ledger">
        {shown.map((s) => (
          <li key={s.suite_id}>
            <button type="button" onClick={() => onSelect(s.suite_id)}>
              <span className="ledger-title">{s.title}</span>
              <StatusPill status={s.status} map={SUITE_STATUS} />
              <span className="muted">{TYPE_LABEL[s.target_type]}</span>
              <span className="muted">{personName(s.creator_id)}</span>
              <span className="muted">{timeAgo(s.updated_at)}</span>
            </button>
          </li>
        ))}
      </ul>
      {!shown.length && (
        <Empty title={suites.length ? '没有符合条件的套件' : '还没有测试套件'}>
          {suites.length ? null : custom ? '点“生成新套件”，描述要测的功能，AI 会按你上传的资料生成用例和脚本。' : '现在测的是内置演示应用。要测你自己的系统，先到“运行环境”里接入；也可以先生成一套试试演示。'}
        </Empty>
      )}
    </div>
  );
}

export function SuiteDetail({ suite, onOpenBug }: { suite: TestSuite; onOpenBug: (id: string) => void }) {
  const bugs = suite.target_type === 'bugs';
  return (
    <section className="thread-pane" aria-label="套件详情">
      <div className="thread-scroll">
        <div className="doc">
          {!bugs && <section className="block">
            <h2>需求</h2>
            <p className="prose lead">{suite.requirement_input}</p>
          </section>}

          <section className="block">
            <h2>
              用例 <span className="count">{suite.cases.length}</span>
            </h2>
            <ol className="cases">
              {suite.cases.map((c, i) => (
                <CaseRow key={c.case_id} c={c} index={i} onOpenBug={bugs ? onOpenBug : undefined} />
              ))}
            </ol>
          </section>

          {!bugs && <><Collapsible title="生成依据" count={suite.evidence_chunks.length}>
            <ul className="evidence">
              {suite.evidence_chunks.map((e) => (
                <li key={e.chunk_id}>
                  <div className="evidence-head">
                    <span>{e.section_title}</span>
                    <span className="tag subtle">{DOC_TYPE[e.doc_type] ?? e.doc_type}</span>
                  </div>
                  <p className="prose muted clamp-3">{e.snippet}</p>
                </li>
              ))}
            </ul>
          </Collapsible>

          <Collapsible title="测试脚本">
            <pre className="code-block">{suite.script_code}</pre>
          </Collapsible></>}
        </div>
      </div>
    </section>
  );
}

const EXAMPLE_REQ =
  '文档所有者可以生成外发分享链接并设置有效期；链接过期后访问应返回 410；只读成员不能生成链接；机密文档不允许外发。';
/** 没起名字时用需求的第一句 */
const titleOf = (req: string) => req.trim().split(/[。；;\n]/)[0].slice(0, 40);

export function NewSuiteForm({
  busy,
  onCancel,
  onCreate,
}: {
  busy: boolean;
  onCancel: () => void;
  onCreate: (p: { title: string; requirement: string; type: 'api' | 'ui'; tier: string; exclusive: boolean }) => void;
}) {
  const [title, setTitle] = useState('');
  const [req, setReq] = useState('');
  const [type, setType] = useState<'api' | 'ui'>('api');
  const [tier, setTier] = useState('pending_review');
  const [exclusive, setExclusive] = useState(false);
  const [elapsed, setElapsed] = useState(0);

  useEffect(() => {
    if (!busy) {
      setElapsed(0);
      return;
    }
    const t0 = Date.now();
    const id = window.setInterval(() => setElapsed(Math.round((Date.now() - t0) / 1000)), 1000);
    return () => window.clearInterval(id);
  }, [busy]);

  return (
    <section className="thread-pane" aria-label="生成测试套件">
      <form
        className="new-task"
        onSubmit={(e) => {
          e.preventDefault();
          onCreate({
            title: title.trim() || titleOf(req),
            requirement: req.trim(),
            type,
            tier,
            exclusive,
          });
        }}
      >
        <h1>生成新套件</h1>
        <div className="field">
          <label htmlFor="suite-req">要测什么</label>
          <textarea
            id="suite-req"
            className="goal-input"
            rows={6}
            autoFocus
            value={req}
            placeholder="写清楚谁能做什么、不能做什么、出错时应该怎样。写得越具体，用例越准。"
            onChange={(e) => setReq(e.target.value)}
          />
          {!req.trim() && <button type="button" className="link" onClick={() => setReq(EXAMPLE_REQ)}>不知道怎么写？填一段示例</button>}
        </div>
        <div className="field">
          <label htmlFor="suite-title">名称（可以不填）</label>
          <input id="suite-title" value={title} maxLength={160} placeholder={titleOf(req) || '不填就用需求的第一句'} onChange={(e) => setTitle(e.target.value)} />
        </div>
        <div className="options">
          <div className="segmented" role="group" aria-label="测试类型">
            <button type="button" aria-pressed={type === 'api'} onClick={() => setType('api')}>
              接口测试
            </button>
            <button type="button" aria-pressed={type === 'ui'} onClick={() => setType('ui')}>
              网页测试
            </button>
          </div>
          <label className="check" htmlFor="suite-exclusive">
            <input
              id="suite-exclusive"
              type="checkbox"
              checked={exclusive}
              onChange={(e) => setExclusive(e.target.checked)}
            />
            单独运行（会改全局设置时勾选）
          </label>
          <label className="check" htmlFor="suite-private">
            <input
              id="suite-private"
              type="checkbox"
              checked={tier === 'personal_draft'}
              onChange={(e) => setTier(e.target.checked ? 'personal_draft' : 'pending_review')}
            />
            先存为草稿（暂不提交评审）
          </label>
        </div>
        <div className="form-actions">
          {busy && <span className="muted busy-note">正在查资料、写用例并在正常系统上试跑 · {elapsed} 秒</span>}
          <button type="button" className="btn ghost" onClick={onCancel} disabled={busy}>
            取消
          </button>
          <button type="submit" className="btn primary" disabled={busy || !req.trim()}>
            {busy && <Loader2 size={14} className="spin" />}
            生成
          </button>
        </div>
      </form>
    </section>
  );
}
