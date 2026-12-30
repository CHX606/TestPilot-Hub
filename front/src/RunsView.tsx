import { useMemo, useState } from 'react';
import { ChevronRight, Loader2, Play, Sparkles } from 'lucide-react';
import { RUN_STATUS, diffStat, duration, personName, timeAgo } from './format';
import { BugRun } from './BugRun';
import type { DefectReport, HealingProposal, RegressionRun } from './types';
import { SEV } from './bugText';
import type { Severity } from './huntApi';
import { Sheet } from './Sheet';
import { Empty, FileDiff, StatusPill } from './ui';

type Filter = 'all' | 'failed' | 'bugs' | 'fixed';
const FILTERS: Array<{ id: Filter; label: string; match: (r: RegressionRun) => boolean }> = [
  { id: 'all', label: '全部', match: () => true },
  { id: 'failed', label: '待处理', match: (r) => ['NEEDS_TRIAGE', 'BLOCKED'].includes(r.triage_status) || r.triage_status === 'HEALING_PROPOSED' },
  { id: 'bugs', label: '缺陷', match: (r) => r.triage_status === 'REAL_BUG' },
  { id: 'fixed', label: '已修复', match: (r) => r.triage_status === 'HEALED' },
];

/** 和“找 bug”用同一套说法，不让人去背 P0、P1 */
const SEVERITY: Record<string, Severity> = { P0: 'critical', P1: 'critical', P2: 'major', P3: 'minor' };

/** 从 pytest 输出里挑出失败的测试和一句原因，失败时不用展开整段原始输出就知道是哪几个。 */
export function parseFailures(output: string): { total: number | null; items: Array<{ name: string; reason: string }>; loadError: string | null } {
  const items: Array<{ name: string; reason: string }> = [];
  const seen = new Set<string>();
  for (const m of output.matchAll(/^(?:FAILED|ERROR) [^\s:]+::(\w+)(?: - (.*))?$/gm)) {
    if (seen.has(m[1])) continue;
    seen.add(m[1]);
    items.push({ name: m[1], reason: (m[2] ?? '').trim() });
  }
  const failed = /(\d+) failed/.exec(output);
  const passed = /(\d+) passed/.exec(output);
  const total = failed || passed ? Number(failed?.[1] ?? 0) + Number(passed?.[1] ?? 0) : null;
  // 收集阶段就出错（比如导入了不存在的模块）：整份脚本一个测试都没跑
  const loadError =
    items.length === 0 && /^ERROR [^\s:]+(?:\s|$)/m.test(output)
      ? (/^E\s+(\w+(?:Error|Exception)[^\n]*)/m.exec(output)?.[1] ?? '脚本加载出错')
      : null;
  return { total, items, loadError };
}

function FailedTests({ output }: { output: string }) {
  const { total, items, loadError } = parseFailures(output);
  if (loadError) {
    return <p className="prose">脚本一加载就出错，一个测试都没跑：<code>{loadError}</code></p>;
  }
  if (items.length === 0) return null;
  const shown = items.slice(0, 8);
  return (
    <>
      <p className="prose">
        {total ? `${total} 个测试里有 ${items.length} 个失败：` : `${items.length} 个测试失败：`}
      </p>
      <ul className="failed-tests">
        {shown.map((f) => (
          <li key={f.name}>
            <code>{f.name}</code>
            {f.reason && <span className="muted"> · {f.reason.slice(0, 120)}</span>}
          </li>
        ))}
        {items.length > shown.length && <li className="muted">还有 {items.length - shown.length} 个，见下面的运行输出</li>}
      </ul>
    </>
  );
}

function Fold({ title, children, defaultOpen = false }: { title: string; children: React.ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="block">
      <button type="button" className="block-toggle" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        <ChevronRight size={14} className={`chev${open ? ' open' : ''}`} />
        {title}
      </button>
      {open && <div className="block-body">{children}</div>}
    </section>
  );
}

function asText(body: unknown): string {
  if (body == null) return '';
  if (typeof body === 'string') return body;
  try {
    return JSON.stringify(body, null, 2);
  } catch {
    return String(body);
  }
}

function Defect({ d }: { d: DefectReport }) {
  return (
    <section className="finding">
      <div className="finding-head">
        <span className="sev-tag" data-sev={SEVERITY[d.severity] ?? 'major'}>{SEV[SEVERITY[d.severity] ?? 'major'].label}</span>
        <h2>{d.title}</h2>
      </div>
      {d.endpoint && <div className="mono muted">{d.endpoint}</div>}
      <p className="prose">{d.hypothesis}</p>
      {d.reproduction_steps.length > 0 && (
        <>
          <div className="label">复现步骤</div>
          <ol className="case-steps">
            {d.reproduction_steps.map((s, i) => (
              <li key={i}>{s}</li>
            ))}
          </ol>
        </>
      )}
      {d.http_snapshot && (
        <Fold title={`请求证据 · ${d.http_snapshot.method} ${d.http_snapshot.status_code}`}>
          <div className="mono muted small">{d.http_snapshot.url}</div>
          <pre className="code-block">{asText(d.http_snapshot.response_body)}</pre>
        </Fold>
      )}
    </section>
  );
}

function Healing({
  p,
  canReview,
  busy,
  onReview,
}: {
  p: HealingProposal;
  canReview: boolean;
  busy: string | null;
  onReview: (action: 'approve' | 'reject') => void;
}) {
  const stat = diffStat(p.unified_diff);
  const pending = p.status === 'PENDING_REVIEW' || p.status === 'PENDING';
  return (
    <section className="finding">
      <div className="finding-head">
        <h2>脚本过期，已生成修复</h2>
        <span className="muted">
          {p.status === 'APPROVED' ? `${personName(p.reviewer_id)} 已采纳` : p.status === 'REJECTED' ? '未采纳' : ''}
        </span>
      </div>
      <p className="prose">{p.failure_summary}</p>
      <p className="prose muted">{p.diagnosis_rationale}</p>
      <div className={p.sandbox_verified ? 'ok-text small' : 'danger-text small'}>
        {p.sandbox_verified ? `修复后的脚本在沙箱里已跑通（${duration(p.sandbox_verify_ms)}）` : '修复后的脚本在沙箱里没跑通'}
      </div>
      <FileDiff
        file={{
          path: '测试脚本',
          is_new: false,
          added_lines: stat.added,
          removed_lines: stat.removed,
          unified_diff: p.unified_diff,
        }}
      />
      {pending && (
        <div className="review-actions">
          <button
            type="button"
            className="btn primary"
            disabled={!canReview || Boolean(busy)}
            title={canReview ? undefined : '只有测试负责人可以审批'}
            onClick={() => onReview('approve')}
          >
            采纳修复
          </button>
          <button
            type="button"
            className="btn ghost"
            disabled={!canReview || Boolean(busy)}
            onClick={() => onReview('reject')}
          >
            不采纳
          </button>
        </div>
      )}
    </section>
  );
}

export function RunsView({
  runs,
  defects,
  healings,
  selectedId,
  onSelect,
  canReview,
  busy,
  onOpenSuite,
  onOpenBug,
  onRunAll,
  onTriage,
  onReviewHealing,
}: {
  runs: RegressionRun[];
  defects: DefectReport[];
  healings: HealingProposal[];
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  canReview: boolean;
  busy: string | null;
  onOpenSuite: (id: string) => void;
  onOpenBug: (id: string) => void;
  onRunAll: () => void;
  onTriage: (runId: string) => void;
  onReviewHealing: (p: HealingProposal, action: 'approve' | 'reject') => void;
}) {
  const [filter, setFilter] = useState<Filter>('all');
  const shown = useMemo(() => {
    const f = FILTERS.find((x) => x.id === filter)!;
    return runs.filter(f.match).sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at));
  }, [runs, filter]);

  const run = runs.find((r) => r.run_id === selectedId) ?? null;

  const defect = run ? defects.find((d) => d.run_id === run.run_id) : undefined;
  const healing = run ? healings.find((h) => h.run_id === run.run_id) : undefined;

  return (
    <main className="page-wrap">
      {run ? (
        <Sheet wide back="回归" onBack={() => onSelect(null)}>
        <section className="thread-pane" aria-label="运行详情">
          <header className="thread-head">
            <div className="thread-title-row">
              <h1>{run.suite_title}</h1>
              <StatusPill status={run.triage_status} map={RUN_STATUS} />
            </div>
            <div className="thread-meta">
              {run.target_type !== 'bugs' && <span>第 {run.suite_version} 版</span>}
              <span>用时 {duration(run.duration_ms)}</span>
              {run.account_leased && <span>测试账号 {run.account_leased}</span>}
              <span>{timeAgo(run.created_at)}</span>
              <button type="button" className="link" onClick={() => onOpenSuite(run.suite_id)}>打开套件</button>
            </div>
          </header>
          <div className="thread-scroll">
            <div className="doc">
              {run.triage_status === 'NEEDS_TRIAGE' && (
                <section className="finding">
                  <div className="finding-head">
                    <h2>这次运行失败了</h2>
                  </div>
                  <FailedTests output={[run.stdout, run.stderr].filter(Boolean).join('\n')} />
                  <p className="prose muted">让 AI 判断是被测系统的缺陷，还是测试脚本过期。</p>
                  <div className="review-actions">
                    <button
                      type="button"
                      className="btn primary"
                      disabled={Boolean(busy)}
                      onClick={() => onTriage(run.run_id)}
                    >
                      {busy === 'triage' ? <Loader2 size={14} className="spin" /> : <Sparkles size={14} />}
                      {busy === 'triage' ? '正在分析' : '分析失败原因'}
                    </button>
                  </div>
                </section>
              )}
              {defect && <Defect d={defect} />}
              {healing && (
                <Healing p={healing} canReview={canReview} busy={busy} onReview={(a) => onReviewHealing(healing, a)} />
              )}
              {run.target_type === 'bugs' && <BugRun output={run.stdout} onOpenBug={onOpenBug} />}
              {run.passed && !defect && !healing && run.target_type !== 'bugs' && <p className="prose muted">所有断言通过，没有调用模型。</p>}

              {run.target_type !== 'bugs' && <Fold title="运行输出">
                <pre className="code-block">{[run.stdout, run.stderr].filter(Boolean).join('\n') || '（无输出）'}</pre>
              </Fold>}
              {run.http_snapshots.length > 0 && (
                <Fold title={`请求记录 · ${run.http_snapshots.length} 条`}>
                  <ul className="http-list">
                    {run.http_snapshots.map((h, i) => (
                      <li key={i}>
                        <span className="mono">{h.method}</span>
                        <span className="mono http-url">{h.url}</span>
                        <span className={`mono ${h.status_code >= 400 ? 'danger-text' : 'muted'}`}>{h.status_code}</span>
                      </li>
                    ))}
                  </ul>
                </Fold>
              )}
            </div>
          </div>
        </section>
        </Sheet>
      ) : (
        <div className="desk">
          <header className="desk-head">
            <h1>回归</h1>
            <div className="btns">
              <button type="button" className="btn primary" data-guide="run-all" onClick={onRunAll} disabled={Boolean(busy)}>
                {busy === 'run-all' ? <Loader2 size={15} className="spin" /> : <Play size={15} />}运行全部已启用套件
              </button>
            </div>
          </header>
          {runs.length > 0 && (
            <div className="board-filter">
              <div className="seg" role="radiogroup" aria-label="按结果筛选">
                {FILTERS.map((f) => <button key={f.id} type="button" role="radio" aria-checked={filter === f.id} onClick={() => setFilter(f.id)}>{f.label} <span>{runs.filter(f.match).length}</span></button>)}
              </div>
            </div>
          )}
          <ul className="ledger">
            {shown.map((r) => (
              <li key={r.run_id}>
                <button type="button" onClick={() => onSelect(r.run_id)}>
                  <span className="ledger-title">{r.suite_title}</span>
                  <StatusPill status={r.triage_status} map={RUN_STATUS} />
                  <span className="muted">{r.target_type !== 'bugs' && `第 ${r.suite_version} 版`}</span>
                  <span className="muted num">{duration(r.duration_ms)}</span>
                  <span className="muted">{timeAgo(r.created_at)}</span>
                </button>
              </li>
            ))}
          </ul>
          {!shown.length && <Empty title={runs.length ? '没有符合条件的记录' : '还没有运行记录'}>{runs.length ? null : '打开一个已启用的测试套件，点“运行回归”。'}</Empty>}
        </div>
      )}
    </main>
  );
}
