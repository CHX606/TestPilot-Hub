import { RUN_STATUS, duration, formatTokens, personName, timeAgo } from './format';
import { Collapsible } from './SuitesView';
import type { RegressionRun, TestSuite } from './types';
import { StatusPill } from './ui';

function History({ suite, canReview, busy, onRollback }: { suite: TestSuite; canReview: boolean; busy: boolean; onRollback: (toVersion: number) => void }) {
  return (
    <ol className="history">
      {(suite.version_history ?? []).map((h) => (
        <li key={h.version}>
          <div className="history-head">
            <strong>第 {h.version} 版</strong>
            {h.version === suite.version
              ? <span className="tag">当前</span>
              : <button type="button" className="link" disabled={!canReview || busy} title={canReview ? undefined : '只有测试负责人可以恢复旧版本'} onClick={() => onRollback(h.version)}>恢复到这一版</button>}
          </div>
          <div className="muted">{h.change_reason.replace('评审动作：approve', '评审通过').replace('评审动作：', '评审：')}</div>
          <div className="muted small">{personName(h.author_id)} · {timeAgo(h.created_at)}</div>
        </li>
      ))}
    </ol>
  );
}

function Facts({ suite }: { suite: TestSuite }) {
  const facts: Array<[string, string, string?]> = [
    ['正常系统试跑', suite.smoke_passed ? '通过' : '没通过', suite.smoke_passed ? 'ok-text' : 'danger-text'],
    ['运行方式', suite.exclusive_env ? '单独运行' : '可同时跑'],
    ['生成耗时', duration(suite.generation_ms)],
    ['生成用量', `${formatTokens(suite.tokens_used)} tokens`],
  ];
  return <dl className="facts">{facts.map(([k, v, tone]) => <div key={k}><dt>{k}</dt><dd className={tone}>{v}</dd></div>)}</dl>;
}

/** 套件详情右边一栏：最近跑得怎么样、哪些要人确认、怎么生成的、改过哪几版。 */
export function SuiteSide({ suite, runs, canReview, busy, onRollback, onOpenRun }: {
  suite: TestSuite;
  runs: RegressionRun[];
  canReview: boolean;
  busy: boolean;
  onRollback: (toVersion: number) => void;
  onOpenRun: (runId: string) => void;
}) {
  const mine = runs.filter((r) => r.suite_id === suite.suite_id).slice(0, 5);
  const scripted = suite.target_type !== 'bugs';
  const ask = suite.assumptions_and_questions;
  return (
    <aside className="suite-side" aria-label="套件情况">
      {(mine.length > 0 || suite.status === 'APPROVED') && (
        <section className="block">
          <h2>最近运行</h2>
          {mine.length === 0 ? <p className="muted">还没跑过</p> : (
            <ul className="mini-runs">
              {mine.map((r) => (
                <li key={r.run_id}>
                  <button type="button" onClick={() => onOpenRun(r.run_id)}>
                    <StatusPill status={r.triage_status} map={RUN_STATUS} />
                    <span className="muted num">{duration(r.duration_ms)}</span>
                    <span className="muted">{timeAgo(r.created_at)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
      {ask.length > 0 && (
        <section className="block">
          <h2>需要确认 <span className="count">{ask.length}</span></h2>
          <ul className="questions">{ask.map((q, i) => <li key={i}>{q}</li>)}</ul>
        </section>
      )}
      {scripted && <section className="block"><h2>生成情况</h2><Facts suite={suite} /></section>}
      {scripted && Boolean(suite.version_history?.length) && (
        <Collapsible title="版本" count={suite.version_history?.length}><History suite={suite} canReview={canReview} busy={busy} onRollback={onRollback} /></Collapsible>
      )}
    </aside>
  );
}
