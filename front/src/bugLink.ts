import { useEffect, useRef, useState } from 'react';
import { grow } from './grow';

/** 每个问题都有自己的网址：能发给同事，浏览器的后退也管用 */
const inUrl = () => /^#bug=([\w-]+)$/.exec(window.location.hash)?.[1] ?? '';
const here = () => window.location.pathname + window.location.search;
export const bugUrl = (id: string) => `${window.location.origin}${here()}#bug=${id}`;

/** 空字符串是关掉。一条接一条翻的时候用 replace，免得后退要按很多次 */
export function openBug(id: string, replace = false) {
  if (id === inUrl()) return;
  window.history[replace || !id ? 'replaceState' : 'pushState'](null, '', id ? `#bug=${id}` : here());
  window.dispatchEvent(new Event('hashchange'));
}

export function useOpenBug(): string {
  const [id, setId] = useState(inUrl);
  const shown = useRef(id);
  useEffect(() => {
    const sync = () => {
      const [was, now] = [shown.current, inUrl()];
      if (was === now) return;
      shown.current = now;
      if (was && now) setId(now); // 一条接一条翻，不用来回放大缩小
      else grow(`[data-bug="${was || now}"]`, Boolean(now), () => setId(now));
    };
    sync();
    window.addEventListener('hashchange', sync);
    window.addEventListener('popstate', sync);
    return () => {
      window.removeEventListener('hashchange', sync);
      window.removeEventListener('popstate', sync);
    };
  }, []);
  return id;
}
