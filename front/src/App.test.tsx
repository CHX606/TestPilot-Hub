import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { pickSystem } from './systemId';
import { diffStat, personName } from './format';

const suite = {
  suite_id: 'suite_1',
  title: '机密文档越权读取套件',
  requirement_input: '普通成员读取其他部门机密文档必须返回 403',
  target_type: 'api',
  role_required: 'member_a',
  exclusive_env: false,
  visibility_tier: 'pending_review',
  status: 'PENDING_REVIEW',
  target_version: 'v1.0',
  version: 1,
  creator_id: 'qa_lin',
  reviewer_id: null,
  cases: [
    {
      case_id: 'c1',
      dimension: 'idor_auth',
      title: 'member_b 读取 admin 机密文档返回 403',
      endpoint: 'GET /api/v1/documents/{id}',
      preconditions: '',
      steps: ['以 member_b 登录', '请求机密文档'],
      expected_result: '返回 403',
      evidence_chunk_ids: [],
    },
  ],
  assumptions_and_questions: ['403 的错误码是否固定为 DOC_FORBIDDEN_IDOR？'],
  evidence_chunks: [],
  script_code: 'def test_x():\n    assert True\n',
  smoke_passed: true,
  smoke_output: '',
  tokens_used: 12000,
  generation_ms: 30000,
  created_at: '2026-12-02T00:00:00Z',
  updated_at: '2026-12-02T00:00:00Z',
  version_history: [],
};

const overview = {
  efficiency: {
    adoption_metrics: { overall_adoption_rate: 1, suites_approved: 1, suites_reviewed: 1, healings_approved: 0, healings_reviewed: 0 },
    false_positive_metrics: { false_positive_rate: 0, false_positive_runs: 0, real_bug_catches: 0, total_ci_runs: 0, defect_reports_count: 0 },
    latency_comparison: { ci_deterministic_mean_ms: 800, ai_exploration_or_healing_mean_ms: 30000, speedup_factor: 37 },
    token_cost_metrics: { ci_regression_tokens: 0, ai_generation_tokens: 12000, ai_healing_and_triage_tokens: 0, total_tokens: 12000, avg_tokens_per_ai_task: 12000, zero_token_ci_runs: 0 },
    totals: { suites: 1, ci_runs: 0, defects: 0, healing_proposals: 0 },
  },
  target: {
    reachable: true,
    url: 'http://127.0.0.1:18100',
    fault_flags: { bug_idor_enabled: false, bug_concurrent_import: false, ui_refactor_v2: false },
    system_flags: { maintenance_readonly: false, max_import_rows: 500 },
  },
  account_pool_summary: { total_accounts: 0, busy_accounts: 0, available_accounts: 0, accounts: [] },
  benchmarks: { phase1_retrieval: null, phase2_account_pool: null, phase3_e2e: null },
};

const USERS = {
  qa_lead_zhou: { user_id: 'qa_lead_zhou', display_name: '周', role: 'lead' },
  qa_lin: { user_id: 'qa_lin', display_name: '林', role: 'tester' },
  qa_alice: { user_id: 'qa_alice', display_name: 'Alice', role: 'tester' },
} as const;

// 登录在 HttpOnly Cookie 里，前端看不到；测试里用这个开关模拟“后端认得这个浏览器”
let signedIn = false;
let authMethods: { password: boolean; sso: { name: string } | null } = { password: true, sso: null };
beforeEach(() => {
  signedIn = false;
});
let accounts = [
  { user_id: 'qa_lead_zhou', display_name: '周', role: 'lead', disabled: false, disabled_at: null, created_at: '2026-01-01', last_login_at: null },
  { user_id: 'qa_alice', display_name: 'Alice', role: 'tester', disabled: false, disabled_at: null, created_at: '2026-01-01', last_login_at: null },
];
const notifItems = [
  { notification_id: 'n1', user_id: 'qa_lead_zhou', kind: 'suite_review', ref_id: 'suite_1', title: '待评审：IDOR 套件', body: '林 生成，3 个用例', created_at: new Date().toISOString(), read_at: null },
];

/** 每次请求：地址和带的系统编号 */
let asked: Array<[string, string]> = [];
function stubApi(userId: keyof typeof USERS = 'qa_lead_zhou') {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const u = String(input);
      const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
      if (u.includes('/api/auth/methods')) return json(authMethods);
      if (u.includes('/api/auth/me') && !signedIn) return new Response(JSON.stringify({ detail: '请先登录' }), { status: 401 });
      if (u.includes('/api/auth/me')) return json({ user: USERS[userId] });
      if (u.includes('/api/notifications')) return json({ items: notifItems, unread: 1 });
      if (u.includes('/api/admin/security-events')) {
        return json({ items: [{ event_id: 'e1', created_at: new Date().toISOString(), kind: 'login', outcome: 'failed', user_id: 'ghost', ip: '10.0.0.8', target: '', detail: { reason: 'bad_credentials' } }] });
      }
      if (u.includes('/api/admin/users')) {
        if (u.endsWith('/disable')) accounts = accounts.map((a) => (u.includes(a.user_id) ? { ...a, disabled: true } : a));
        return json({ items: accounts });
      }
      asked.push([u, new Headers(init?.headers).get('X-System') ?? '']);
      if (u.includes('/api/systems/of/')) return json({ id: 'sys_1' });
      if (u.includes('/api/systems')) return json({ items: [{ id: 'default', name: '内置演示应用', url: 'http://demo', custom: false }, { id: 'sys_1', name: '商城', url: 'http://shop', custom: true }] });
      if (u.includes('/api/dashboard/overview')) return json(overview);
      if (u.includes('/api/suites/suite_1')) return json(suite);
      if (u.includes('/api/suites')) return json({ total: 1, suites: [suite] });
      if (u.includes('/api/runs')) return json({ total: 0, runs: [] });
      if (u.includes('/api/hunts') || u.includes('/api/findings')) return json({ items: [] });
      if (u.includes('/api/defects')) return json({ total: 0, defects: [] });
      if (u.includes('/api/healings')) return json({ total: 0, proposals: [] });
      if (u.includes('/api/experiences')) return json({ total: 0, experiences: [] });
      if (u.includes('/api/accounts/pool')) return json({ total: 0, busy: 0, available: 0, accounts: [] });
      return json({});
    })
  );
}

const WAIT = { timeout: 5000 };

describe('TestPilot 测试套件', () => {
  beforeEach(() => {
    localStorage.clear();
    signedIn = true;
  });

  it('显示套件的需求、用例和待确认问题，负责人可以启用', async () => {
    stubApi();
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: /^测试套件/ }));
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(suite.title) }, WAIT));
    await waitFor(() => expect(screen.getByRole('heading', { name: suite.title })).toBeInTheDocument(), WAIT);
    expect(screen.getByText('member_b 读取 admin 机密文档返回 403')).toBeInTheDocument();
    expect(screen.getByText('越权')).toBeInTheDocument();
    expect(screen.getByText('403 的错误码是否固定为 DOC_FORBIDDEN_IDOR？')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '启用' })).toBeEnabled();

  });

  it('非负责人不能启用套件', async () => {
    stubApi('qa_alice');
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: /^测试套件/ }));
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(suite.title) }, WAIT));
    expect(await screen.findByRole('button', { name: '启用' }, WAIT)).toBeDisabled();
  });
});

describe('切换系统', () => {
  beforeEach(() => {
    signedIn = true;
    asked = [];
    pickSystem('default');
    window.history.replaceState(null, '', '/');
  });
  afterEach(() => {
    pickSystem('default');
    window.history.replaceState(null, '', '/');
  });

  it('点左上角展开，选一个就切过去，之后的请求都带新系统，停在原来那一页', async () => {
    stubApi();
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: '知识库' }, WAIT));
    fireEvent.click(await screen.findByRole('button', { name: /正在测.*内置演示应用/ }, WAIT));
    asked = [];
    fireEvent.click(screen.getByRole('button', { name: '商城' }));
    expect(await screen.findByRole('button', { name: /正在测.*商城/ }, WAIT)).toHaveAttribute('aria-expanded', 'false');
    const sent = asked.filter(([u]) => u.includes('/overview') || u.includes('/api/runs'));
    expect(sent.length).toBeGreaterThan(1);
    expect(sent.every(([, id]) => id === 'sys_1')).toBe(true);
    expect(screen.getByRole('heading', { name: '知识库' })).toBeInTheDocument();
    expect(screen.getByText('已切到商城')).toBeInTheDocument();
  });

  it('打开的链接是别的系统的问题：自动切过去', async () => {
    window.history.replaceState(null, '', '/#bug=BUG-9');
    stubApi();
    render(<App />);
    expect(await screen.findByRole('button', { name: /正在测.*商城/ }, WAIT)).toBeInTheDocument();
    expect(asked.some(([u]) => u.includes('/api/systems/of/BUG-9'))).toBe(true);
  });
});

describe('账号管理与提醒', () => {
  beforeEach(() => {
    signedIn = true;
  });

  it('测试负责人能看到账号管理，停用前要确认；安全日志标出失败登录', async () => {
    stubApi('qa_lead_zhou');
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: '账号管理' }, WAIT));
    const alice = (await screen.findByText('qa_alice', {}, WAIT)).closest('li') as HTMLElement;
    fireEvent.click(Array.from(alice.querySelectorAll('button')).find((b) => b.textContent === '停用') as HTMLElement);
    fireEvent.click(screen.getByRole('button', { name: '确认停用' }));
    await waitFor(() => expect((screen.getByText('qa_alice').closest('li') as HTMLElement).textContent).toContain('已停用'), WAIT);
    expect(await screen.findByText(/登录失败（用户名或密码不对）/, {}, WAIT)).toBeInTheDocument();
  });

  it('测试工程师没有账号管理入口；铃铛显示未读提醒', async () => {
    stubApi('qa_alice');
    render(<App />);
    expect(await screen.findByRole('button', { name: '提醒，1 条未读' }, WAIT)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '账号管理' })).not.toBeInTheDocument();
  });
});

describe('公司统一登录', () => {
  afterEach(() => {
    authMethods = { password: true, sso: null };
    window.history.replaceState(null, '', '/');
  });

  it('开启后登录页有公司账号入口，失败原因会显示出来', async () => {
    authMethods = { password: false, sso: { name: '飞书账号' } };
    window.history.replaceState(null, '', `/#sso_error=${encodeURIComponent('账号已停用，请联系测试负责人')}`);
    stubApi();
    render(<App />);
    const link = await screen.findByRole('link', { name: '使用飞书账号登录' }, WAIT);
    expect(link.getAttribute('href')).toContain('/api/auth/sso/start');
    expect(screen.queryByLabelText('用户名')).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('账号已停用');
    expect(window.location.hash).toBe('');
  });
});

describe('登录与评审规则', () => {
  beforeEach(() => localStorage.clear());

  it('没有登录时只显示登录页', async () => {
    stubApi();
    render(<App />);
    expect(await screen.findByRole('heading', { name: '登录' }, WAIT)).toBeInTheDocument();
    expect(screen.queryByText(suite.title)).not.toBeInTheDocument();
  });

  it('套件生成者本人不能启用自己的套件', async () => {
    signedIn = true;
    stubApi('qa_lin');
    render(<App />);
    fireEvent.click(await screen.findByRole('button', { name: /^测试套件/ }));
    fireEvent.click(await screen.findByRole('button', { name: new RegExp(suite.title) }, WAIT));
    // qa_lin 是这个套件的生成者，同时也不是测试负责人
    expect(await screen.findByRole('button', { name: '启用' }, WAIT)).toBeDisabled();
  });
});

describe('format', () => {
  it('统计 diff 的增删行，忽略文件头', () => {
    expect(diffStat('--- a\n+++ b\n@@ -1 +1 @@\n-old\n+new\n+more\n ctx')).toEqual({ added: 2, removed: 1 });
  });
  it('人员显示为姓名', () => {
    expect(personName('qa_lead_zhou')).toBe('周');
    expect(personName('qa_unknown')).toBe('unknown');
  });
});
