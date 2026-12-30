import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { personName, setPeople } from './format';
import { Guide } from './Guide';
import { pageTour, tourSteps, type GuideStep } from './guideSteps';
import { InvitePanel } from './InvitePanel';
import { SettingsView } from './SettingsView';

const calls: Array<{ url: string; body: Record<string, unknown> }> = [];
function stub(routes: Record<string, unknown>, status = 200) {
  calls.length = 0;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : {} });
    if (url.endsWith('/auth/me')) return new Response(JSON.stringify({ detail: '请先登录' }), { status: 401 });
    if (url.endsWith('/auth/methods')) return new Response(JSON.stringify({ password: true, sso: null }));
    const hit = Object.keys(routes).find((k) => url.endsWith(k));
    return new Response(JSON.stringify(hit ? routes[hit] : {}), { status: hit ? status : 200 });
  }));
}
beforeEach(() => {
  vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList);
});
afterEach(() => {
  vi.restoreAllMocks();
  window.history.replaceState(null, '', '/');
});

describe('邀请链接', () => {
  it('点开链接：地址栏抹掉令牌，填好就能加入', async () => {
    window.history.replaceState(null, '', '/#invite=tok_abcdefghijk');
    stub({ '/invites/look': { role: 'tester', inviter: '周', expires_at: '' }, '/invites/register': { user: { user_id: 'lina', display_name: '李娜', role: 'tester', guide: { done: [], off: true } } } });
    render(<App />);
    expect(await screen.findByText(/邀请你以/)).toHaveTextContent('周 邀请你以测试工程师的身份加入');
    expect(window.location.hash).toBe('');
    const join = screen.getByRole('button', { name: '加入' });
    expect(join).toBeDisabled();
    fireEvent.change(screen.getByLabelText('你的名字'), { target: { value: '李娜' } });
    fireEvent.change(screen.getByLabelText('登录账号'), { target: { value: 'lina' } });
    fireEvent.change(screen.getByLabelText(/设一个密码/), { target: { value: 'long-enough' } });
    fireEvent.click(join);
    await waitFor(() => expect(calls.some((c) => c.url.endsWith('/invites/register') && c.body.token === 'tok_abcdefghijk')).toBe(true));
    expect(await screen.findByRole('button', { name: '李娜，测试工程师' })).toBeInTheDocument();
  });

  it('链接失效时说清楚，可以去登录', async () => {
    window.history.replaceState(null, '', '/#invite=tok_abcdefghijk');
    stub({ '/invites/look': { detail: '这个邀请链接已经失效' } }, 410);
    render(<App />);
    expect(await screen.findByText('这个邀请链接已经失效')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '去登录' }));
    expect(await screen.findByRole('heading', { name: '登录' })).toBeInTheDocument();
  });

  it('生成后给出完整链接', async () => {
    stub({ '/admin/invites': { invite_id: 'inv_1', token: 'tok_new', items: [] } });
    render(<InvitePanel notify={vi.fn()} onClose={vi.fn()} onManual={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: '生成链接' }));
    expect(((await screen.findByLabelText('邀请链接')) as HTMLInputElement).value).toMatch(/\/#invite=tok_new$/);
    expect(calls.at(-1)!.body).toEqual({ role: 'tester', days: 7, max_uses: 0 });
  });
});

describe('账号设置', () => {
  it('两次不一样不能提交；改好后提示', async () => {
    stub({ '/me/password': { ok: true } });
    const notify = vi.fn();
    render(<SettingsView passwordLogin notify={notify} />);
    fireEvent.change(screen.getByLabelText('原密码'), { target: { value: 'old-pass' } });
    fireEvent.change(screen.getByLabelText(/新密码/), { target: { value: 'new-pass-1' } });
    fireEvent.change(screen.getByLabelText('再输一次'), { target: { value: 'new-pass-2' } });
    expect(screen.getByRole('button', { name: '修改密码' })).toBeDisabled();
    fireEvent.change(screen.getByLabelText('再输一次'), { target: { value: 'new-pass-1' } });
    fireEvent.click(screen.getByRole('button', { name: '修改密码' }));
    await waitFor(() => expect(notify).toHaveBeenCalledWith('密码已修改，其他设备需要重新登录'));
  });
});

describe('新手引导', () => {
  const ctx = { name: '李娜', isLead: false, custom: false, go: vi.fn() };
  it('接入自己的系统后不再讲演示应用；负责人和工程师的说法不同', () => {
    expect(tourSteps('start', ctx).map((s) => s.id)).toEqual(['welcome', 'system', 'bugs', 'suites', 'runs', 'help']);
    expect(tourSteps('start', { ...ctx, custom: true }).map((s) => s.id)).not.toContain('system');
    expect(tourSteps('start', { ...ctx, isLead: true })[1].title).toBe('先接入你们的系统');
    expect(pageTour('bugs')).toBe('bugs');
    expect(pageTour('settings')).toBeNull();
  });

  it('找不到的可选步骤自动跳过，走完触发完成', async () => {
    const onDone = vi.fn();
    const steps: GuideStep[] = [{ id: 'x', target: 'none', title: '不存在', body: '', optional: true }, { id: 'a', target: 'a', title: '看这里', body: '' }];
    render(<><button data-guide="a">目标</button><Guide steps={steps} onDone={onDone} onSkip={vi.fn()} /></>);
    expect(await screen.findByRole('dialog', { name: '看这里' }, { timeout: 2000 })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '知道了' }));
    expect(onDone).toHaveBeenCalled();
  });
});

it('同事显示名字，不显示账号', () => {
  setPeople({ lina: '李娜' });
  expect(personName('lina')).toBe('李娜');
  setPeople({});
});
