import { useEffect, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { hubApi } from './api';
import type { HubRole, InviteItem } from './api';
import { copyText } from './clipboard';
import { ROLE_DOES, ROLE_LABEL, personName, timeAgo } from './format';
import { inviteUrl } from './InvitePage';
import { Picker } from './Picker';

const ROLES = (['tester', 'lead'] as const).map((value) => ({ value: value as HubRole, label: ROLE_LABEL[value] }));
const DAYS = ['1', '7', '30'].map((value) => ({ value, label: `${value} 天` }));
const USES = [
  { value: '0', label: '不限人数' },
  { value: '1', label: '只能 1 个人用' },
];

function left(iso: string): string {
  const h = (Date.parse(iso) - Date.now()) / 3_600_000;
  return h >= 24 ? `${Math.round(h / 24)} 天后过期` : h >= 1 ? `${Math.round(h)} 小时后过期` : '不到 1 小时过期';
}

/** 生成邀请链接，发给同事自己注册加入。 */
export function InvitePanel({
  notify,
  onClose,
  onManual,
}: {
  notify: (text: string, tone?: 'ok' | 'danger') => void;
  onClose: () => void;
  /** 改成手动开账号 */
  onManual: () => void;
}) {
  const [role, setRole] = useState<HubRole>('tester');
  const [days, setDays] = useState('7');
  const [uses, setUses] = useState('0');
  const [items, setItems] = useState<InviteItem[]>([]);
  const [made, setMade] = useState<{ id: string; url: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    hubApi
      .invites()
      .then((r) => setItems(r.items ?? []))
      .catch((e) => notify(`读取邀请链接失败：${(e as Error).message}`, 'danger'));
  }, [notify]);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      notify((e as Error).message, 'danger');
    } finally {
      setBusy(false);
    }
  };
  const copy = async (url: string) => {
    if (await copyText(url)) {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } else notify('没能复制，请选中链接手动复制', 'danger');
  };

  return (
    <div className="memory-form invite-panel">
      <div>
        <strong>发个链接，让同事自己加入</strong>
        <p className="muted form-hint">对方点开后自己填名字、设密码，马上就能用。</p>
      </div>
      <div className="invite-options">
        <Picker label="加入后的角色" value={role} options={ROLES} onChange={setRole} />
        <Picker label="有效期" value={days} options={DAYS} onChange={setDays} />
        <Picker label="可用人数" value={uses} options={USES} onChange={setUses} />
        <button
          type="button"
          className="btn primary"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              const r = await hubApi.createInvite({ role, days: Number(days), max_uses: Number(uses) });
              setMade({ id: r.invite_id, url: inviteUrl(r.token) });
              setItems(r.items);
            })
          }
        >
          生成链接
        </button>
      </div>
      <p className="muted form-hint">
        {ROLE_LABEL[role]}：{ROLE_DOES[role]}。
      </p>
      {made && (
        <div className="invite-made">
          <input aria-label="邀请链接" readOnly className="mono" value={made.url} onFocus={(e) => e.target.select()} />
          <button type="button" className="btn" onClick={() => void copy(made.url)}>
            {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
            <span aria-live="polite">{copied ? '已复制' : '复制'}</span>
          </button>
          <p className="muted form-hint">离开这一页后就看不到完整链接了，忘了复制可以再生成一个。</p>
        </div>
      )}
      {items.length > 0 && (
        <ul className="invite-list" aria-label="还能用的链接">
          {items.map((i) => (
            <li key={i.invite_id}>
              <span>
                {ROLE_LABEL[i.role]}
                <span className="muted">
                  {' '}
                  · {i.uses ? `${i.uses} 人已加入` : '还没人用'}
                  {i.max_uses === 1 && '，只能 1 个人用'} · {left(i.expires_at)} · {personName(i.created_by)} {timeAgo(i.created_at)}生成
                </span>
              </span>
              <button
                type="button"
                className="link"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    setItems((await hubApi.revokeInvite(i.invite_id)).items);
                    if (made?.id === i.invite_id) setMade(null);
                    notify('链接已作废，已经加入的人不受影响');
                  })
                }
              >
                作废
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="form-actions">
        <button type="button" className="link invite-manual" onClick={onManual}>
          改为手动开账号
        </button>
        <button type="button" className="btn ghost" onClick={onClose}>
          收起
        </button>
      </div>
    </div>
  );
}
