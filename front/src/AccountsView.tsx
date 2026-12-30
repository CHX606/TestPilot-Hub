import { useCallback, useEffect, useState } from 'react';
import { Plus } from 'lucide-react';
import { hubApi } from './api';
import { ROLE_LABEL, personName, timeAgo } from './format';
import { InvitePanel } from './InvitePanel';
import { Picker } from './Picker';
import type { HubAccount, HubSecurityEvent } from './types';
import { Avatar, Empty } from './ui';

const FILTERS: Array<{ key: string; label: string; group?: string; outcome?: string }> = [
  { key: 'all', label: '全部' },
  { key: 'login', label: '登录', group: 'login' },
  { key: 'failed', label: '登录失败', group: 'login', outcome: 'failed' },
  { key: 'admin', label: '账号操作', group: 'admin' },
  { key: 'review', label: '评审与采纳', group: 'review' },
  { key: 'denied', label: '被拦截', group: 'denied' },
];

const REASON: Record<string, string> = {
  bad_credentials: '用户名或密码不对',
  locked: '输错太多次被锁定',
  disabled: '账号已停用',
};

function describe(e: HubSecurityEvent): string {
  const d = e.detail ?? {};
  const why = d.reason ? `（${REASON[String(d.reason)] ?? String(d.reason)}）` : '';
  switch (e.kind) {
    case 'login':
      return e.outcome === 'ok' ? '登录' : `登录失败${why}`;
    case 'logout':
      return '退出登录';
    case 'admin.user_add':
      return `开通了账号 ${e.target}（${ROLE_LABEL[String(d.role)] ?? ''}）`;
    case 'admin.role_change':
      return `把 ${e.target} 改为${ROLE_LABEL[String(d.to)] ?? String(d.to)}`;
    case 'admin.user_disable':
      return `停用了 ${e.target}`;
    case 'admin.user_enable':
      return `重新启用了 ${e.target}`;
    case 'admin.password_reset':
      return `重置了 ${e.target} 的密码`;
    case 'admin.invite_create':
      return `生成了邀请链接（${ROLE_LABEL[String(d.role)] ?? ''}，${String(d.days)} 天）`;
    case 'admin.invite_revoke':
      return '作废了一个邀请链接';
    case 'register_by_invite':
      return `通过邀请链接加入（${ROLE_LABEL[String(d.role)] ?? ''}）`;
    case 'password_change':
      return e.outcome === 'ok' ? '修改了自己的密码' : '改密码时原密码输错';
    case 'target_profile_update':
      return `把被测系统改为 ${e.target}`;
    case 'target_profile_reset':
      return '把被测系统改回了演示应用';
    case 'knowledge_upload':
      return `上传了资料 ${e.target}`;
    case 'hunt_start':
      return `让 AI 找 bug（${d.kind === 'web' ? '网页' : '接口'}）：${e.target}`;
    case 'finding_status':
      return `处理了问题 ${e.target}`;
    case 'finding_owner':
      return d.to ? `把问题 ${e.target} 指派给 ${personName(String(d.to))}` : `取消了问题 ${e.target} 的指派`;
    case 'finding_locate':
      return `让 AI 看代码定位问题 ${e.target}`;
    case 'sso_login':
      return e.outcome === 'ok' ? '用公司账号登录' : `公司账号登录失败${why}`;
    case 'maintenance.purge':
      return '系统自动清理了过期数据';
    case 'suite_review':
      return `${d.action === 'approve' ? '通过' : d.action === 'reject' ? '退回' : '停用'}了套件 ${e.target}`;
    case 'healing_review':
      return `${d.action === 'approve' ? '采纳' : '拒绝'}了脚本修复 ${e.target}`;
    case 'csrf_rejected':
      return `拦截了一次来源可疑的修改请求 ${e.target}`;
    default:
      return `${e.kind} ${e.target}`;
  }
}

type Pending = { id: string; kind: 'disable' | 'password' } | null;

/** 账号管理（测试负责人）：开通账号、改角色、停用 / 启用、重置密码，以及安全日志。 */
export function AccountsView({
  viewerId,
  ssoName,
  passwordLogin,
  notify,
}: {
  viewerId: string;
  passwordLogin: boolean;
  ssoName?: string;
  notify: (text: string, tone?: 'ok' | 'danger') => void;
}) {
  const [users, setUsers] = useState<HubAccount[] | null>(null);
  const [events, setEvents] = useState<HubSecurityEvent[]>([]);
  const [filter, setFilter] = useState('all');
  const [pending, setPending] = useState<Pending>(null);
  const [password, setPassword] = useState('');
  const [adding, setAdding] = useState<'invite' | 'manual' | null>(null);
  const [form, setForm] = useState({ user_id: '', display_name: '', role: 'tester', initial_password: '' });
  const [busy, setBusy] = useState(false);

  const loadEvents = useCallback(
    async (key: string) => {
      const f = FILTERS.find((x) => x.key === key) ?? FILTERS[0];
      try {
        setEvents((await hubApi.securityEvents({ group: f.group, outcome: f.outcome })).items ?? []);
      } catch (e) {
        notify(`读取安全日志失败：${(e as Error).message}`, 'danger');
      }
    },
    [notify]
  );

  useEffect(() => {
    hubApi
      .adminUsers()
      .then((r) => setUsers(r.items ?? []))
      .catch((e) => notify(`读取账号失败：${(e as Error).message}`, 'danger'));
  }, [notify]);

  useEffect(() => {
    void loadEvents(filter);
  }, [filter, loadEvents]);

  const act = async (fn: () => Promise<{ items: HubAccount[] }>, ok: string) => {
    setBusy(true);
    try {
      setUsers((await fn()).items ?? []);
      setPending(null);
      setPassword('');
      notify(ok);
      void loadEvents(filter);
      return true;
    } catch (e) {
      notify((e as Error).message, 'danger');
      return false;
    } finally {
      setBusy(false);
    }
  };

  if (!users) return null;
  const active = users.filter((u) => !u.disabled).length;

  return (
    <div className="page">
      <header className="page-head">
        <h1>账号管理</h1>
        <button
          type="button"
          className="btn primary"
          data-guide="invite"
          aria-expanded={Boolean(adding)}
          onClick={() => setAdding((v) => (v ? null : passwordLogin ? 'invite' : 'manual'))}
        >
          <Plus size={14} />
          {passwordLogin ? '邀请同事' : '开通账号'}
        </button>
      </header>

      <section className="section">
        <header className="section-head">
          <h2>
            账号 <span className="count">{active}</span>
            {users.length > active && <span className="muted count-note"> · 已停用 {users.length - active}</span>}
          </h2>
        </header>

        {adding === 'invite' && <InvitePanel notify={notify} onClose={() => setAdding(null)} onManual={() => setAdding('manual')} />}
        {adding === 'manual' && (
          <form
            className="memory-form"
            onSubmit={async (e) => {
              e.preventDefault();
              const payload = { ...form, initial_password: form.initial_password || undefined };
              if (await act(() => hubApi.adminAddUser(payload), `已开通 ${form.user_id}`)) {
                setAdding(null);
                setForm({ user_id: '', display_name: '', role: 'tester', initial_password: '' });
              }
            }}
          >
            <div className="field-row">
              <div className="field grow">
                <label htmlFor="acc-id">账号</label>
                <input
                  id="acc-id"
                  required
                  minLength={2}
                  pattern="[A-Za-z0-9_.\-]+"
                  autoComplete="off"
                  placeholder="qa_dan"
                  value={form.user_id}
                  onChange={(e) => setForm({ ...form, user_id: e.target.value })}
                />
              </div>
              <div className="field grow">
                <label htmlFor="acc-name">姓名</label>
                <input id="acc-name" value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} />
              </div>
              <fieldset className="field">
                <legend>角色</legend>
                <span className="versions" role="group" aria-label="角色">
                  {(['tester', 'lead'] as const).map((r) => (
                    <button key={r} type="button" aria-pressed={form.role === r} onClick={() => setForm({ ...form, role: r })}>
                      {ROLE_LABEL[r]}
                    </button>
                  ))}
                </span>
              </fieldset>
            </div>
            <div className="field">
              <label htmlFor="acc-pw">初始密码</label>
              <input
                id="acc-pw"
                type="password"
                required={!ssoName}
                minLength={8}
                autoComplete="new-password"
                placeholder={ssoName ? `至少 8 位；留空则用${ssoName}登录` : '至少 8 位'}
                value={form.initial_password}
                onChange={(e) => setForm({ ...form, initial_password: e.target.value })}
              />
            </div>
            <div className="form-actions">
              <button type="button" className="btn ghost" onClick={() => setAdding(null)}>
                取消
              </button>
              <button type="submit" className="btn primary" disabled={busy}>
                开通
              </button>
            </div>
          </form>
        )}

        <ul className="members">
          {users.map((u) => {
            const self = u.user_id === viewerId;
            return (
              <li key={u.user_id} className="member" data-disabled={u.disabled || undefined}>
                <Avatar name={u.display_name || u.user_id} size={30} />
                <div className="member-text">
                  <span className="member-name">
                    {u.display_name || u.user_id}
                    {self && <span className="muted"> · 我</span>}
                    {(self || u.disabled) && <span className="tag">{ROLE_LABEL[u.role] ?? u.role}</span>}
                    {u.auth_source === 'sso' && <span className="tag">公司账号</span>}
                    {u.disabled && <span className="tag tag-off">已停用</span>}
                  </span>
                  <span className="muted member-account">
                    <span className="mono">{u.user_id}</span> · {u.last_login_at ? `${timeAgo(u.last_login_at)}登录` : '从未登录'}
                  </span>
                </div>
                <div className="member-actions">
                  {pending?.id === u.user_id && pending.kind === 'disable' ? (
                    <>
                      <button
                        type="button"
                        className="btn danger"
                        disabled={busy}
                        onClick={() => void act(() => hubApi.adminDisable(u.user_id), `已停用 ${u.user_id}`)}
                      >
                        确认停用
                      </button>
                      <button type="button" className="btn ghost" onClick={() => setPending(null)}>
                        取消
                      </button>
                    </>
                  ) : pending?.id === u.user_id && pending.kind === 'password' ? (
                    <form
                      className="inline-form"
                      onSubmit={(e) => {
                        e.preventDefault();
                        void act(() => hubApi.adminResetPassword(u.user_id, password), `已重置 ${u.user_id} 的密码`);
                      }}
                    >
                      <input
                        type="password"
                        aria-label={`${u.user_id} 的新密码`}
                        autoComplete="new-password"
                        minLength={8}
                        required
                        placeholder="新密码，至少 8 位"
                        value={password}
                        onChange={(e) => setPassword(e.target.value)}
                      />
                      <button type="submit" className="btn primary" disabled={busy || password.length < 8}>
                        重置
                      </button>
                      <button type="button" className="btn ghost" onClick={() => setPending(null)}>
                        取消
                      </button>
                    </form>
                  ) : u.disabled ? (
                    <button
                      type="button"
                      className="btn ghost"
                      disabled={busy}
                      onClick={() => void act(() => hubApi.adminEnable(u.user_id), `已启用 ${u.user_id}`)}
                    >
                      启用
                    </button>
                  ) : (
                    !self && (
                      <>
                        <Picker
                          value={u.role}
                          label={`${u.display_name || u.user_id} 的角色`}
                          disabled={busy}
                          options={(['tester', 'lead'] as const).map((r) => ({ value: r, label: ROLE_LABEL[r] }))}
                          onChange={(r) => void act(() => hubApi.adminSetRole(u.user_id, r), `${u.display_name || u.user_id} 改为${ROLE_LABEL[r]}`)}
                        />
                        {u.auth_source !== 'sso' && (
                          <button
                            type="button"
                            className="btn ghost"
                            disabled={busy}
                            onClick={() => {
                              setPassword('');
                              setPending({ id: u.user_id, kind: 'password' });
                            }}
                          >
                            重置密码
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn ghost"
                          disabled={busy}
                          onClick={() => setPending({ id: u.user_id, kind: 'disable' })}
                        >
                          停用
                        </button>
                      </>
                    )
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </section>

      <section className="section">
        <header className="section-head">
          <h2>安全日志</h2>
          <span className="seg" role="group" aria-label="筛选安全日志">
            {FILTERS.map((f) => (
              <button key={f.key} type="button" aria-pressed={f.key === filter} onClick={() => setFilter(f.key)}>
                {f.label}
              </button>
            ))}
          </span>
        </header>
        {events.length === 0 ? (
          <Empty title="没有记录" />
        ) : (
          <ul className="audit sec-log">
            {events.map((e) => (
              <li key={e.event_id} data-outcome={e.outcome}>
                <span>
                  {e.user_id && <strong title={e.user_id}>{personName(e.user_id)}</strong>} {describe(e)}
                </span>
                <span className="muted num">
                  {e.ip || '—'} · {timeAgo(e.created_at)}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
