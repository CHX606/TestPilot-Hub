/** 复制到剪贴板。内网常用 http 部署，那时浏览器不给剪贴板接口，退回老办法 */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // 没授权剪贴板，走下面的办法
  }
  const el = document.createElement('textarea');
  el.value = text;
  el.style.position = 'fixed';
  el.style.opacity = '0';
  document.body.appendChild(el);
  el.select();
  const ok = document.execCommand?.('copy') ?? false;
  el.remove();
  return ok;
}
