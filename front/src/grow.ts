import { flushSync } from 'react-dom';

const NAME = 'grow';
let marked: HTMLElement | null = null;
let latest: ViewTransition | undefined;

/** 同一刻只能有一个元素叫这个名字，不然浏览器会放弃整段动画 */
function mark(el: HTMLElement | null) {
  if (marked) marked.style.viewTransitionName = '';
  marked = el;
  if (el) el.style.viewTransitionName = NAME;
}

/**
 * 卡片放大铺满成整页，退回时缩回原来那张卡片。整页在样式里也叫 NAME，浏览器把同名的两个接成一段动画。
 * 不支持的浏览器、或者系统设了减少动画，就直接切换。
 */
export function grow(card: string, opening: boolean, change: () => void) {
  if (!document.startViewTransition || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return change();
  const find = () => document.querySelector<HTMLElement>(card);
  const root = document.documentElement;
  mark(opening ? find() : null);
  root.toggleAttribute('data-shrinking', !opening);
  const run = document.startViewTransition(() => {
    mark(null);
    flushSync(change);
    if (opening) return;
    find()?.scrollIntoView({ block: 'nearest' }); // 翻到了别的，退回来要看得到刚才那张
    mark(find());
  });
  latest = run;
  void run.finished.finally(() => {
    if (latest !== run) return; // 没放完又点了别的：收尾留给后面那段
    mark(null);
    root.removeAttribute('data-shrinking');
  });
}
