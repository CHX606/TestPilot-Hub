import { useEffect, useState } from 'react';
import { FlaskConical, Loader2 } from 'lucide-react';
import { hubApi } from './api';
import type { HubUser, InviteInfo } from './api';
import { ROLE_DOES, ROLE_LABEL } from './format';
import { LoginSide } from './LoginSide';

/** 邀请令牌放在网址的 # 后面，不会发给服务器，也就不会留在访问日志里。 */
export function inviteUrl(token: string): string {
  return `${window.location.origin}/#invite=${token}`;
}

/** 取出网址里的令牌，并从地址栏抹掉。 */
export function takeInviteToken(): string | null {
  const m = /^#invite=([\w-]{10,100})$/.exec(window.location.hash);
  if (m) window.history.replaceState(null, '', window.location.pathname + window.location.search);
  return m?.[1] ?? null;
}

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** 同事点开邀请链接看到的页面：填名字、设密码，直接进来。 */
export function InvitePage({
  token,
  account,
  onJoined,
  onClose,
}: {
  token: string;
  /** 这个浏览器已经登录的人：不用再注册 */
  account: HubUser | null;
  onJoined: (user: HubUser) => void;
  onClose: () => void;
}) {
  const [info, setInfo] = useState<InviteInfo | null>(null);
  const [dead, setDead] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let gone = false;
    hubApi
      .lookInvite(token)
      .then((i) => !gone && setInfo(i))
      .catch((e) => !gone && setDead(errText(e)));
    return () => {
      gone = true;
    };
  }, [token]);

  const brand = (
    <div className="login-brand">
      <span className="brand-mark" aria-hidden="true">
        <FlaskConical size={15} strokeWidth={2.4} />
      </span>
      <span className="brand-name">TestPilot</span>
    </div>
  );

  if (dead || account) {
    return (
      <div className="login-page">
        <LoginSide />
        <div className="login-card">
          {brand}
          <h1>{account ? '你已经在团队里了' : '链接用不了'}</h1>
          <p className="muted invite-lead">{account ? `现在登录的是 ${account.display_name}，不用再注册。要给别人注册，请先退出登录。` : dead}</p>
          <button type="button" className="btn primary login-submit" onClick={onClose}>
            {account ? '进入 TestPilot' : '去登录'}
          </button>
        </div>
      </div>
    );
  }
  if (!info) return <div className="login-page" aria-busy="true" />;

  const ready = username.trim().length >= 2 && Boolean(name.trim()) && password.length >= 8;
  return (
    <div className="login-page">
      <LoginSide />
      <form
        className="login-card"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!ready) return;
          setBusy(true);
          setError(null);
          try {
            onJoined((await hubApi.registerByInvite({ token, username: username.trim(), display_name: name.trim(), password })).user);
          } catch (err) {
            setError(errText(err));
            setBusy(false);
          }
        }}
      >
        {brand}
        <h1>加入 TestPilot</h1>
        <p className="muted invite-lead">
          <strong>{info.inviter}</strong> 邀请你以<strong>{ROLE_LABEL[info.role]}</strong>的身份加入，{ROLE_DOES[info.role]}。
        </p>
        <div className="field">
          <label htmlFor="iv-name">你的名字</label>
          <input id="iv-name" autoFocus autoComplete="name" maxLength={60} placeholder="同事看到的名字，例如 李娜" value={name} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="iv-user">登录账号</label>
          <input id="iv-user" autoComplete="username" maxLength={64} placeholder="字母或数字，例如 lina" value={username} onChange={(e) => setUsername(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="iv-pass">设一个密码（至少 8 位）</label>
          <input id="iv-pass" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </div>
        {error && (
          <p className="login-error" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="btn primary login-submit" disabled={busy || !ready}>
          {busy && <Loader2 size={14} className="spin" />}
          加入
        </button>
        <div className="invite-switch">
          <button type="button" className="link" onClick={onClose}>
            我已经有账号
          </button>
        </div>
      </form>
    </div>
  );
}
