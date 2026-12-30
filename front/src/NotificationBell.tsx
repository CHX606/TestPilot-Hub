import { useEffect, useRef, useState } from 'react';
import { Bell } from 'lucide-react';
import { timeAgo } from './format';
import type { HubNotification as NotificationItem } from './types';

/** 顶栏提醒：待评审的套件、评审结果、待采纳的脚本修复。 */
export function NotificationBell({
  items,
  unread,
  onOpenItem,
  onReadAll,
}: {
  items: NotificationItem[];
  unread: number;
  onOpenItem: (n: NotificationItem) => void;
  onReadAll: () => void;
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const btnRef = useRef<HTMLButtonElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    listRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus();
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

  return (
    <div className="user-menu" ref={rootRef}>
      <button
        ref={btnRef}
        type="button"
        className="icon-btn bell"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={unread ? `提醒，${unread} 条未读` : '提醒'}
        title="提醒"
        onClick={() => setOpen((v) => !v)}
      >
        <Bell size={16} />
        {unread > 0 && <span className="bell-dot num">{unread > 99 ? '99+' : unread}</span>}
      </button>
      {open && (
        <div
          ref={listRef}
          className="menu notif-menu"
          role="menu"
          aria-label="提醒"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.preventDefault();
              close();
            } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
              e.preventDefault();
              const all = Array.from(listRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []);
              const i = all.indexOf(document.activeElement as HTMLButtonElement);
              all[(i + (e.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length]?.focus();
            } else if (e.key === 'Tab') {
              setOpen(false);
            }
          }}
        >
          <div className="notif-head">
            <span>提醒</span>
            {unread > 0 && (
              <button type="button" role="menuitem" className="link" onClick={onReadAll}>
                全部已读
              </button>
            )}
          </div>
          {items.length === 0 ? (
            <div className="notif-empty muted">没有提醒</div>
          ) : (
            <div className="notif-list">
              {items.map((n) => (
                <button
                  key={n.notification_id}
                  type="button"
                  role="menuitem"
                  className="notif-item"
                  data-unread={!n.read_at || undefined}
                  onClick={() => {
                    setOpen(false);
                    onOpenItem(n);
                  }}
                >
                  <span className="notif-dot" aria-hidden="true" />
                  <span className="notif-text">
                    <span className="notif-title">{n.title}</span>
                    {n.body && <span className="notif-body">{n.body}</span>}
                  </span>
                  <span className="notif-time muted">{timeAgo(n.created_at)}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
