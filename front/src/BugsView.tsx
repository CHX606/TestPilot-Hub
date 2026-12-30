import { useCallback, useEffect, useMemo, useState } from 'react';
import { Loader2, Search, Square } from 'lucide-react';
import { hubApi } from './api';
import { openBug, useOpenBug } from './bugLink';
import { moduleText, NO_MODULE } from './bugText';
import { FindingBoard, type OpenFinding } from './FindingBoard';
import { FindingPage, type CardActions } from './FindingDetail';
import { personName, timeAgo } from './format';
import { HuntHead } from './HuntHead';
import { huntApi, type Finding, type Hunt, type HuntKind } from './huntApi';
import { Empty } from './ui';

const DEPTHS: Array<{ id: Hunt['depth']; label: string; hint: string; web: string }> = [
  { id: 'quick', label: '快速', hint: '几分钟，适合每次改完看一眼', web: '十分钟左右，适合每次改完看一眼' },
  { id: 'normal', label: '标准', hint: '十来分钟，各个方向都测到', web: '二十分钟左右，各个方向都测到' },
  { id: 'deep', label: '深入', hint: '半小时左右，上线前用，花费也最多', web: '四十分钟以上，上线前用，花费也最多' },
];
const KINDS: Array<{ id: HuntKind; label: string; hint: string }> = [
  { id: 'api', label: '测接口', hint: '直接调接口，快，适合查权限、金额、并发' },
  { id: 'web', label: '测网页', hint: '打开浏览器像人一样点，适合查页面显示、表单和手机适配' },
];
const HUNT_STATE: Record<Hunt['status'], string> = { RUNNING: '进行中', DONE: '完成', STOPPED: '提前停下', FAILED: '没跑完' };

function Folded({ label, items, onOpen }: { label: string; items: Finding[]; onOpen: OpenFinding }) {
  if (!items.length) return null;
  return (
    <details className="folded">
      <summary>{label} {items.length} 个</summary>
      <ul>{items.map((f) => <li key={f.finding_id}><button type="button" data-bug={f.finding_id} onClick={() => onOpen(f, items)}><span>{f.title}</span><span className="muted small">{f.note || f.reason}</span></button></li>)}</ul>
    </details>
  );
}

/** 让 AI 主动去找 bug：开始、看进度、处理结果、修好后复测。 */
export function BugsView({ custom, targetUrl, reachable, hasCode, me, onRetry, onMissing, onRegression, notify }: { custom: boolean; targetUrl: string; reachable: boolean; hasCode: boolean; me: string; onRetry: () => void; onMissing: (id: string) => void; /** 加入或移出回归后，套件那边也变了 */ onRegression: () => void; notify: (text: string, tone?: 'ok' | 'danger') => void }) {
  const [hunts, setHunts] = useState<Hunt[] | null>(null);
  const [items, setItems] = useState<Finding[]>([]);
  const [focus, setFocus] = useState('');
  const [depth, setDepth] = useState<Hunt['depth']>('normal');
  const [kind, setKind] = useState<HuntKind>('api');
  const [useCode, setUseCode] = useState(true);
  const [busy, setBusy] = useState('');
  const openId = useOpenBug();
  /** 打开那一刻同一列里的顺序：处理完一条它会换列，但“下一条”还是接着原来的往下走 */
  const [order, setOrder] = useState<string[]>([]);
  const [people, setPeople] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    try {
      const [h, f] = await Promise.all([huntApi.hunts(), huntApi.findings()]);
      setHunts(h);
      setItems(f);
    } catch (e) {
      notify(`没读出来：${(e as Error).message}`, 'danger');
    }
  }, [notify]);
  useEffect(() => void load(), [load]);
  useEffect(() => void hubApi.people().then(setPeople, () => undefined), []);  // 读不到名单时只是不能指派
  const running = hunts?.find((h) => h.status === 'RUNNING');
  useEffect(() => {
    if (!running) return;
    // 跑的时候只看进度：问题要等评审完才入库，没必要每 4 秒把整个列表再读一遍
    const t = window.setInterval(async () => {
      if (document.hidden) return;
      const h = await huntApi.hunts().catch(() => null);
      if (h?.some((x) => x.status === 'RUNNING')) setHunts(h);
      else if (h) void load();
    }, 4000);
    return () => window.clearInterval(t);
  }, [running, load]);

  const act = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    try {
      await fn();
    } catch (e) {
      notify((e as Error).message, 'danger');
    } finally {
      setBusy('');
      await load();
    }
  };
  const live = useMemo(() => items.filter((f) => f.status === 'OPEN' || f.status === 'CONFIRMED'), [items]);
  const board = useMemo(() => items.filter((f) => f.status === 'OPEN' || f.status === 'CONFIRMED' || f.status === 'FIXED'), [items]);
  const ignored = useMemo(() => items.filter((f) => f.status === 'IGNORED'), [items]);
  const last = hunts?.find((h) => h.status === 'DONE' || h.status === 'STOPPED');
  const failed = hunts?.[0]?.status === 'FAILED' ? hunts[0] : undefined;
  const rejected = useMemo(() => items.filter((f) => f.status === 'REJECTED'), [items]);
  const actions: CardActions = {
    busy: Boolean(busy), people, notify,
    onHandle: (x, status, note) => void act('handle', async () => void (await huntApi.handle(x.finding_id, status, note))),
    onAssign: (x, owner) => void act('assign', async () => void (await huntApi.assign(x.finding_id, owner))),
    locating: busy === 'locate',
    onLocate: hasCode ? (x) => void act('locate', async () => void (await huntApi.locate(x.finding_id))) : undefined,
    onRegression: (x, on) => void act('regression', async () => {
      const r = await huntApi.setRegression(x.finding_id, on);
      if (!on) notify('已移出回归');
      else notify(r.suite_on ? '已加入回归，以后每次回归都会查它' : '已加入，但“Bug 复查”现在是停用的，启用后才会跑', r.suite_on ? 'ok' : 'danger');
      onRegression();
    }),
    onRecheck: (x) => void act('recheck', async () => {
      const r = await huntApi.recheck(x.finding_id);
      const got = r.log.at(-1);
      notify(r.status === 'FIXED' ? '修好了，已经复现不出来' : got?.to === 'ERROR' ? `没测成：${got.note}` : `问题还在${got?.now ? `：${got.now}` : ''}`, r.status === 'FIXED' ? 'ok' : 'danger');
    }),
  };

  const opened = items.find((f) => f.finding_id === openId);
  // 从链接或提醒进来的没有顺序，就在同一类里翻
  const among = opened && !order.includes(openId) ? items.filter((f) => f.status === opened.status).map((f) => f.finding_id) : order;
  const siblings = opened && !NO_MODULE.includes(opened.module) ? live.filter((f) => f !== opened && moduleText(f) === moduleText(opened)) : [];
  const close = useCallback(() => openBug(''), []);
  useEffect(() => {
    if (openId && hunts && !opened) onMissing(openId);
    // onMissing 每次都是新的，只在换了编号或读完列表时问一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openId, hunts, opened]);
  const open: OpenFinding = (f, list) => {
    openBug(f.finding_id);
    setOrder(list.map((x) => x.finding_id));
  };
  const step = (by: 1 | -1) => openBug(among[among.indexOf(openId) + by] ?? openId, true);

  return (
    <div className="desk">
      <HuntHead
        live={live.length} board={board.length} any={items.length > 0} last={last} rechecking={busy === 'all'} disabled={Boolean(busy)} running={Boolean(running)} onFocus={setFocus}
        onRecheckAll={() => void act('all', async () => {
          const r = await huntApi.recheckAll();
          notify(r.fixed ? `${r.checked} 个里修好了 ${r.fixed} 个` : `${r.checked} 个都还在`, r.fixed ? 'ok' : 'danger');
        })}
      />

      {running ? (
        <section className="launch" aria-live="polite">
          <Loader2 size={16} className="spin" aria-hidden="true" />
          <strong>正在找</strong>
          <span className="muted">{personName(running.creator_id)} {timeAgo(running.started_at)}开始{running.focus && ` · 重点：${running.focus}`}</span>
          <button type="button" className="btn ghost" disabled={Boolean(busy)} onClick={() => void act('stop', async () => void (await huntApi.stop(running.hunt_id)))}><Square size={13} />停下</button>
          {running.events.length > 0
            ? <ul className="launch-log">{running.events.slice(-4).reverse().map((e, i) => <li key={`${e.at}${i}`}>{e.text.replace(/^\[\w+\] /, '')}</li>)}</ul>
            : <p className="launch-note">正在读文档、准备数据，几分钟后开始有结果。可以先去做别的，完成会提醒你。</p>}
        </section>
      ) : (
        <form className="launch" data-guide="hunt-start" onSubmit={(e) => { e.preventDefault(); void act('start', async () => { await huntApi.start({ focus: focus.trim(), depth, kind, use_code: hasCode && useCode }); notify('开始了，完成会提醒你'); }); }}>
          <input aria-label="重点测什么（可以不填）" maxLength={500} placeholder="重点测什么？可以不填，例如：这次改了退款" value={focus} onChange={(e) => setFocus(e.target.value)} />
          <button type="submit" className="btn primary" disabled={Boolean(busy)}><Search size={14} />开始找</button>
          <div className="seg" role="radiogroup" aria-label="怎么测">
            {KINDS.map((k) => <button key={k.id} type="button" role="radio" aria-checked={kind === k.id} title={k.hint} onClick={() => setKind(k.id)}>{k.label}</button>)}
          </div>
          <div className="seg" role="radiogroup" aria-label="测多深">
            {DEPTHS.map((d) => <button key={d.id} type="button" role="radio" aria-checked={depth === d.id} title={kind === 'web' ? d.web : d.hint} onClick={() => setDepth(d.id)}>{d.label}</button>)}
          </div>
          {hasCode && <label className="check" title="先对照文档看代码，把可疑的地方拿去实际验证；没复现的不会报"><input type="checkbox" checked={useCode} onChange={(e) => setUseCode(e.target.checked)} />结合代码一起找</label>}
          {!reachable && <p className="launch-warn"><span>现在连不上{custom ? ` ${targetUrl}` : '演示应用'}，开始了也测不到东西。先确认它已经启动。</span><button type="button" className="link" onClick={onRetry}>重新检查</button></p>}
        </form>
      )}
      {failed && <p className="launch-warn" role="alert">上次没跑完：{failed.error}</p>}

      <div data-guide="hunt-list">
        {board.length ? <FindingBoard items={board} me={me} lastHunt={last?.hunt_id ?? ''} actions={actions} openId={openId} onOpen={open} /> : hunts && (
          <Empty title={hunts.length ? '没有待处理的问题' : '还没找过'}>
            {hunts.length ? null : 'AI 会按你的需求文档和接口文档，从权限、状态、金额、并发等方向反复试探。每个问题都会重放确认过才报出来。'}
          </Empty>
        )}
      </div>
      <Folded label="没采纳" items={rejected} onOpen={open} />
      <Folded label="不算问题" items={ignored} onOpen={open} />
      {hunts && hunts.length > 0 && (
        <details className="folded">
          <summary>历史记录 {hunts.length} 次</summary>
          <ul className="hunt-history">
            {hunts.map((h) => (
              <li key={h.hunt_id}>
                <span>{timeAgo(h.started_at)} · {h.kind === 'web' ? '网页' : '接口'} · {HUNT_STATE[h.status]}{h.focus && ` · ${h.focus}`}</span>
                <span className="muted">{h.status === 'RUNNING' ? '' : h.error || `发现 ${h.summary.found ?? 0} 个，${h.kind === 'web' ? '操作了' : '发了'} ${h.summary.requests ?? 0} ${h.kind === 'web' ? '步' : '个请求'}，验证 ${h.summary.rules_tested?.length ?? 0} 条规则`}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {opened && <FindingPage f={opened} at={among.indexOf(openId)} total={among.length} base={targetUrl} siblings={siblings} onOpen={open} onClose={close} onStep={step} {...actions} />}
    </div>
  );
}
