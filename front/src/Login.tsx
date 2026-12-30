import { useEffect, useState } from 'react';
import { Building2, FlaskConical, Loader2 } from 'lucide-react';
import { ssoStartUrl } from './api';
import type { AuthMethods } from './api';
import { LoginSide } from './LoginSide';

export function Login({
  methods,
  initialError = null,
  onLogin,
}: {
  methods: AuthMethods;
  initialError?: string | null;
  onLogin: (username: string, password: string) => Promise<string | null>;
}) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(initialError);
  const [busy, setBusy] = useState(false);
  const [leaving, setLeaving] = useState(false);

  useEffect(() => setError(initialError), [initialError]);

  const sso = methods.sso;

  return (
    <div className="login-page">
      <LoginSide />
      <form
        className="login-card"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!username.trim() || !password) return;
          setBusy(true);
          setError(await onLogin(username.trim(), password));
          setBusy(false);
        }}
      >
        <div className="login-brand">
          <span className="brand-mark" aria-hidden="true">
            <FlaskConical size={15} strokeWidth={2.4} />
          </span>
          <span className="brand-name">TestPilot</span>
        </div>
        <h1>登录</h1>
        {sso && (
          <a
            className="btn primary login-submit login-sso"
            href={ssoStartUrl(window.location.pathname + window.location.search)}
            aria-disabled={leaving || undefined}
            onClick={() => setLeaving(true)}
          >
            {leaving ? <Loader2 size={14} className="spin" /> : <Building2 size={14} />}
            使用{sso.name}登录
          </a>
        )}
        {sso && methods.password && (
          <div className="login-or" aria-hidden="true">
            <span>或用本地账号</span>
          </div>
        )}
        {methods.password && (
          <>
            <div className="field">
              <label htmlFor="login-user">用户名</label>
              <input
                id="login-user"
                autoComplete="username"
                autoFocus={!sso}
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </div>
            <div className="field">
              <label htmlFor="login-pass">密码</label>
              <input
                id="login-pass"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </div>
          </>
        )}
        {error && (
          <p className="login-error" role="alert">
            {error}
          </p>
        )}
        {methods.password && (
          <button
            type="submit"
            className={`btn ${sso ? '' : 'primary'} login-submit`}
            disabled={busy || !username.trim() || !password}
          >
            {busy && <Loader2 size={14} className="spin" />}
            登录
          </button>
        )}
      </form>
    </div>
  );
}
