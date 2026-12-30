import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown, Settings2 } from 'lucide-react';
import type { SystemItem } from './api';

/** 左上角：正在测哪个系统，绿点连得上、红点连不上。点开往下展开，列出存过的系统，点一个就切过去。 */
export function SystemPicker({ items, current, reachable, onPick, onManage }: {
  items: SystemItem[];
  current: string;
  reachable: boolean;
  onPick: (s: SystemItem) => void;
  onManage: () => void;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => !box.current?.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    document.addEventListener('mousedown', away);
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('mousedown', away);
      document.removeEventListener('keydown', esc);
    };
  }, [open]);
  const now = items.find((x) => x.id === current);
  if (!now) return null;
  return (
    <div className="rail-target" ref={box} data-open={open || undefined}>
      <button type="button" className="rail-now" aria-expanded={open} aria-label={`正在测${now.name}，${reachable ? '连得上' : '连不上'}`} title={`${now.url}${reachable ? '' : '（连不上）'}`} onClick={() => setOpen((v) => !v)}>
        <span className={reachable ? 'rail-dot' : 'rail-dot bad'} aria-hidden="true" />
        <span className="rail-name">{now.name}</span>
        <ChevronDown size={14} aria-hidden="true" />
      </button>
      {open && (
        <div className="rail-systems">
          <ul aria-label="切换系统">
            {items.map((s) => (
              <li key={s.id}>
                <button type="button" aria-current={s.id === current || undefined} title={s.url} onClick={() => { setOpen(false); if (s.id !== current) onPick(s); }}>
                  <span className="rail-name">{s.name}</span>
                  {s.id === current && <Check size={14} aria-hidden="true" />}
                </button>
              </li>
            ))}
          </ul>
          <button type="button" className="rail-manage" onClick={() => { setOpen(false); onManage(); }}><Settings2 size={14} aria-hidden="true" />管理系统</button>
        </div>
      )}
    </div>
  );
}
