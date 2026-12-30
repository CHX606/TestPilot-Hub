import { Check, CircleAlert, X } from 'lucide-react';

const LINE = /^(通过|复发|没修好|没测成) (BUG-\w+) (.*)$/;
const TONE: Record<string, string> = { 通过: 'ok', 没测成: 'attention' };

/** “Bug 复查”跑完的结果：一个 bug 一行，有问题的排前面，点开就是那个 bug。 */
export function BugRun({ output, onOpenBug }: { output: string; onOpenBug: (id: string) => void }) {
  const rows = output.split('\n').map((x) => LINE.exec(x)).filter((m) => m !== null);
  const sorted = [...rows.filter((m) => m[1] !== '通过'), ...rows.filter((m) => m[1] === '通过')];
  return (
    <ul className="bug-run">
      {sorted.map(([, state, id, text]) => (
        <li key={id}>
          <button type="button" onClick={() => onOpenBug(id)}>
            <span className="bug-run-state" data-tone={TONE[state] ?? 'danger'}>
              {state === '通过' ? <Check size={14} /> : state === '没测成' ? <CircleAlert size={14} /> : <X size={14} />}{state}
            </span>
            <span>{text}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}
