import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom';
import { BugsView } from './BugsView';
import { curlText, ticketText } from './bugText';
import type { Finding, Hunt } from './huntApi';

const finding = (over: Partial<Finding> = {}): Finding => ({
  finding_id: 'BUG-1', hunt_id: 'h', kind: 'api', title: '人数能超过容量', rule: '参会人数不能超过房间容量', severity: 'critical', status: 'OPEN',
  steps: [{ id: 's1', path: '/api/x' }], failed: [{ step: 's1', path: 'status', op: 'eq', expected: 422, actual: '201', why: '应该拒绝' }],
  trace: [{ id: 's1', as: 'staff', method: 'POST', path: '/api/x', query: null, json: { n: 5 }, parallel: 1, status: 201, response: '{}' }],
  reproduced: '每次都复现', reason: '', suggestion: '看容量比较', note: '', handled_by: '', created_at: '2026-12-22T00:00:00Z', checked_at: '',
  impact: '', unsure: false, code: null, module: 'x', owner: '', in_regression: false, twins: [], log: [], ...over,
});
const hunt = (over: Partial<Hunt> = {}): Hunt => ({ hunt_id: 'h', creator_id: 'qa', focus: '', depth: 'normal', kind: 'api', status: 'DONE', target_url: 'http://t', error: '', events: [], summary: { found: 1, requests: 9 }, started_at: new Date().toISOString(), finished_at: '', ...over });

let sent: Array<[string, string, unknown]> = [];
const view = (hunts: Hunt[], items: Finding[]) => {
  sent = [];
  vi.stubGlobal('fetch', vi.fn(async (u: RequestInfo | URL, init?: RequestInit) => {
    const path = String(u);
    sent.push([init?.method ?? 'GET', path, init?.body ? JSON.parse(String(init.body)) : null]);
    const body = path === '/api/hunts' && !init?.method ? { items: hunts } : path === '/api/findings' ? { items } : path === '/api/people' ? { qa: '小周', qb: '小吴' } : path.endsWith('/recheck') ? { ...items[0], status: 'FIXED', checked: 1, fixed: 1, items } : { ...items[0] };
    return new Response(JSON.stringify(body), { status: 200 });
  }));
  const notify = vi.fn();
  render(<BugsView custom targetUrl="http://t" reachable hasCode onRetry={vi.fn()} onMissing={vi.fn()} onRegression={vi.fn()} me="qa" notify={notify} />);
  return notify;
};

describe('找 bug 页面', () => {
  beforeEach(() => window.history.replaceState(null, '', '/'));

  it('展开能看到差在哪、怎么复现；确认、忽略要写原因、复测', async () => {
    const notify = view([hunt()], [finding()]);
    fireEvent.click(await screen.findByRole('button', { name: /人数能超过容量/ }));
    expect(screen.getByText('应该拒绝')).toBeInTheDocument();
    const row = within(screen.getByRole('table')).getAllByRole('row')[1];
    expect(row).toHaveTextContent('应该拒绝状态码422201');
    fireEvent.click(screen.getByRole('button', { name: '不算问题' }));
    expect(screen.getByRole('button', { name: '确定' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    fireEvent.click(screen.getByRole('button', { name: '确认是问题' }));
    await waitFor(() => expect(sent).toContainEqual(['POST', '/api/findings/BUG-1', { status: 'CONFIRMED', note: '' }]));
    await waitFor(() => expect(screen.getByRole('button', { name: '再测一次' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '再测一次' }));
    await waitFor(() => expect(notify).toHaveBeenCalledWith('修好了，已经复现不出来', 'ok'));
  });

  it('修好的能加入回归', async () => {
    const notify = view([hunt()], [finding({ status: 'FIXED' })]);
    fireEvent.click(await screen.findByRole('button', { name: /人数能超过容量/ }));
    fireEvent.click(screen.getByRole('button', { name: '加入回归' }));
    await waitFor(() => expect(sent).toContainEqual(['POST', '/api/findings/BUG-1/regression', { on: true }]));
    // 套件被停用时要说清楚加了也不会跑（这里的假接口没有回 suite_on）
    await waitFor(() => expect(notify).toHaveBeenCalledWith(expect.stringContaining('停用'), 'danger'));
  });

  it('已经在回归里的显示出来，能移出', async () => {
    view([hunt()], [finding({ status: 'CONFIRMED', in_regression: true })]);
    fireEvent.click(await screen.findByRole('button', { name: /人数能超过容量/ }));
    expect(screen.getByText('已加入回归')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '加入回归' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '移出回归' }));
    await waitFor(() => expect(sent).toContainEqual(['POST', '/api/findings/BUG-1/regression', { on: false }]));
  });

  it('开始时带上重点；正在跑时只能看进度和停下', async () => {
    view([], []);
    fireEvent.change(await screen.findByLabelText(/重点测什么/), { target: { value: '退款' } });
    fireEvent.click(screen.getByRole('radio', { name: '快速' }));
    fireEvent.click(screen.getByRole('button', { name: '开始找' }));
    await waitFor(() => expect(sent).toContainEqual(['POST', '/api/hunts', { focus: '退款', depth: 'quick', kind: 'api', use_code: true }]));
  });

  it('网页上的问题：说人话、有截图；可以选测网页', async () => {
    const web = finding({
      kind: 'web', title: '提交后没有提示',
      failed: [{ step: 's2', path: 'text', op: 'contains', expected: '已提交', actual: '', why: '', where: '「提示」' }, { step: 's2', path: 'overflow', op: 'eq', expected: 0, actual: '120', why: '' }],
      trace: [{ id: 's2', web: true, as: 'wang', method: '点击', path: '「提交」', query: null, json: null, parallel: 1, status: 0, response: '+ 新的一行' }],
    });
    view([], [web]);
    fireEvent.click(await screen.findByRole('button', { name: /提交后没有提示/ }));
    const rows = within(screen.getByRole('table')).getAllByRole('row').slice(1).map((r) => [...r.children].map((x) => x.textContent));
    expect(rows).toEqual([['「提示」的内容', '包含 已提交', '是空的'], ['页面横向多出的像素', '0', '120']]);
    expect(screen.getByRole('img', { name: /提交后没有提示/ })).toHaveAttribute('src', '/api/findings/BUG-1/shot');
    expect(ticketText(web)).toContain('1. 用 wang 点击 「提交」');
    expect(ticketText(web)).not.toContain('没有响应');
    fireEvent.click(screen.getByRole('radio', { name: '测网页' }));
    fireEvent.click(screen.getByLabelText('结合代码一起找'));
    fireEvent.click(screen.getByRole('button', { name: '开始找' }));
    await waitFor(() => expect(sent).toContainEqual(['POST', '/api/hunts', { focus: '', depth: 'normal', kind: 'web', use_code: false }]));
  });

  it('没采纳的看得到理由，能捡回来；拿不准的有标记；重复的收在一起', async () => {
    const twin = { title: '又报了一次', reason: '和上面重复', trace: finding().trace, failed: finding().failed };
    view([hunt()], [finding({ unsure: true, reason: '需要人工确认：容量算不算上限？', impact: '会订到坐不下的房间', twins: [twin] }), finding({ finding_id: 'BUG-2', title: '被误判的', status: 'REJECTED', reason: '测试看错了' })]);
    fireEvent.click(await screen.findByRole('button', { name: /人数能超过容量.*会订到坐不下的房间.*需要人工确认.*同类 2 条/ }));
    expect(within(screen.getByRole('dialog')).getByText('会订到坐不下的房间')).toBeInTheDocument();
    expect(screen.getByText('容量算不算上限？')).toBeInTheDocument();
    expect(screen.getByText('又报了一次')).toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: '待确认' })).queryByText('被误判的')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /被误判的/ }));
    expect(within(screen.getByRole('dialog', { name: '被误判的' })).getByText('测试看错了')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '是问题，捡回来' }));
    await waitFor(() => expect(sent).toContainEqual(['POST', '/api/findings/BUG-2', { status: 'OPEN', note: '' }]));
  });

  it('按模块分组、能筛选、能指派、能导出', async () => {
    view([hunt()], [finding({ module: '预订', owner: 'qa' }), finding({ finding_id: 'BUG-2', title: '总数不对', severity: 'minor', module: '报表' })]);
    expect(await screen.findByRole('heading', { name: '待确认 2' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /人数能超过容量/ })).toHaveTextContent('严重');
    expect(screen.getByRole('button', { name: /总数不对/ })).toHaveTextContent(/^总数不对$/); // 只标严重的，别的不占地方
    fireEvent.click(screen.getByRole('radio', { name: '轻微 1' }));
    expect(screen.queryByText('人数能超过容量')).toBeNull();
    fireEvent.click(screen.getByRole('radio', { name: '指派给我 1' }));
    expect(screen.queryByText('总数不对')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /人数能超过容量/ }));
    fireEvent.click(screen.getByRole('button', { name: /负责人/ }));
    fireEvent.click(screen.getByRole('menuitemradio', { name: '小吴' }));
    await waitFor(() => expect(sent).toContainEqual(['POST', '/api/findings/BUG-1/owner', { owner: 'qb' }]));
    expect(screen.getByRole('link', { name: '导出报告' })).toHaveAttribute('href', '/api/findings/report?system=default');
  });

  it('看板：拖到等修复就是确认，拖到已修好是当场复测；详情里能用方向键翻、Esc 关', async () => {
    view([hunt()], [finding(), finding({ finding_id: 'BUG-2', title: '第二条' })]);
    const card = await screen.findByRole('button', { name: /人数能超过容量/ });
    const to = async (name: string) => {
      fireEvent.dragStart(card, { dataTransfer: { setData: () => undefined } });
      await screen.findByText(name === '等修复' ? '确认是问题' : /复测一次，真的修好了/);
      fireEvent.drop(screen.getByRole('region', { name }));
      await waitFor(() => expect(screen.getByRole('button', { name: /全部再测一次/ })).toBeEnabled());
    };
    await to('等修复');
    expect(sent).toContainEqual(['POST', '/api/findings/BUG-1', { status: 'CONFIRMED', note: '' }]);
    await to('已修好');
    expect(sent).toContainEqual(['POST', '/api/findings/BUG-1/recheck', null]);
    fireEvent.click(card);
    fireEvent.keyDown(window.document.body, { key: 'ArrowRight' });
    expect(screen.getByRole('dialog', { name: '第二条' })).toBeInTheDocument();
    fireEvent.keyDown(window.document.body, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('一列太长先收着；确认完一条，“下一条”接着原来的顺序走', async () => {
    const many = Array.from({ length: 10 }, (_, i) => finding({ finding_id: `B-${i}`, title: `第${i}个` }));
    view([hunt()], many);
    expect(await screen.findByText('第7个')).toBeInTheDocument();
    expect(screen.queryByText('第8个')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '还有 2 个' }));
    expect(screen.getByText('第9个')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /第3个/ }));
    expect(screen.getByText('4 / 10')).toBeInTheDocument();
    many[3] = { ...many[3], status: 'CONFIRMED' };
    fireEvent.click(screen.getByRole('button', { name: '确认是问题' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '再测一次' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: '下一条' }));
    expect(screen.getByRole('dialog', { name: '第4个' })).toBeInTheDocument();
  });

  it('连不上被测系统时当场说清楚', async () => {
    const onRetry = vi.fn();
    render(<BugsView custom targetUrl="http://t" reachable={false} hasCode={false} me="qa" onRetry={onRetry} onMissing={vi.fn()} onRegression={vi.fn()} notify={vi.fn()} />);
    expect(screen.getByText(/现在连不上 http:\/\/t/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '重新检查' }));
    expect(onRetry).toHaveBeenCalled();
  });

  it('进度里不显示内部代号', async () => {
    view([hunt({ status: 'RUNNING', events: [{ at: '1', text: '[money] 复现：多退了钱' }] })], []);
    expect(await screen.findByText('复现：多退了钱')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '停下' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '开始找' })).toBeNull();
  });

  it('每个问题有自己的网址：打开就是那一条，点开别的网址跟着变，后退能回来', async () => {
    window.history.replaceState(null, '', '/#bug=BUG-2');
    view([hunt()], [finding({ module: '预订' }), finding({ finding_id: 'BUG-2', title: '第二条', module: '预订' })]);
    expect(await screen.findByRole('dialog', { name: '第二条' })).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '人数能超过容量' }));
    expect(window.location.hash).toBe('#bug=BUG-1');
    expect(screen.getByRole('dialog', { name: '人数能超过容量' })).toBeInTheDocument();
    window.history.back();
    expect(await screen.findByRole('dialog', { name: '第二条' })).toBeInTheDocument();
  });

  it('凭什么信：重放过、复测前后看到什么', async () => {
    const check = { at: new Date().toISOString(), by: 'qa', what: 'check' as const, to: 'OPEN', was: '返回了 201', now: '返回了 500' };
    view([hunt()], [finding(), finding({ finding_id: 'BUG-2', title: '第二条', log: [check] })]);
    fireEvent.click(await screen.findByRole('button', { name: /人数能超过容量/ }));
    expect(screen.getByText(/已用新数据重放确认，每次都复现/)).toBeInTheDocument();
    expect(screen.getByText('出错的是第 1 步，共 1 步')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '下一条' }));
    expect(screen.getByText('上次返回了 201，这次返回了 500')).toBeInTheDocument();
  });

  it('能找是哪段代码：标出那一行、说清原因；缺陷单里也带上', async () => {
    const code = { places: [{ file: 'shop/booking.py', line: 12, from: 11, code: 'def book():\n    if n > cap + 1:', why: '多放过一个人' }], cause: '判断时多加了 1', fix: '去掉 + 1', sure: true };
    view([hunt()], [finding(), finding({ finding_id: 'BUG-2', title: '第二条', code })]);
    fireEvent.click(await screen.findByRole('button', { name: /人数能超过容量/ }));
    fireEvent.click(screen.getByRole('button', { name: '找找是哪段代码造成的' }));
    await waitFor(() => expect(sent).toContainEqual(['POST', '/api/findings/BUG-1/locate', null]));
    fireEvent.click(screen.getByRole('button', { name: '下一条' }));
    expect(screen.getByText('shop/booking.py:12')).toBeInTheDocument();
    expect(screen.getByText('判断时多加了 1')).toBeInTheDocument();
    expect(document.querySelector('[data-hit]')).toHaveTextContent('if n > cap + 1:');
    expect(ticketText(finding({ code }))).toContain('出错的代码：shop/booking.py:12');
  });

  it('上次没测全、没跑完都要说出来，不能看着像没问题', async () => {
    view([hunt({ hunt_id: 'h2', status: 'FAILED', error: '连不上大模型：密钥不对或者过期了' }), hunt({ summary: { found: 0, rules_tested: ['甲'], troubles: ['buyer 的登录令牌可能过期了'] } })], []);
    expect(await screen.findByText('上次没跑完：连不上大模型：密钥不对或者过期了')).toBeInTheDocument();
    expect(screen.getByText('buyer 的登录令牌可能过期了')).toBeInTheDocument();
    expect(document.body).toHaveTextContent('核对了 1 条规则'); // 数字取真正跑完的那次，不取失败的
  });

  it('没测到的规则摆出来，能填成下次的重点', async () => {
    view([hunt({ summary: { rules_tested: ['甲'], rules_untested: ['R7 过期的链接要返回 410'] } })], []);
    fireEvent.click(await screen.findByRole('button', { name: '还有 1 条没测到' }));
    expect(screen.getByText('过期的链接要返回 410')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '下次先测这些' }));
    expect(screen.getByLabelText(/重点测什么/)).toHaveValue('过期的链接要返回 410');
  });

  it('curl 能直接用：参数、内容、引号都对，不带真令牌', () => {
    const t = { ...finding().trace[0], query: { q: 'a b', ids: [1, 2] }, json: { name: "it's" } };
    const text = curlText(t, 'http://t/');
    expect(text).toContain("curl -X POST 'http://t/api/x?q=a+b&ids=1&ids=2'");
    expect(text).toContain("-H 'Authorization: Bearer <staff 的令牌>'");
    expect(text).toContain(`-d '{"name":"it'\\''s"}'`);
    expect(curlText({ ...t, login: 'X-API-Key: {token}' }, 'http://t')).toContain("-H 'X-API-Key: <staff 的令牌>'");
    expect(curlText({ ...t, login: '' }, 'http://t')).not.toContain('的令牌>');
    expect(curlText({ ...t, as: 'anonymous' }, 'http://t')).not.toContain('Authorization');
  });

  it('上传的步骤：写明传了什么，curl 按表单发', () => {
    const t = { ...finding().trace[0], json: { title: '三月', tags: [1, 2], skip: null }, files: [{ field: 'document', name: 'a.pdf', kb: 2 }] };
    const text = curlText(t, 'http://t');
    expect(text).toContain('# 先在当前目录准备好 a.pdf（2 KB）');
    for (const part of ["-F 'document=@a.pdf'", "--form-string 'title=三月'", "--form-string 'tags=1'", "--form-string 'tags=2'"]) expect(text).toContain(part);
    expect(text).not.toMatch(/application\/json|-d |skip/);
    expect(ticketText(finding({ trace: [t] }))).toContain('上传 a.pdf（2 KB） → 201');
  });

  it('整页详情：步骤直接摊开；点返回回到看板，网址也跟着变回来', async () => {
    const step = finding().trace[0];
    view([hunt()], [finding({ trace: [step, { ...step, id: 's2', path: '/api/y' }] })]);
    expect(await screen.findByText('开始找')).toBeInTheDocument();
    expect(screen.queryByText(/只用在测试环境/)).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: /人数能超过容量/ }));
    const page = screen.getByRole('dialog', { name: '人数能超过容量' });
    expect(within(page).getByText('POST /api/y').closest('details')).toHaveAttribute('open');
    expect(window.location.hash).toBe('#bug=BUG-1');
    fireEvent.click(within(page).getByRole('button', { name: '返回' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(window.location.hash).toBe('');
  });

  it('缺陷单文字能直接贴走', () => {
    const t = ticketText(finding());
    expect(t).toContain('【严重】人数能超过容量');
    expect(t).toContain('1. 用 staff POST /api/x {"n":5} → 201');
    expect(t).toContain('状态码应该是 422，实际：201');
    expect(t).toContain('/#bug=BUG-1');
    const both = finding({ trace: [{ ...finding().trace[0], query: { dry: true } }] });
    expect(ticketText(both)).toContain('参数 {"dry":true} {"n":5}');
  });
});
