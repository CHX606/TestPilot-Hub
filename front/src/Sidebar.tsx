import { BookOpen, Bug, FlaskConical, History, ListChecks, Server, Users, Users2 } from 'lucide-react';
import type { ReactNode } from 'react';
import type { View } from './guideSteps';

const ICONS: Partial<Record<View, typeof Bug>> = { bugs: Bug, suites: ListChecks, runs: History, knowledge: BookOpen, team: Users2, system: Server, accounts: Users };
export interface NavItem {
  id: View;
  label: string;
  todo?: number;
}

/** 左侧竖栏：在测哪个系统一直看得到，页面按用途分组。手机上导航落到屏幕底部。 */
export function Sidebar({ groups, view, onGo, system, tools }: {
  groups: Array<{ label: string; items: NavItem[] }>;
  view: View;
  onGo: (view: View) => void;
  system: ReactNode;
  tools: ReactNode;
}) {
  return (
    <aside className="rail">
      <div className="rail-top">
        <div className="rail-brand"><span className="brand-mark" aria-hidden="true"><FlaskConical size={15} strokeWidth={2.4} /></span>TestPilot</div>
        {system}
      </div>
      <nav className="rail-nav" aria-label="主导航">
        {groups.map((g) => (
          <div key={g.label} className="rail-group">
            <span className="rail-label">{g.label}</span>
            {g.items.map(({ id, label, todo }) => {
              const Icon = ICONS[id] ?? Bug;
              return (
                <button key={id} type="button" data-guide={`nav-${id}`} aria-current={view === id ? 'page' : undefined} onClick={() => onGo(id)}>
                  <Icon size={16} aria-hidden="true" />
                  <span>{label}</span>
                  {Boolean(todo) && <span className="rail-count">{todo}</span>}
                </button>
              );
            })}
          </div>
        ))}
      </nav>
      <div className="rail-tools">{tools}</div>
    </aside>
  );
}
