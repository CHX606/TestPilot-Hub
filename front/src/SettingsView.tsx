import { useState } from 'react';
import { hubApi } from './api';

/** 账号设置：改登录密码。改完别处的登录都会失效，当前页面不用重新登录。 */
export function SettingsView({ passwordLogin, notify }: { passwordLogin: boolean; notify: (text: string, tone?: 'ok' | 'danger') => void }) {
  const [old, setOld] = useState('');
  const [next, setNext] = useState('');
  const [again, setAgain] = useState('');
  const [busy, setBusy] = useState(false);
  const mismatch = Boolean(again) && next !== again;
  return (
    <div className="page">
      <header className="page-head">
        <h1>账号设置</h1>
      </header>
      <section className="section">
        <h2>登录密码</h2>
        {!passwordLogin ? (
          <p className="muted">你用公司账号登录，密码请在公司统一登录处修改。</p>
        ) : (
          <form
            className="pw-form"
            onSubmit={async (e) => {
              e.preventDefault();
              setBusy(true);
              try {
                await hubApi.changePassword(old, next);
                setOld('');
                setNext('');
                setAgain('');
                notify('密码已修改，其他设备需要重新登录');
              } catch (err) {
                notify((err as Error).message, 'danger');
              } finally {
                setBusy(false);
              }
            }}
          >
            <div className="field">
              <label htmlFor="pw-old">原密码</label>
              <input id="pw-old" type="password" autoComplete="current-password" required value={old} onChange={(e) => setOld(e.target.value)} />
            </div>
              <div className="field">
                <label htmlFor="pw-new">新密码（至少 8 位）</label>
                <input id="pw-new" type="password" autoComplete="new-password" required minLength={8} maxLength={200} value={next} onChange={(e) => setNext(e.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="pw-again">再输一次</label>
                <input id="pw-again" type="password" autoComplete="new-password" required value={again} onChange={(e) => setAgain(e.target.value)} />
              </div>
            {mismatch && <p className="login-error">两次输入的新密码不一样</p>}
            <div className="form-actions">
              <button type="submit" className="btn primary" disabled={busy || !old || next.length < 8 || next !== again}>
                修改密码
              </button>
            </div>
          </form>
        )}
      </section>
    </div>
  );
}
