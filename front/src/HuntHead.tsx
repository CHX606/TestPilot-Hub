import { useState } from 'react';
import { Download, Loader2, RotateCw } from 'lucide-react';
import { timeAgo } from './format';
import { huntApi, type Hunt } from './huntApi';

/** 规则前面的 R12 是给模型记账用的，人不用看 */
const plain = (rule: string) => rule.replace(/^R\d+\s+/, '');
/** “重点测什么”最多 500 字，放得下几条算几条 */
const asFocus = (rules: string[]) => rules.reduce((all, r) => (all.length + r.length > 480 ? all : `${all}${all && '；'}${r}`), '').slice(0, 500);

interface Props {
  live: number;
  board: number;
  any: boolean;
  last?: Hunt;
  rechecking: boolean;
  disabled: boolean;
  running: boolean;
  onRecheckAll: () => void;
  onFocus: (text: string) => void;
}

/** 标题、现状和整体操作。没测到的规则直接摆出来：没报问题不等于没有问题。 */
export function HuntHead({ live, board, any, last, rechecking, disabled, running, onRecheckAll, onFocus }: Props) {
  const [open, setOpen] = useState(false);
  const missed = (last?.summary.rules_untested ?? []).map(plain);
  return (
    <header className="desk-head">
      <div>
        <h1>找 bug</h1>
        {last && (
          <p className="desk-sum">
            {board > 0 && <>{live ? <><strong>{live} 个</strong>还没修好</> : '找到的都修好了'} · </>}
            {timeAgo(last.started_at)}测过，核对了 {last.summary.rules_tested?.length ?? 0} 条规则
            {missed.length > 0 && <>，<button type="button" className="link" aria-expanded={open} onClick={() => setOpen((v) => !v)}>还有 {missed.length} 条没测到</button></>}
          </p>
        )}
      </div>
      <div className="btns">
        {any && <a className="btn" href={huntApi.reportUrl()} download><Download size={14} />导出报告</a>}
        {live > 0 && (
          <button type="button" className="btn" disabled={disabled || running} title="把没修好的全部重放一遍，不用 AI，不花钱" onClick={onRecheckAll}>
            {rechecking ? <Loader2 size={14} className="spin" /> : <RotateCw size={14} />}全部再测一次
          </button>
        )}
      </div>
      {last && Boolean(last.summary.troubles?.length) && (
        <section className="hunt-trouble" role="alert">
          <strong>上次没测全，结果只能当参考</strong>
          <ul>{last.summary.troubles!.map((t) => <li key={t}>{t}</li>)}</ul>
        </section>
      )}
      {open && missed.length > 0 && (
        <section className="missed" aria-label="没测到的规则">
          <p>这些规则上次没有真正验证过，没报问题不代表没有问题。</p>
          <ul>{missed.map((r) => <li key={r}>{r}</li>)}</ul>
          {!running && <button type="button" className="btn" onClick={() => { onFocus(asFocus(missed)); setOpen(false); }}>下次先测这些</button>}
        </section>
      )}
    </header>
  );
}
