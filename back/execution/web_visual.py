"""网页画面的测量：有没有被盖住、看不看得清、有没有被截断、图片出没出来。

AI 看截图负责发现，这里负责确认：量得出数字的才能当检查，重放时才有对错，不靠“看着别扭”。
"""

from __future__ import annotations

from typing import Any

MEASURES = {"contrast", "covered", "clipped", "loaded", "width", "height", "left", "top", "width_pct"}

# 页面里共用的量尺。el 是要量的元素
RULER = r"""
const rgba = (s) => { const m = (s.match(/[\d.]+/g) || []).map(Number); return m.length < 3 ? [0, 0, 0, 0] : [m[0], m[1], m[2], m[3] ?? 1]; };
const over = (a, b) => [0, 1, 2].map((i) => a[i] * a[3] + b[i] * (1 - a[3])).concat(1);
const light = (c) => { const [r, g, b] = c.map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
const contrast = (el) => {
  const layers = [];
  for (let e = el; e; e = e.parentElement) {
    const s = getComputedStyle(e);
    if (s.backgroundImage !== 'none') return null;  // 底下是图片或渐变，量不准就不下结论
    layers.push(rgba(s.backgroundColor));
  }
  const back = layers.reverse().reduce((under, c) => over(c, under), [255, 255, 255, 1]);
  const [a, b] = [light(over(rgba(getComputedStyle(el).color), back)), light(back)].sort((x, y) => y - x);
  return Math.round(((a + 0.05) / (b + 0.05)) * 100) / 100;
};
const textBox = (el) => { const g = document.createRange(); g.selectNodeContents(el); const t = g.getBoundingClientRect(); return t.width && t.height ? t : el.getBoundingClientRect(); };
const cover = (el) => {  // 被别的元素盖住的面积占百分之几，以及是谁盖的
  const r = textBox(el), n = 7;  // 只看文字占的地方：标签压住一小段字，按整行宽度算会被稀释
  let seen = 0, hidden = 0, by = null;
  for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) {
    const x = r.left + (r.width * (i + 0.5)) / n, y = r.top + (r.height * (j + 0.5)) / n;
    if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
    const top = document.elementFromPoint(x, y);
    seen++;
    if (top && !el.contains(top) && !top.contains(el)) { hidden++; by = top; }
  }
  return { pct: seen ? Math.round((hidden / seen) * 100) : 0, by };
};
const clipped = (el) => {  // 文字有没有显示不全
  const t = textBox(el);
  for (let e = el; e && e !== document.body; e = e.parentElement) {
    const s = getComputedStyle(e), b = e.getBoundingClientRect();
    if (/hidden|clip/.test(s.overflowX) && (t.right > b.right + 1 || t.left < b.left - 1)) return true;
    if (/hidden|clip/.test(s.overflowY) && (t.bottom > b.bottom + 2 || t.top < b.top - 2)) return true;
    if (/auto|scroll/.test(s.overflowX + s.overflowY)) return false;  // 能滚动就看得全
  }
  return false;
};
"""

MEASURE = "(el, what) => {" + RULER + r"""
  const r = el.getBoundingClientRect();
  if (what === 'contrast') return contrast(el);
  if (what === 'covered') { el.scrollIntoView({ block: 'nearest' }); return cover(el).pct; }
  if (what === 'clipped') return clipped(el);
  if (what === 'loaded') return el.tagName === 'IMG' ? el.complete && el.naturalWidth > 0 : null;
  if (what === 'width_pct') {  // 指着整个进度条时，量里面填充的那一段
    const bar = el.matches('[role=progressbar],[role=meter]') && el.firstElementChild ? el.firstElementChild : el;
    return Math.round((bar.getBoundingClientRect().width / bar.parentElement.getBoundingClientRect().width) * 100);
  }
  return Math.round(r[what]);
}"""

SCAN = "() => {" + RULER + r"""
  const out = [], name = (e) => (e.innerText || e.alt || e.getAttribute('aria-label') || e.tagName).trim().replace(/\s+/g, ' ').slice(0, 24);
  for (const img of document.images) if (img.offsetParent && img.complete && !img.naturalWidth) out.push(`图片没有显示出来：${img.alt || img.src.split('/').pop().slice(0, 40)}`);
  const leaves = [...document.body.querySelectorAll('*')].filter((e) => e.checkVisibility?.({ checkOpacity: true, checkVisibilityCSS: true })
    && [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())).slice(0, 400);
  for (const e of leaves) {
    const c = contrast(e), k = cover(e);
    if (c !== null && c < 2 && !e.closest('[disabled]')) out.push(`「${name(e)}」文字颜色和背景太接近（对比度 ${c}）`);
    if (k.pct >= 20 && k.by && !/fixed|sticky/.test(getComputedStyle(k.by).position) && !k.by.closest('dialog,[role=dialog]')) out.push(`「${name(e)}」被「${name(k.by)}」盖住了 ${k.pct}%`);
    if (clipped(e) && !e.closest('[title]')) out.push(`「${name(e)}」没有显示完整`);
  }
  return [...new Set(out)].slice(0, 6);
}"""


def measure(loc: Any, what: str) -> Any:
    return loc.evaluate(MEASURE, what)


def scan(page: Any) -> list[str]:
    """不用模型，先把明显的画面问题量一遍，当作线索告诉 AI；是不是 bug 由它对照文档判断。"""
    return page.evaluate(SCAN)
