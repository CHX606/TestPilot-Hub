import { useEffect, useState } from 'react';
import { Plus } from 'lucide-react';
import { hubApi, type SystemItem, type TargetInput, type TargetProfile } from './api';
import { TargetForm } from './TargetForm';
import { StatusPill } from './ui';

const LINK = { on: { label: '正在测', tone: 'ok' as const }, off: { label: '连不上', tone: 'danger' as const } };

function Facts({ p }: { p: TargetProfile }) {
  const rows = [['网页', p.web_url], ['代码', p.code_dir], ['清理接口', p.cleanup_path]].filter(([, v]) => v);
  return (
    <dl className="target-facts">
      {rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd className="mono">{v}</dd></div>)}
      <div>
        <dt>测试角色</dt>
        <dd>
          <table className="target-roles"><tbody>
            {p.roles.map((r) => <tr key={r.role}><th scope="row" className="mono">{r.role}</th><td>{r.description}</td></tr>)}
          </tbody></table>
        </dd>
      </div>
    </dl>
  );
}

/** 存过的系统都在这里：正在测的摊开看配置，别的点一下就切过去。资料在知识库里管。 */
export function TargetSetup({ systems, current, canEdit, reachable, error, notify, onSwitch, onChanged }: {
  systems: SystemItem[];
  current: string;
  canEdit: boolean;
  reachable: boolean;
  error?: string;
  notify: (msg: string, tone?: 'danger') => void;
  onSwitch: (id: string, note: string, tone?: 'danger') => void;
  onChanged: () => void;
}) {
  const [profile, setProfile] = useState<TargetProfile | null>(null);
  const [doing, setDoing] = useState<'add' | 'edit' | 'remove' | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    hubApi.getTargetProfile().then(setProfile, (e: Error) => notify(`读取被测系统配置失败：${e.message}`, 'danger'));
  }, [notify]);

  const act = async (what: string, fn: () => Promise<void>) => {
    setBusy(true);
    try {
      await fn();
      setDoing(null);
    } catch (e) {
      notify(`${what}失败：${(e as Error).message}`, 'danger');
    } finally {
      setBusy(false);
    }
  };
  const after = (p: TargetProfile, next: string) => [p.login?.text || next, p.login?.ok === false ? 'danger' : undefined] as const;
  const add = (p: TargetInput) => act('保存', async () => {
    const made = await hubApi.addSystem(p);
    const [text, tone] = after(made, '接着到“知识库”上传它的文档');
    onSwitch(made.id, `已添加并切过来。${text}`, tone);
  });
  const edit = (p: TargetInput) => act('保存', async () => {
    const saved = await hubApi.saveTargetProfile(p);
    const [text, tone] = after(saved, '');
    setProfile(saved);
    notify(`已保存。${text}`, tone);
    onChanged();
  });
  const remove = () => act('删除', async () => {
    const left = await hubApi.removeTargetProfile();
    if (left.id !== current) return onSwitch(left.id, '已删除');
    setProfile(left);
    notify('已改回内置演示应用');
    onChanged();
  });

  if (!profile) return null;
  const removeText = current === 'default' ? '改回演示应用' : '删除';
  return (
    <section className="section" data-guide="target-setup">
      <div className="section-head">
        <h2>要测的系统 <span className="count">{systems.length}</span></h2>
        {canEdit && doing !== 'add' && <button type="button" className="btn" onClick={() => setDoing('add')}><Plus size={14} />添加系统</button>}
      </div>
      {doing === 'add' && <div className="panel"><TargetForm busy={busy} onSave={(p) => void add(p)} onCancel={() => setDoing(null)} /></div>}
      <ul className="systems">
        {systems.map((s) => (
          <li key={s.id} data-on={s.id === current || undefined}>
            <div className="system-row">
              <strong>{s.name}</strong>
              <span className="mono muted">{s.url}</span>
              {s.id === current ? <StatusPill status={reachable ? 'on' : 'off'} map={LINK} /> : <button type="button" className="btn" onClick={() => onSwitch(s.id, `已切到${s.name}`)}>切换</button>}
            </div>
            {s.id === current && (doing === 'edit' ? (
              <TargetForm from={profile} busy={busy} onSave={(p) => void edit(p)} onCancel={() => setDoing(null)} />
            ) : (
              <>
                {!reachable && <p className="danger-text small" title={error}>连不上这个地址，确认系统已经启动、地址没写错。<button type="button" className="link" onClick={onChanged}>重新检查</button></p>}
                <Facts p={profile} />
                {canEdit && profile.custom && (doing === 'remove' ? (
                  <div className="review-actions">
                    <span>{current === 'default' ? '填的地址和令牌会清掉' : '它的问题、套件和资料会一起看不到'}</span>
                    <button type="button" className="btn danger" disabled={busy} onClick={() => void remove()}>确认{removeText}</button>
                    <button type="button" className="btn ghost" onClick={() => setDoing(null)}>取消</button>
                  </div>
                ) : (
                  <div className="review-actions">
                    <button type="button" className="btn" onClick={() => setDoing('edit')}>修改</button>
                    <button type="button" className="btn ghost" onClick={() => setDoing('remove')}>{removeText}</button>
                  </div>
                ))}
              </>
            ))}
          </li>
        ))}
      </ul>
    </section>
  );
}
