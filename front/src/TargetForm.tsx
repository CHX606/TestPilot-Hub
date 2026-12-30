import { useState } from 'react';
import { Loader2, Plus, Trash2 } from 'lucide-react';
import type { TargetInput, TargetProfile } from './api';

type RoleRow = { role: string; description: string; token: string; has_token: boolean; username: string; password: string; has_password: boolean };
const BLANK: RoleRow = { role: '', description: '', token: '', has_token: false, username: '', password: '', has_password: false };
const STARTERS: RoleRow[] = [
  { ...BLANK, role: 'member', description: '普通成员（主测角色）' },
  { ...BLANK, role: 'other_member', description: '另一个普通成员，用来测“不能看/改别人的数据”' },
  { ...BLANK, role: 'admin', description: '管理员' },
];

/** 填一个系统：地址、测试角色和令牌。from 是要修改的那个，不给就是新加。 */
export function TargetForm({ from, busy, onSave, onCancel }: { from?: TargetProfile; busy: boolean; onSave: (p: TargetInput) => void; onCancel: () => void }) {
  const [name, setName] = useState(from?.name ?? '');
  const [baseUrl, setBaseUrl] = useState(from?.base_url ?? '');
  const [cleanup, setCleanup] = useState(from?.cleanup_path ?? '');
  const [webUrl, setWebUrl] = useState(from?.web_url ?? '');
  const [codeDir, setCodeDir] = useState(from?.code_dir ?? '');
  const [rows, setRows] = useState<RoleRow[]>(from ? from.roles.map((r) => ({ ...r, token: '', password: '' })) : STARTERS);
  const submit = () =>
    onSave({
      name: name.trim(),
      base_url: baseUrl.trim(),
      cleanup_path: cleanup.trim(),
      web_url: webUrl.trim(),
      code_dir: codeDir.trim(),
      roles: rows.map((r) => ({ role: r.role.trim(), description: r.description.trim(), token: r.token.trim(), username: r.username.trim(), password: r.password.trim() })),
    });
  return (
    <form className="target-form" onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <div className="field">
        <label htmlFor="tg-name">名字</label>
        <input id="tg-name" autoFocus maxLength={40} placeholder="比如：商城后台。不填就显示地址" value={name} onChange={(e) => setName(e.target.value)} />
      </div>
      <div className="field">
        <label htmlFor="tg-url">地址</label>
        <input
          id="tg-url"
          className="mono"
          required
          placeholder="https://test.example.com"
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor="tg-web">网页地址（可选）</label>
        <input id="tg-web" className="mono" placeholder="https://test.example.com" value={webUrl} onChange={(e) => setWebUrl(e.target.value)} />
        <p className="muted small">填了才能让 AI 打开浏览器测网页，平时用哪个网址登录就填哪个。</p>
      </div>
      <div className="field">
        <label htmlFor="tg-code">代码目录（可选）</label>
        <input id="tg-code" className="mono" placeholder="D:\work\shop\backend" value={codeDir} onChange={(e) => setCodeDir(e.target.value)} />
        <p className="muted small">
          填了就能看代码找疑点，并指出 bug 在哪一行。只读，不会改你的代码；配置文件和测试代码不看，写死的密码会先遮住。相关的代码片段会发给你配置的大模型。
        </p>
      </div>
      <fieldset className="field">
        <legend>测试角色</legend>
        <p className="muted small">
          每个角色一个测试账号的登录令牌。只填令牌就行，平台会自己试出请求头怎么写；写法特别的可以填整行，比如 <span className="mono">X-API-Key: 令牌</span>。
          说明要写清这是什么人、能做什么，AI 靠这句话设计越权测试。第一个是主测角色。
        </p>
        {rows.map((r, i) => (
          <div key={i} className="role-row">
            <input
              aria-label="角色名"
              className="mono"
              placeholder="buyer"
              value={r.role}
              onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, role: e.target.value.toLowerCase() } : x)))}
            />
            <input
              aria-label="角色说明"
              placeholder="普通买家，只能看自己的订单"
              value={r.description}
              onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, description: e.target.value } : x)))}
            />
            <input
              aria-label="登录令牌"
              type="password"
              autoComplete="off"
              placeholder={r.has_token ? '已保存，不改就留空' : '登录令牌'}
              value={r.token}
              onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, token: e.target.value } : x)))}
            />
            {webUrl.trim() && (
              <span className="role-web">
                <input
                  aria-label="网页账号"
                  autoComplete="off"
                  placeholder="网页账号，没有就留空"
                  value={r.username}
                  onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, username: e.target.value } : x)))}
                />
                <input
                  aria-label="网页密码"
                  type="password"
                  autoComplete="new-password"
                  placeholder={r.has_password ? '已保存，不改就留空' : '网页密码'}
                  value={r.password}
                  onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, password: e.target.value } : x)))}
                />
              </span>
            )}
            <button
              type="button"
              className="btn ghost icon"
              aria-label="删掉这个角色"
              disabled={rows.length <= 1}
              onClick={() => setRows(rows.filter((_, j) => j !== i))}
            >
              <Trash2 size={14} />
            </button>
          </div>
        ))}
        <button
          type="button"
          className="btn ghost"
          onClick={() => setRows([...rows, BLANK])}
        >
          <Plus size={14} /> 加一个角色
        </button>
      </fieldset>
      <div className="field">
        <label htmlFor="tg-cleanup">清理接口（可选）</label>
        <input
          id="tg-cleanup"
          className="mono"
          placeholder="/api/test-support/cleanup/{prefix}"
          value={cleanup}
          onChange={(e) => setCleanup(e.target.value)}
        />
        <p className="muted small">
          测试造的数据都带本次运行的前缀。系统有按前缀删数据的接口就填上（会用 DELETE 调用），没有就留空。
        </p>
      </div>
      <div className="form-actions">
        <button type="button" className="btn ghost" onClick={onCancel}>取消</button>
        <button type="submit" className="btn primary" disabled={busy}>{busy && <Loader2 size={14} className="spin" />}保存</button>
      </div>
    </form>
  );
}
