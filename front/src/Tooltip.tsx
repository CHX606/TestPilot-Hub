import { useEffect, useLayoutEffect, useRef, useState } from 'react';

const DELAY = 350;
const GAP = 8;
const EDGE = 8;

/**
 * 全站统一的悬浮提示：各处照常写 title，这里接管显示，换掉系统自带的那个小白条。
 * 显示期间把 title 临时摘掉（不然系统的会一起冒出来），移开就放回去，读屏软件不受影响。
 */
export function Tooltip() {
  const [tip, setTip] = useState<{ text: string; box: DOMRect } | null>(null);
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    let el: Element | null = null;
    let text = '';
    let timer = 0;
    const leave = () => {
      window.clearTimeout(timer);
      // 期间内容更新过的，以新的为准
      if (el && !el.hasAttribute('title')) el.setAttribute('title', text);
      el = null;
      setTip(null);
    };
    const enter = (target: EventTarget | null) => {
      const next = target instanceof Element ? target.closest('[title]') : null;
      if (el && target instanceof Node && el.contains(target)) return;
      leave();
      if (!next?.getAttribute('title')?.trim()) return;
      el = next;
      text = next.getAttribute('title')!;
      next.removeAttribute('title');
      timer = window.setTimeout(() => {
        if (el?.isConnected) setTip({ text, box: el.getBoundingClientRect() });
      }, DELAY);
    };
    const over = (e: PointerEvent) => {
      if (e.pointerType !== 'touch') enter(e.target); // 手机上点一下就弹提示反而碍事
    };
    const out = (e: PointerEvent) => {
      if (!e.relatedTarget) leave();
    };
    document.addEventListener('pointerover', over);
    document.addEventListener('pointerout', out);
    document.addEventListener('pointerdown', leave, true);
    document.addEventListener('keydown', leave, true);
    window.addEventListener('scroll', leave, true);
    return () => {
      leave();
      document.removeEventListener('pointerover', over);
      document.removeEventListener('pointerout', out);
      document.removeEventListener('pointerdown', leave, true);
      document.removeEventListener('keydown', leave, true);
      window.removeEventListener('scroll', leave, true);
    };
  }, []);

  useLayoutEffect(() => {
    if (!tip || !ref.current) return setPos(null);
    const { offsetWidth: w, offsetHeight: h } = ref.current;
    const below = tip.box.bottom + GAP;
    setPos({
      x: Math.max(EDGE, Math.min(tip.box.left + tip.box.width / 2 - w / 2, window.innerWidth - w - EDGE)),
      y: below + h + EDGE > window.innerHeight ? Math.max(EDGE, tip.box.top - GAP - h) : below,
    });
  }, [tip]);

  if (!tip) return null;
  return (
    <div ref={ref} className="tooltip" aria-hidden="true" style={pos ? { left: pos.x, top: pos.y } : { visibility: 'hidden' }}>
      {tip.text}
    </div>
  );
}
