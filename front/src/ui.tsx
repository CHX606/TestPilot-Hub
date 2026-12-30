import { useEffect, useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, FileCode2, FilePlus2 } from 'lucide-react';
import type { Tone } from './format';

export interface FileDiffItem {
  path: string;
  is_new: boolean;
  added_lines: number;
  removed_lines: number;
  unified_diff: string;
}

const initials = (name: string) => name.trim().charAt(0).toUpperCase() || '?';

export function StatusPill({
  status,
  map,
}: {
  status: string;
  map: Record<string, { label: string; tone: Tone }>;
}) {
  const s = map[status] ?? { label: status, tone: 'neutral' as Tone };
  return (
    <span className={`pill tone-${s.tone}`} data-status={status}>
      <span className={`dot${s.tone === 'active' ? ' pulse' : ''}`} aria-hidden="true" />
      {s.label}
    </span>
  );
}

export function Avatar({ name, size = 22 }: { name: string; size?: number }) {
  // 同一个人每次都是同一种底色
  const hue = useMemo(() => {
    let h = 0;
    for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) % 360;
    return h;
  }, [name]);
  return (
    <span
      className="avatar"
      style={{ width: size, height: size, fontSize: size * 0.46, ['--avatar-hue' as string]: hue }}
      aria-hidden="true"
    >
      {initials(name)}
    </span>
  );
}

export function useMediaQuery(query: string): boolean {
  const get = () => (typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(query).matches : false);
  const [matches, setMatches] = useState(get);
  useEffect(() => {
    if (!window.matchMedia) return;
    const mq = window.matchMedia(query);
    const on = () => setMatches(mq.matches);
    on();
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, [query]);
  return matches;
}

type DiffRow = { kind: 'hunk' | 'add' | 'del' | 'ctx'; oldNo?: number; newNo?: number; text: string };

/** 按 @@ -a,b +c,d @@ 头推算每行在旧文件、新文件中的行号。 */
export function parseUnifiedDiff(diff: string): DiffRow[] {
  const rows: DiffRow[] = [];
  let o = 0;
  let n = 0;
  for (const ln of (diff || '').split('\n')) {
    if (ln.startsWith('+++') || ln.startsWith('---')) continue;
    const h = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/.exec(ln);
    if (h) {
      o = Number(h[1]);
      n = Number(h[2]);
      rows.push({ kind: 'hunk', text: ln });
    } else if (ln.startsWith('+')) {
      rows.push({ kind: 'add', newNo: n++, text: ln.slice(1) });
    } else if (ln.startsWith('-')) {
      rows.push({ kind: 'del', oldNo: o++, text: ln.slice(1) });
    } else if (ln.startsWith('\\')) {
      continue;
    } else if (ln !== '' || rows.length) {
      rows.push({ kind: 'ctx', oldNo: o++, newNo: n++, text: ln.startsWith(' ') ? ln.slice(1) : ln });
    }
  }
  // 末尾的空上下文行是 split 产生的
  while (rows.length && rows[rows.length - 1].kind === 'ctx' && rows[rows.length - 1].text === '') rows.pop();
  return rows;
}

const MARK = { add: '+', del: '−', ctx: ' ', hunk: '' } as const;

export function FileDiff({ file, defaultOpen = true }: { file: FileDiffItem; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const rows = useMemo(() => parseUnifiedDiff(file.unified_diff), [file.unified_diff]);
  return (
    <section className="file-diff">
      <button type="button" className="file-diff-head" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        {file.is_new ? <FilePlus2 size={14} /> : <FileCode2 size={14} />}
        <span className="mono file-path">{file.path}</span>
        {file.is_new && <span className="tag">新文件</span>}
        <span className="diff-stat mono">
          <span className="add-n">+{file.added_lines}</span>
          <span className="del-n">−{file.removed_lines}</span>
        </span>
      </button>
      {open && (
        <div className="diff-body mono" role="region" aria-label={`${file.path} 的改动`}>
          {rows.map((r, i) =>
            r.kind === 'hunk' ? (
              <div key={i} className="dl hunk">
                {r.text}
              </div>
            ) : (
              <div key={i} className={`dl ${r.kind}`}>
                <span className="ln">{r.newNo ?? r.oldNo ?? ''}</span>
                <span className="mk" aria-hidden="true">
                  {MARK[r.kind]}
                </span>
                <span className="code">{r.text || ' '}</span>
              </div>
            )
          )}
        </div>
      )}
    </section>
  );
}

export function Empty({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="empty">
      <strong>{title}</strong>
      {children && <div className="empty-body">{children}</div>}
    </div>
  );
}
