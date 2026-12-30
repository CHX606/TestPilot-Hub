import type {
  AccountStatusItem,
  DashboardOverview,
  DefectReport,
  ExperienceNote,
  HealingProposal,
  HubAccount,
  HubNotification,
  HubSecurityEvent,
  KnowledgeSearchResponse,
  RegressionRun,
  TargetConfigStatus,
  TargetFaultFlags,
  TestSuite,
} from './types';
import type { GuideProgress } from './guideSteps';
import { systemId } from './systemId';

// ===== 登录：会话放在浏览器的 HttpOnly Cookie 里，页面脚本读不到 =====
// 修改类请求在 X-CSRF-Token 头里带上后端下发的校验值（tp_csrf Cookie），防止别的网站冒用登录。

export const UNAUTHORIZED_EVENT = 'tp-unauthorized';

function readCookie(name: string): string {
  const m = document.cookie.split('; ').find((c) => c.startsWith(`${name}=`));
  return m ? decodeURIComponent(m.slice(name.length + 1)) : '';
}

function csrfHeaders(method: string | undefined): Record<string, string> {
  const m = (method ?? 'GET').toUpperCase();
  if (m === 'GET' || m === 'HEAD') return {};
  const v = readCookie('tp_csrf');
  return v ? { 'X-CSRF-Token': v } : {};
}

/** 旧版本把登录令牌存在 localStorage，读到就清掉。 */
export function clearLegacyToken() {
  try {
    localStorage.removeItem('tp-token');
  } catch {
    // ignore
  }
}

export interface AuthMethods {
  password: boolean;
  sso: { name: string } | null;
}

/** 公司统一登录的入口：由后端跳到公司登录页，登录完再回到当前页面。 */
export function ssoStartUrl(next: string): string {
  return `/api/auth/sso/start?next=${encodeURIComponent(next)}`;
}

/** 被测系统配置：令牌只告诉有没有填，不回传原文 */
export interface TargetProfile {
  id: string;
  name: string;
  base_url: string;
  cleanup_path: string;
  /** 网页地址；填了才能让 AI 测网页 */
  web_url: string;
  /** 代码目录；填了才能看代码 */
  code_dir: string;
  custom: boolean;
  roles: Array<{ role: string; description: string; has_token: boolean; username: string; has_password: boolean }>;
  /** 保存时顺手试了一遍登录。text 是空的表示还没法试（比如还没上传接口文档） */
  login?: { ok: boolean; text: string };
}

/** 新建或修改系统时填的内容；令牌和密码留空表示不改 */
export interface TargetInput {
  name: string;
  base_url: string;
  cleanup_path: string;
  web_url: string;
  code_dir: string;
  roles: Array<{ role: string; description: string; token: string; username: string; password: string }>;
}

export interface SystemItem {
  id: string;
  name: string;
  url: string;
  /** false 是内置演示应用 */
  custom: boolean;
}

export interface HubUser {
  user_id: string;
  display_name: string;
  role: 'lead' | 'tester';
  /** 团队里只有自己一位在用的测试负责人：可以评审自己生成的套件和经验 */
  sole_lead?: boolean;
  /** 新手引导看到哪了 */
  guide?: GuideProgress;
}

export type HubRole = HubUser['role'];

export interface InviteItem {
  invite_id: string;
  role: HubRole;
  max_uses: number;
  uses: number;
  created_by: string;
  created_at: string;
  expires_at: string;
}

export interface InviteInfo {
  role: HubRole;
  inviter: string;
  expires_at: string;
}

export async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    credentials: 'same-origin',
    headers: {
      'Content-Type': 'application/json',
      'X-System': systemId(),
      ...csrfHeaders(init?.method),
      ...(init?.headers ?? {}),
    },
  });
  if (res.status === 401 && !url.endsWith('/auth/login') && !url.endsWith('/auth/me')) {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  if (!res.ok) {
    // 没有具体原因时别把 “500 Internal Server Error” 这种原文丢给用户
    let detail = res.status >= 500 ? '服务暂时连不上，请稍后再试' : `请求失败（${res.status}）`;
    try {
      const payload = await res.json();
      if (payload?.detail) {
        detail = typeof payload.detail === 'string' ? payload.detail : JSON.stringify(payload.detail);
      }
    } catch {
      // ignore non-json
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export const hubApi = {
  login: (username: string, password: string) =>
    requestJson<{ user: HubUser }>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }),
  logout: () => requestJson<{ ok: boolean }>('/api/auth/logout', { method: 'POST' }),
  me: () => requestJson<{ user: HubUser }>('/api/auth/me'),
  people: () => requestJson<Record<string, string>>('/api/people'),
  changePassword: (old_password: string, new_password: string) =>
    requestJson<{ ok: boolean }>('/api/me/password', { method: 'POST', body: JSON.stringify({ old_password, new_password }) }),
  saveGuide: (done: string[], off?: boolean) =>
    requestJson<GuideProgress>('/api/me/guide', { method: 'PUT', body: JSON.stringify({ done, off }) }),
  invites: () => requestJson<{ items: InviteItem[] }>('/api/admin/invites'),
  createInvite: (p: { role: HubRole; days: number; max_uses: number }) =>
    requestJson<{ invite_id: string; token: string; items: InviteItem[] }>('/api/admin/invites', { method: 'POST', body: JSON.stringify(p) }),
  revokeInvite: (id: string) => requestJson<{ items: InviteItem[] }>(`/api/admin/invites/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  lookInvite: (token: string) => requestJson<InviteInfo>('/api/invites/look', { method: 'POST', body: JSON.stringify({ token }) }),
  registerByInvite: (p: { token: string; username: string; display_name: string; password: string }) =>
    requestJson<{ user: HubUser }>('/api/invites/register', { method: 'POST', body: JSON.stringify(p) }),
  authMethods: () => requestJson<AuthMethods>('/api/auth/methods'),
  notifications: () => requestJson<{ items: HubNotification[]; unread: number }>('/api/notifications'),
  markRead: (ids: string[] = []) =>
    requestJson<{ items: HubNotification[]; unread: number }>('/api/notifications/read', {
      method: 'POST',
      body: JSON.stringify({ ids }),
    }),
  adminUsers: () => requestJson<{ items: HubAccount[] }>('/api/admin/users'),
  adminAddUser: (p: { user_id: string; display_name: string; role: string; initial_password?: string }) =>
    requestJson<{ items: HubAccount[] }>('/api/admin/users', { method: 'POST', body: JSON.stringify(p) }),
  adminSetRole: (id: string, role: string) =>
    requestJson<{ items: HubAccount[] }>(`/api/admin/users/${encodeURIComponent(id)}/role`, {
      method: 'POST',
      body: JSON.stringify({ role }),
    }),
  adminDisable: (id: string) =>
    requestJson<{ items: HubAccount[] }>(`/api/admin/users/${encodeURIComponent(id)}/disable`, { method: 'POST' }),
  adminEnable: (id: string) =>
    requestJson<{ items: HubAccount[] }>(`/api/admin/users/${encodeURIComponent(id)}/enable`, { method: 'POST' }),
  adminResetPassword: (id: string, newPassword: string) =>
    requestJson<{ items: HubAccount[] }>(`/api/admin/users/${encodeURIComponent(id)}/password`, {
      method: 'POST',
      body: JSON.stringify({ new_password: newPassword }),
    }),
  securityEvents: (q: { group?: string; outcome?: string } = {}) => {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(q)) if (v) p.set(k, v);
    const qs = p.toString();
    return requestJson<{ items: HubSecurityEvent[] }>(`/api/admin/security-events${qs ? `?${qs}` : ''}`);
  },
  getOverview: () => requestJson<DashboardOverview>('/api/dashboard/overview'),
  getTargetProfile: () => requestJson<TargetProfile>('/api/target/profile'),
  systems: () => requestJson<{ items: SystemItem[] }>('/api/systems'),
  /** 一条问题、一个套件属于哪个系统 */
  systemOf: (ref: string) => requestJson<{ id: string }>(`/api/systems/of/${encodeURIComponent(ref)}`),
  addSystem: (p: TargetInput) => requestJson<TargetProfile>('/api/systems', { method: 'POST', body: JSON.stringify(p) }),
  saveTargetProfile: (p: TargetInput) => requestJson<TargetProfile>('/api/target/profile', { method: 'PUT', body: JSON.stringify(p) }),
  removeTargetProfile: () => requestJson<TargetProfile>('/api/target/profile', { method: 'DELETE' }),
  uploadKnowledge: (p: { kind: 'openapi' | 'prd' | 'defects'; filename: string; content: string; replace_existing: boolean }) =>
    requestJson<{ filename: string; chunks: number }>('/api/knowledge/upload', { method: 'POST', body: JSON.stringify(p) }),
  knowledgeSources: () =>
    requestJson<{ items: Array<{ filename: string; doc_type: string; chunks: number }> }>('/api/knowledge/sources'),
  updateTargetFaults: (flags: TargetFaultFlags) =>
    requestJson<TargetConfigStatus>('/api/target/config', {
      method: 'PUT',
      body: JSON.stringify(flags),
    }),
  listSuites: (viewerId?: string) =>
    requestJson<{ total: number; suites: TestSuite[] }>(
      `/api/suites${viewerId ? `?viewer_id=${encodeURIComponent(viewerId)}` : ''}`
    ),
  getSuite: (suiteId: string) => requestJson<TestSuite>(`/api/suites/${suiteId}`),
  generateSuite: (payload: {
    title: string;
    requirement_input: string;
    target_type: 'api' | 'ui';
    role_required: string;
    exclusive_env: boolean;
    visibility_tier: string;
    creator_id: string;
    run_smoke_check: boolean;
    use_live_llm: boolean;
  }) =>
    requestJson<{
      suite: TestSuite;
      valid_cases_count: number;
      quarantined_cases: unknown[];
      grounding_passed: boolean;
      smoke_passed: boolean;
      tokens_used: number;
      generation_ms: number;
    }>('/api/suites/generate', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  reviewSuite: (
    suiteId: string,
    payload: { action: 'approve' | 'reject' | 'freeze'; reviewer_id: string; expected_version: number; target_version?: string }
  ) =>
    requestJson<TestSuite>(`/api/suites/${suiteId}/review`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  rollbackSuite: (suiteId: string, toVersion: number, operatorId: string) =>
    requestJson<TestSuite>(`/api/suites/${suiteId}/rollback`, {
      method: 'POST',
      body: JSON.stringify({ to_version: toVersion, operator_id: operatorId }),
    }),
  listRuns: () => requestJson<{ total: number; runs: RegressionRun[] }>('/api/runs'),
  runSuite: (suiteId: string) =>
    requestJson<RegressionRun>(`/api/runs/${suiteId}`, { method: 'POST' }),
  runAllApproved: () =>
    requestJson<{ executed_count: number; passed_count: number; failed_count: number; skipped: string[]; runs: RegressionRun[] }>(
      '/api/runs/batch-approved',
      { method: 'POST' }
    ),
  triageRun: (runId: string, useLiveLlm = true) =>
    requestJson<{
      run_id: string;
      classification: 'REAL_BUG' | 'SCRIPT_STALE' | 'TEST_DEFECT';
      defect_report: DefectReport | null;
      healing_proposal: HealingProposal | null;
    }>(`/api/runs/${runId}/triage`, {
      method: 'POST',
      body: JSON.stringify({ use_live_llm: useLiveLlm }),
    }),
  listDefects: () => requestJson<{ total: number; defects: DefectReport[] }>('/api/defects'),
  listHealings: () => requestJson<{ total: number; proposals: HealingProposal[] }>('/api/healings'),
  reviewHealing: (
    proposalId: string,
    payload: { action: 'approve' | 'reject'; reviewer_id: string; expected_version: number; target_version?: string }
  ) =>
    requestJson<HealingProposal>(`/api/healings/${proposalId}/review`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  searchKnowledge: (payload: {
    query: string;
    top_k: number;
    enable_rewrite: boolean;
    max_per_section: number | null;
    enable_rerank: boolean;
  }) =>
    requestJson<KnowledgeSearchResponse>('/api/knowledge/search', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  listKnowledgeChunks: (docType?: string) =>
    requestJson<{
      total: number;
      chunks: Array<{
        chunk_id: string;
        doc_type: string;
        module: string;
        section_id: string;
        section_title: string;
        http_method: string;
        endpoint_path: string;
        content: string;
      }>;
    }>(`/api/knowledge/chunks${docType ? `?doc_type=${encodeURIComponent(docType)}` : ''}`),
  getAccountPool: () =>
    requestJson<{ total: number; busy: number; available: number; accounts: AccountStatusItem[] }>(
      '/api/accounts/pool'
    ),
  runPoolBurstStress: () =>
    requestJson<{
      concurrent_workers: number;
      pool_size: number;
      total_leases: number;
      overlap_violations: number;
      elapsed_ms: number;
      throughput_leases_per_sec: number;
    }>('/api/accounts/stress', { method: 'POST' }),
  listExperiences: (viewerId?: string) =>
    requestJson<{ total: number; experiences: ExperienceNote[] }>(
      `/api/experiences${viewerId ? `?viewer_id=${encodeURIComponent(viewerId)}` : ''}`
    ),
  createExperience: (payload: {
    owner_id: string;
    tier: 'personal' | 'pending_review';
    module: string;
    title: string;
    content: string;
    applicable_version: string;
    everywhere: boolean;
  }) =>
    requestJson<ExperienceNote>('/api/experiences', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  reviewExperience: (noteId: string, action: 'approve' | 'freeze', reviewerId: string) =>
    requestJson<ExperienceNote>(`/api/experiences/${noteId}/review`, {
      method: 'POST',
      body: JSON.stringify({ action, reviewer_id: reviewerId }),
    }),
};
