import { Loader2, Play } from 'lucide-react';
import { SUITE_STATUS, personName, timeAgo } from './format';
import type { TestSuite } from './types';
import { StatusPill } from './ui';

export const TYPE_LABEL = { api: '接口', ui: '网页', bugs: 'bug' } as const;

interface Props {
  suite: TestSuite;
  canReview: boolean;
  /** 自己生成的套件要由别人评审 */
  selfAuthored: boolean;
  /** 团队里只有自己一位测试负责人时可以自己启用，否则小团队永远卡在评审这一步 */
  soleLead: boolean;
  busy: string | null;
  onReview: (action: 'approve' | 'reject' | 'freeze') => void;
  onRun: () => void;
}

/** 按钮不能点时，原因直接写出来，不藏在悬停提示里 */
function pendingNote({ suite, canReview, selfAuthored, soleLead }: Props): string {
  if (!suite.smoke_passed) return '';
  if (!canReview) return '等测试负责人评审，启用后才能运行回归。';
  if (selfAuthored && !soleLead) return '这是你生成的套件，需要另一位测试负责人评审。';
  if (selfAuthored) return '团队里只有你一位测试负责人，可以直接启用；这次评审会记在安全日志里。';
  return '看过用例没问题就启用，之后每次回归都会跑它。';
}

function Buttons({ suite, canReview, selfAuthored, soleLead, busy, onReview, onRun, pending }: Props & { pending: boolean }) {
  const off = !canReview || Boolean(busy);
  if (pending) {
    return (
      <div className="btns">
        <button type="button" className="btn" disabled={off} onClick={() => onReview('reject')}>驳回</button>
        <button type="button" className="btn primary" disabled={off || (selfAuthored && !soleLead) || !suite.smoke_passed} onClick={() => onReview('approve')}>
          {busy === 'review' && <Loader2 size={14} className="spin" />}启用
        </button>
      </div>
    );
  }
  if (suite.status !== 'APPROVED') {
    return (
      <div className="btns">
        <button type="button" className="btn" disabled={off || (selfAuthored && !soleLead) || !suite.smoke_passed} title={canReview ? undefined : '只有测试负责人可以启用'} onClick={() => onReview('approve')}>重新启用</button>
      </div>
    );
  }
  return (
    <div className="btns">
      <button type="button" className="btn" disabled={off} title={canReview ? '停用后不再参与回归，可以重新启用' : '只有测试负责人可以停用'} onClick={() => onReview('freeze')}>停用</button>
      <button type="button" className="btn primary" disabled={Boolean(busy)} onClick={onRun}>
        {busy === 'run' ? <Loader2 size={14} className="spin" /> : <Play size={14} />}运行回归
      </button>
    </div>
  );
}

/** 套件的标题和操作：切到哪个标签都在，不会忘了正在评审的是哪一个。 */
export function SuiteHead(props: Props) {
  const { suite } = props;
  const pending = suite.status === 'PENDING_REVIEW' || suite.status === 'DRAFT';
  const note = pending ? pendingNote(props) : '';
  return (
    <header className="suite-head">
      <div className="suite-title">
        <div className="thread-title-row">
          <h1>{suite.title}</h1>
          <StatusPill status={suite.status} map={SUITE_STATUS} />
        </div>
        <div className="thread-meta">
          {suite.target_type !== 'bugs' && <><span>{TYPE_LABEL[suite.target_type]}测试</span><span>第 {suite.version} 版</span></>}
          <span>{personName(suite.creator_id)} {timeAgo(suite.created_at)}创建</span>
        </div>
      </div>
      <div data-guide="suite-panel"><Buttons {...props} pending={pending} /></div>
      {note && <p className="review-note">{note}</p>}
      {!suite.smoke_passed && (
        <section className="smoke-warning" role="alert">
          <strong>试跑没通过</strong>
          <p>这个套件在没有缺陷的正常系统上就跑不通，{pending ? '启用' : '继续运行'}只会误报。请重新生成，或在需求里补充说明后再生成。</p>
        </section>
      )}
    </header>
  );
}
