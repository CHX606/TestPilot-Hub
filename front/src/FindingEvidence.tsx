import { useState } from 'react';
import { CircleAlert, CircleCheck, Copy } from 'lucide-react';
import { curlText, pathText, sentText, statusText } from './bugText';
import { copyText } from './clipboard';
import { personName, timeAgo } from './format';
import { huntApi, type Finding, type RuleSource, type TraceItem } from './huntApi';

type Notify = (text: string, tone?: 'ok' | 'danger') => void;

function Step({ t, base, notify }: { t: TraceItem; base: string; notify: Notify }) {
  const copy = async () => ((await copyText(curlText(t, base))) ? notify('已复制，把令牌换成你的就能跑。数据是上次测试留下的，新建、取消这类操作重复发，结果可能不同') : notify('浏览器不让复制，请手动选中', 'danger'));
  return (
    <>
      <div className="step-line">
        <span className="muted">{t.as === 'anonymous' ? '不登录' : t.as}</span>
        {t.parallel > 1 && <span className="muted">同时 {t.parallel} 次</span>}
        {t.web ? <span>{t.method} {pathText(t)}</span> : <code>{t.method} {t.path}</code>}
        <strong>{statusText(t)}</strong>
        {!t.web && <button type="button" className="link" onClick={() => void copy()}><Copy size={12} />复制 curl</button>}
      </div>
      {sentText(t) && <pre>{sentText(t)}</pre>}
      {t.response && <pre className="muted">{t.response}</pre>}
    </>
  );
}

export function Steps({ trace, bad, base, notify }: { trace: TraceItem[]; bad: string[]; base: string; notify: Notify }) {
  return (
    <ol className="bug-steps">
      {trace.map((t, i) => <li key={i} data-bad={bad.includes(t.id) || undefined}><Step t={t} base={base} notify={notify} /></li>)}
    </ol>
  );
}

/** 只把出错的那一步摊开，前面造数据的步骤收在下面 */
export function BadStep({ f, base, notify }: { f: Finding; base: string; notify: Notify }) {
  const at = f.trace.findIndex((t) => t.id === f.failed[0]?.step);
  if (at < 0) return null;
  return (
    <section className="bug-steps bad-step">
      <h3>{f.status === 'FIXED' ? '当时出错的' : '出错的'}是第 {at + 1} 步，共 {f.trace.length} 步</h3>
      <Step t={f.trace[at]} base={base} notify={notify} />
    </section>
  );
}

/** 凭什么信：重放过没有、最近一次复测看到了什么 */
export function Trust({ f }: { f: Finding }) {
  const last = f.log.filter((x) => x.what === 'check').at(-1);
  const tone = last?.to === 'FIXED' ? 'ok' : last?.to === 'ERROR' ? 'danger' : undefined;
  const text = !last ? `已用新数据重放确认，${f.reproduced || '能复现'}` : last.to === 'ERROR' ? `复测没跑成：${last.note}` : last.to === 'FIXED' ? '复测过，已经修好' : '复测过，问题还在';
  const seen = last?.was && last.now ? (last.was === last.now ? `和上次一样：${last.now}` : `上次${last.was}，这次${last.now}`) : '';
  return (
    <p className="bug-trust" data-tone={tone}>
      {tone !== 'danger' ? <CircleCheck size={15} aria-hidden="true" /> : <CircleAlert size={15} aria-hidden="true" />}
      <span>{text}<span className="muted"> · {last?.by && `${personName(last.by)} `}{timeAgo(last?.at ?? f.checked_at)}</span>{seen && <span className="trust-seen">{seen}</span>}</span>
    </p>
  );
}

function Quote({ s }: { s: RuleSource }) {
  const text = s.content.replace(/^\[[^\]]*\][^\n]*\n/, ''); // 第一行是给检索用的标记
  const hit = s.hits.find((h) => text.includes(h)) ?? '';
  const [before, after] = hit ? [text.slice(0, text.indexOf(hit)), text.slice(text.indexOf(hit) + hit.length)] : [text, ''];
  return <blockquote className="rule-source"><strong>{s.section}</strong><span className="muted small"> {s.filename}</span><p>{before}{hit && <mark>{hit}</mark>}{after}</p></blockquote>;
}

/** 依据和它在资料里的原文。资料里没有这句，也要让人知道。 */
export function Rule({ f }: { f: Finding }) {
  const [source, setSource] = useState<RuleSource | null | undefined>(undefined);
  const [failed, setFailed] = useState('');
  const load = () => huntApi.source(f.finding_id).then(setSource, (e: Error) => setFailed(e.message));
  return (
    <div className="bug-rule">
      <span className="muted">依据</span>
      <div>
        {f.rule} {source ? <button type="button" className="link" onClick={() => setSource(undefined)}>收起</button> : source === undefined && <button type="button" className="link" onClick={() => void load()}>看原文</button>}
        {failed && <p className="danger-text small">没读出来：{failed}</p>}
        {source && <Quote s={source} />}
        {source === null && <p className="muted small">资料里没有这句原文，是测试按常识或自己的理解判断的，确认时多看一眼。</p>}
      </div>
    </div>
  );
}
