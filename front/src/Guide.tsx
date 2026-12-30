import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ArrowRight, CircleHelp, FileText, Plug, RotateCw, Search, UserCheck } from 'lucide-react';
import type { GuideStep } from './guideSteps';

interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}
type Side = 'bottom' | 'top' | 'right' | 'left' | 'inside' | 'center';

const PAD = 6; // 高亮框比目标大一圈
const GAP = 60; // 卡片和目标之间留给箭头的距离
const EDGE = 16;
const FIND_MS = 2500; // 页面还在加载时等目标出现的时间
const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

function findTarget(name: string): HTMLElement | null {
  // 同一个位置在手机和电脑上可能是两个元素：取看得见的那个
  for (const el of document.querySelectorAll<HTMLElement>(`[data-guide~="${name}"]`)) {
    if (el.getClientRects().length > 0) return el;
  }
  return null;
}

function boxOf(el: HTMLElement): Box {
  const r = el.getBoundingClientRect();
  const x = clamp(r.left - PAD, 4, window.innerWidth - 4);
  const y = clamp(r.top - PAD, 4, window.innerHeight - 4);
  return { x, y, w: clamp(r.right + PAD, 4, window.innerWidth - 4) - x, h: clamp(r.bottom + PAD, 4, window.innerHeight - 4) - y };
}

const same = (a: Box | null, b: Box | null) =>
  a === b || (a !== null && b !== null && Math.abs(a.x - b.x) + Math.abs(a.y - b.y) + Math.abs(a.w - b.w) + Math.abs(a.h - b.h) < 1);

/** 卡片放在目标的哪一边：哪边放得下就放哪边，都放不下就放在目标里面。 */
export function placeCard(t: Box, card: { w: number; h: number }, view: { w: number; h: number }): { side: Side; x: number; y: number } {
  const cx = t.x + t.w / 2;
  const cy = t.y + t.h / 2;
  const fitX = (x: number) => clamp(x, EDGE, Math.max(EDGE, view.w - card.w - EDGE));
  const fitY = (y: number) => clamp(y, EDGE, Math.max(EDGE, view.h - card.h - EDGE));
  // 卡片稍微偏一点，箭头才有弧度，不会是一根直棍
  const alongX = fitX(cx < view.w / 2 ? cx - card.w * 0.25 : cx - card.w * 0.75);
  if (t.y + t.h + GAP + card.h + EDGE <= view.h) return { side: 'bottom', x: alongX, y: t.y + t.h + GAP };
  if (t.x - GAP - card.w >= EDGE) return { side: 'left', x: t.x - GAP - card.w, y: fitY(cy - card.h * 0.65) };
  if (t.x + t.w + GAP + card.w + EDGE <= view.w) return { side: 'right', x: t.x + t.w + GAP, y: fitY(cy - card.h * 0.65) };
  if (t.y - GAP - card.h >= EDGE) return { side: 'top', x: alongX, y: t.y - GAP - card.h };
  return { side: 'inside', x: fitX(cx - card.w / 2), y: fitY(t.y + t.h - card.h - 24) };
}

/** 从卡片边缘弯着指到目标边缘。 */
export function arrowPath(side: Side, t: Box, c: Box): string | null {
  if (side === 'inside' || side === 'center') return null;
  if (side === 'bottom' || side === 'top') {
    const down = side === 'top';
    const ex = clamp(t.x + t.w / 2, c.x - 40, c.x + c.w + 40);
    const ey = down ? t.y - 9 : t.y + t.h + 9;
    const middle = c.x + c.w / 2;
    const sx = clamp(ex + (middle >= ex ? 46 : -46), c.x + 24, c.x + c.w - 24);
    const sy = down ? c.y + c.h + 5 : c.y - 5;
    const bend = (sy - ey) * 0.62;
    return `M ${sx} ${sy} C ${sx} ${sy - bend}, ${ex} ${ey + bend}, ${ex} ${ey}`;
  }
  const toRight = side === 'left';
  const ey = clamp(t.y + t.h / 2, Math.max(t.y + 14, c.y - 40), Math.max(t.y + 14, Math.min(t.y + t.h - 14, c.y + c.h + 40)));
  const ex = toRight ? t.x - 9 : t.x + t.w + 9;
  const sy = clamp(ey + (c.y + c.h / 2 >= ey ? 34 : -34), c.y + 24, c.y + c.h - 24);
  const sx = toRight ? c.x + c.w + 5 : c.x - 5;
  const bend = (ex - sx) * 0.62;
  return `M ${sx} ${sy} C ${sx + bend} ${sy}, ${ex - bend} ${ey}, ${ex} ${ey}`;
}

const FLOW = [
  { icon: Plug, label: '接入系统' },
  { icon: FileText, label: '上传文档' },
  { icon: Search, label: 'AI 找 bug' },
  { icon: UserCheck, label: '你来确认' },
  { icon: RotateCw, label: '修好复测' },
];

function FlowArt() {
  return (
    <div className="guide-art" aria-hidden="true">
      <ol className="guide-flow">
        {FLOW.map(({ icon: Icon, label }, i) => (
          <li key={label} style={{ animationDelay: `${120 + i * 110}ms` }}>
            <span className="guide-node" style={{ animationDelay: `${900 + i * 700}ms` }}>
              <Icon size={18} strokeWidth={1.8} />
            </span>
            {label}
          </li>
        ))}
      </ol>
    </div>
  );
}

/** 带箭头的分步引导：压暗其他地方，圈出要看的位置，卡片用弯箭头指过去。 */
export function Guide({
  steps,
  onDone,
  onSkip,
}: {
  steps: GuideStep[];
  onDone: () => void;
  /** 中途跳过 */
  onSkip: () => void;
}) {
  const [index, setIndex] = useState(0);
  const [box, setBox] = useState<Box | null>(null);
  const [cardSize, setCardSize] = useState({ w: 340, h: 190 });
  const [view, setView] = useState({ w: window.innerWidth, h: window.innerHeight });
  const [gone, setGone] = useState<Set<string>>(() => new Set()); // 当前页面上找不到的步骤，不计入总数
  const cardRef = useRef<HTMLDivElement | null>(null);
  const nextRef = useRef<HTMLButtonElement | null>(null);
  const dir = useRef<1 | -1>(1);
  const step = steps[index];
  const total = steps.filter((s) => !gone.has(s.id));
  const pos = total.findIndex((s) => s.id === step.id);

  // 打开前焦点在哪，关掉后还回去
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    return () => {
      if (before?.isConnected) before.focus({ preventScroll: true });
    };
  }, []);

  const callbacks = useRef({ onDone, onSkip });
  callbacks.current = { onDone, onSkip };
  const move = useCallback(
    (d: 1 | -1, missing?: string) => {
      dir.current = d;
      const skip = new Set(gone);
      if (missing) skip.add(missing);
      let i = index + d;
      while (steps[i] && skip.has(steps[i].id)) i += d;
      if (i < 0) {
        // 往回没有能看的了：改为往前找
        i = index + 1;
        while (steps[i] && skip.has(steps[i].id)) i += 1;
      }
      if (missing) setGone(skip);
      if (steps[i]) setIndex(i);
      else callbacks.current.onDone();
    },
    [gone, index, steps]
  );
  const moveRef = useRef(move);
  moveRef.current = move;
  const next = () => {
    step.act?.();
    move(1);
  };

  useEffect(() => {
    step.enter?.();
    setBox(null);
    if (!step.target) return;
    const started = Date.now();
    let frame = 0;
    let found: HTMLElement | null = null;
    const onClick = () => window.setTimeout(() => moveRef.current(1), 0);
    const watch = () => {
      if (!found?.isConnected || found.getClientRects().length === 0) {
        found?.removeEventListener('click', onClick);
        found = findTarget(step.target!);
        if (found) {
          found.scrollIntoView?.({ block: 'nearest', inline: 'center' });
          if (step.clickable) found.addEventListener('click', onClick);
        } else if (Date.now() - started > (step.optional ? 250 : FIND_MS)) {
          moveRef.current(dir.current, step.id);
          return;
        }
      }
      const now = found ? boxOf(found) : null;
      setBox((old) => (same(old, now) ? old : now));
      frame = window.requestAnimationFrame(watch);
    };
    watch();
    return () => {
      window.cancelAnimationFrame(frame);
      found?.removeEventListener('click', onClick);
    };
    // 只在换步骤时重来：steps 每次渲染都是新的，内容不变
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [index]);

  useEffect(() => {
    const on = () => setView({ w: window.innerWidth, h: window.innerHeight });
    window.addEventListener('resize', on);
    return () => window.removeEventListener('resize', on);
  }, []);

  const ready = !step.target || box !== null;
  useLayoutEffect(() => {
    const el = cardRef.current;
    if (!el) return;
    if (el.offsetWidth) setCardSize({ w: el.offsetWidth, h: el.offsetHeight });
    nextRef.current?.focus({ preventScroll: true });
  }, [index, ready, view.w]);

  const place = box ? placeCard(box, cardSize, view) : { side: 'center' as Side, x: (view.w - cardSize.w) / 2, y: Math.max(EDGE, (view.h - cardSize.h) / 2) };
  const path = box ? arrowPath(place.side, box, { x: place.x, y: place.y, ...cardSize }) : null;
  const last = pos === total.length - 1;

  return (
    <div
      className="guide"
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.stopPropagation();
          onSkip();
        } else if (e.key === 'ArrowRight') next();
        else if (e.key === 'ArrowLeft' && pos > 0) move(-1);
        else if (e.key === 'Tab') {
          // 焦点留在卡片里，不会跑到压暗的页面上
          const all = [...(cardRef.current?.querySelectorAll<HTMLButtonElement>('button') ?? [])];
          const i = all.indexOf(document.activeElement as HTMLButtonElement);
          e.preventDefault();
          all[(i + (e.shiftKey ? -1 : 1) + all.length) % all.length]?.focus();
        }
      }}
    >
      {box ? (
        <>
          {/* 四块挡板围住目标：只有高亮的地方点得到 */}
          <div className="guide-block" style={{ left: 0, top: 0, right: 0, height: box.y }} />
          <div className="guide-block" style={{ left: 0, top: box.y + box.h, right: 0, bottom: 0 }} />
          <div className="guide-block" style={{ left: 0, top: box.y, width: box.x, height: box.h }} />
          <div className="guide-block" style={{ left: box.x + box.w, top: box.y, right: 0, height: box.h }} />
          {!step.clickable && <div className="guide-block" style={{ left: box.x, top: box.y, width: box.w, height: box.h }} />}
          <div className="guide-hole" style={{ transform: `translate(${box.x}px, ${box.y}px)`, width: box.w, height: box.h }} />
        </>
      ) : (
        <div className="guide-block guide-shade" style={{ inset: 0 }} />
      )}
      {path && (
        <svg className="guide-arrow" key={`${step.id}:${place.side}`} aria-hidden="true">
          <defs>
            <marker id="guide-tip" viewBox="0 0 12 12" refX="9" refY="6" markerWidth="12" markerHeight="12" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M2 1.5 L9.5 6 L2 10.5" />
            </marker>
          </defs>
          <path className="guide-line" d={path} pathLength={1} />
          <path className="guide-tip" d={path} markerEnd="url(#guide-tip)" />
        </svg>
      )}
      {ready && (
        <div
          key={step.id}
          ref={cardRef}
          className={`guide-card${step.art ? ' wide' : ''}`}
          role="dialog"
          aria-modal="true"
          aria-labelledby="guide-title"
          aria-describedby="guide-body"
          style={{ left: place.x, top: place.y }}
        >
          {step.art === 'flow' && <FlowArt />}
          <div className="guide-text">
            <h2 id="guide-title">{step.title}</h2>
            <p id="guide-body">{step.body}</p>
          </div>
          <div className="guide-foot">
            {total.length > 1 && !step.art && (
              <span className="guide-dots" role="img" aria-label={`第 ${pos + 1} 步，共 ${total.length} 步`}>
                {total.map((s, i) => (
                  <i key={s.id} className={i === pos ? 'on' : i < pos ? 'past' : undefined} />
                ))}
                <b className="num">
                  {pos + 1} / {total.length}
                </b>
              </span>
            )}
            <span className="guide-actions">
              {!last && (
                <button type="button" className="btn ghost" onClick={onSkip}>
                  跳过
                </button>
              )}
              {pos > 0 && (
                <button type="button" className="btn ghost" onClick={() => move(-1)}>
                  上一步
                </button>
              )}
              <button ref={nextRef} type="button" className="btn primary" onClick={next}>
                {step.nextLabel ?? (last ? '知道了' : '下一步')}
                {(step.art || step.act) && <ArrowRight size={14} aria-hidden="true" />}
              </button>
            </span>
          </div>
        </div>
      )}
    </div>
  );
}

/** 顶栏的问号：重看教程。 */
export function HelpMenu({ onStart, onPage }: { onStart: () => void; onPage?: () => void }) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (!open) return;
    rootRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus();
    const onDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);
  const pick = (fn: () => void) => {
    setOpen(false);
    btnRef.current?.focus();
    fn();
  };
  return (
    <div className="user-menu" ref={rootRef}>
      <button
        ref={btnRef}
        type="button"
        className="icon-btn"
        data-guide="help"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="新手教程"
        title="新手教程"
        onClick={() => setOpen((v) => !v)}
      >
        <CircleHelp size={16} />
      </button>
      {open && (
        <div
          className="menu"
          role="menu"
          aria-label="新手教程"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.preventDefault();
              setOpen(false);
              btnRef.current?.focus();
            } else if (e.key === 'Tab') setOpen(false);
            else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
              e.preventDefault();
              const all = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')];
              const i = all.indexOf(document.activeElement as HTMLButtonElement);
              all[(i + (e.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length]?.focus();
            }
          }}
        >
          {onPage && (
            <button type="button" role="menuitem" className="menu-item" onClick={() => pick(onPage)}>
              <span className="user-text">这一页怎么用</span>
            </button>
          )}
          <button type="button" role="menuitem" className="menu-item" onClick={() => pick(onStart)}>
            <span className="user-text">从头看一遍教程</span>
          </button>
        </div>
      )}
    </div>
  );
}
