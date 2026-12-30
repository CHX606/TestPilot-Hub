import { useEffect, useRef, useState } from 'react';
import { Check, ChevronDown } from 'lucide-react';

/** 自绘的下拉选择：替代系统自带的 select，样式和账号菜单一致。 */
export function Picker<T extends string>({
  value,
  options,
  onChange,
  label,
  disabled = false,
  title,
  id,
  showLabel = false,
}: {
  value: T;
  options: Array<{ value: T; label: string }>;
  onChange: (v: T) => void;
  label: string;
  disabled?: boolean;
  title?: string;
  id?: string;
  /** 光看选中的值看不出是什么时，把名字也写上 */
  showLabel?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [up, setUp] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const items = listRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]');
    const cur = Array.from(items ?? []).find((b) => b.getAttribute('aria-checked') === 'true');
    (cur ?? items?.[0])?.focus();
    const onDown = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const close = () => {
    setOpen(false);
    btnRef.current?.focus();
  };

  const move = (dir: 1 | -1) => {
    const items = Array.from(listRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]') ?? []);
    const i = items.indexOf(document.activeElement as HTMLButtonElement);
    items[(i + dir + items.length) % items.length]?.focus();
  };

  const current = options.find((o) => o.value === value);

  return (
    <div className="picker" ref={rootRef}>
      <button
        ref={btnRef}
        id={id}
        type="button"
        className="picker-btn"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={`${label}：${current?.label ?? ''}`}
        disabled={disabled}
        title={title}
        onClick={(e) => {
          setUp(window.innerHeight - e.currentTarget.getBoundingClientRect().bottom < 260); // 下面放不下就往上弹
          setOpen((v) => !v);
        }}
      >
        <span>{showLabel && <span className="muted">{label} </span>}{current?.label}</span>
        <ChevronDown size={14} aria-hidden="true" className={`user-chev${open ? ' open' : ''}`} />
      </button>
      {open && (
        <div
          ref={listRef}
          className={`menu picker-menu${up ? ' up' : ''}`}
          role="menu"
          aria-label={label}
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.preventDefault();
              close();
            } else if (e.key === 'ArrowDown') {
              e.preventDefault();
              move(1);
            } else if (e.key === 'ArrowUp') {
              e.preventDefault();
              move(-1);
            } else if (e.key === 'Tab') {
              setOpen(false);
            }
          }}
        >
          {options.map((o) => (
            <button
              key={o.value}
              type="button"
              role="menuitemradio"
              aria-checked={o.value === value}
              className="menu-item"
              onClick={() => {
                close();
                if (o.value !== value) onChange(o.value);
              }}
            >
              <span className="user-text">{o.label}</span>
              {o.value === value && <Check size={14} className="menu-check" aria-hidden="true" />}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
