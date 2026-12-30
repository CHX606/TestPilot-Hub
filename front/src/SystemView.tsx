import { Loader2 } from 'lucide-react';
import { duration, formatTokens, pct } from './format';
import type { AccountStatusItem, DashboardOverview, TargetFaultFlags } from './types';

const FAULTS: Array<{ key: keyof TargetFaultFlags; label: string }> = [
  { key: 'bug_idor_enabled', label: '机密文档越权读取' },
  { key: 'bug_concurrent_import', label: '并发导入不幂等' },
  { key: 'ui_refactor_v2', label: '网页改版（按钮文案变化）' },
];

export interface StressResult {
  concurrent_workers: number;
  total_leases: number;
  overlap_violations: number;
  elapsed_ms: number;
  throughput_leases_per_sec: number;
}

export function SystemView({
  overview,
  accounts,
  busy,
  stress,
  onToggleFault,
  onStress,
  showDevTools = false,
  setup = null,
}: {
  overview: DashboardOverview;
  accounts: AccountStatusItem[];
  showDevTools?: boolean;
  /** 被测系统配置面板（地址、角色、资料） */
  setup?: React.ReactNode;
  busy: string | null;
  stress: StressResult | null;
  onToggleFault: (key: keyof TargetFaultFlags) => void;
  onStress: () => void;
}) {
  const e = overview.efficiency;
  const target = overview.target;
  const bench = overview.benchmarks.phase1_retrieval;

  const reviewed = e.adoption_metrics.suites_reviewed;
  const total = e.false_positive_metrics.total_ci_runs;
  // 还没有数据时写“—”，写 0% 会被当成真的测出来是 0
  const figures: Array<[string, string, string]> = [
    ['用例采纳率', reviewed ? pct(e.adoption_metrics.overall_adoption_rate) : '—', `评审过 ${reviewed} 套`],
    ['误报率', total ? pct(e.false_positive_metrics.false_positive_rate) : '—', `跑过 ${total} 次回归`],
    ['发现真实缺陷', String(e.false_positive_metrics.real_bug_catches), '回归时抓到的'],
    ['回归平均用时', total ? duration(e.latency_comparison.ci_deterministic_mean_ms) : '—', '不用 AI，不花钱'],
  ];

  return (
    <div className="page">
      <header className="page-head">
        <h1>运行环境</h1>
      </header>

      {setup}

      {/* 演示应用才有账号池；自己的系统用配置里每个角色的令牌 */}
      {!target.custom && (
        <section className="section">
          <h2>
            演示测试账号
            <span className="count">{accounts.filter((a) => !a.locked).length} / {accounts.length} 空闲</span>
          </h2>
          {!accounts.length && <p className="danger-text small">测试账号服务（Redis）连不上，演示应用的回归暂时跑不了，其他功能不受影响。</p>}
          <ul className="accounts">
            {accounts.map((a) => (
              <li key={a.username} data-locked={a.locked || undefined} title={a.locked ? `被 ${a.holder_id} 占用` : '空闲'}>
                <span className="slot" aria-hidden="true" />
                <span className="mono">{a.username}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="section">
        <h2>使用情况</h2>
        <dl className="figures">
          {figures.map(([label, value, sub]) => (
            <div key={label}>
              <dt>{label}</dt>
              <dd className="num">{value}</dd>
              <dd className="muted small">{sub}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section className="section">
        <h2>模型用量</h2>
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th scope="col">用在哪</th>
                <th scope="col" className="num">
                  Tokens
                </th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>找 bug（含看代码）</td>
                <td className="num">{formatTokens(e.token_cost_metrics.ai_hunt_tokens)}</td>
              </tr>
              <tr>
                <td>生成测试套件</td>
                <td className="num">{formatTokens(e.token_cost_metrics.ai_generation_tokens)}</td>
              </tr>
              <tr>
                <td>失败分析与脚本修复</td>
                <td className="num">{formatTokens(e.token_cost_metrics.ai_healing_and_triage_tokens)}</td>
              </tr>
              <tr>
                <td>日常回归</td>
                <td className="num">{formatTokens(e.token_cost_metrics.ci_regression_tokens)}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      {/* 演示开关、压测和检索评测数字是给开发和演示用的，普通成员看不懂也用不上：只给测试负责人，默认收起 */}
      {showDevTools && (
        <details className="dev-tools">
          <summary>开发与演示工具</summary>
          <div className="switches" role="group" aria-label="注入缺陷">
            <div className="muted small">在被测应用里打开故意埋的缺陷，用来演示回归能不能抓到</div>
            {FAULTS.map((f) => (
              <label key={f.key} className="switch" htmlFor={`fault-${f.key}`}>
                <span>{f.label}</span>
                <input
                  id={`fault-${f.key}`}
                  type="checkbox"
                  role="switch"
                  checked={target.fault_flags[f.key]}
                  disabled={Boolean(busy)}
                  onChange={() => onToggleFault(f.key)}
                />
              </label>
            ))}
          </div>
          <div className="review-actions">
            <button type="button" className="btn" disabled={Boolean(busy)} onClick={onStress}>
              {busy === 'stress' && <Loader2 size={14} className="spin" />}
              测试账号并发抢占测试
            </button>
          </div>
          {stress && (
            <div className="small">
              {stress.concurrent_workers} 个并发、{stress.total_leases} 次借还，
              <span className={stress.overlap_violations ? 'danger-text' : 'ok-text'}>
                {stress.overlap_violations ? `${stress.overlap_violations} 次冲突` : '没有冲突'}
              </span>
              ，用时 {duration(stress.elapsed_ms)}
            </div>
          )}
          {bench && <RetrievalBench bench={bench} />}
        </details>
      )}
    </div>
  );
}

function RetrievalBench({ bench }: { bench: NonNullable<DashboardOverview['benchmarks']['phase1_retrieval']> }) {
  return (
    <>
      {bench && (
        <section className="section">
          <h2>知识库检索基准</h2>
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th scope="col">指标</th>
                  <th scope="col" className="num">
                    改进前
                  </th>
                  <th scope="col" className="num">
                    改进后
                  </th>
                </tr>
              </thead>
              <tbody>
                {(
                  [
                    ['首条命中率', bench.baseline.hit_at_1, bench.upgraded.hit_at_1, pct],
                    ['前 5 条命中率', bench.baseline.hit_at_5, bench.upgraded.hit_at_5, pct],
                    ['MRR@5', bench.baseline.mrr_at_5, bench.upgraded.mrr_at_5, (v: number) => v.toFixed(3)],
                    ['P50 延迟', bench.baseline.latency_p50_ms, bench.upgraded.latency_p50_ms, duration],
                  ] as Array<[string, number, number, (v: number) => string]>
                ).map(([label, a, b, f]) => (
                  <tr key={label}>
                    <td>{label}</td>
                    <td className="num muted">{f(a)}</td>
                    <td className="num">{f(b)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="muted small">评测集 {bench.dataset_size} 个问题，语料 {bench.corpus.total_chunks} 段</div>
        </section>
      )}
    </>
  );
}
