export type Tone = 'neutral' | 'active' | 'attention' | 'ok' | 'danger';

export const SUITE_STATUS: Record<string, { label: string; tone: Tone }> = {
  DRAFT: { label: '草稿', tone: 'neutral' },
  PENDING_REVIEW: { label: '待评审', tone: 'attention' },
  APPROVED: { label: '已启用', tone: 'ok' },
  REJECTED: { label: '已驳回', tone: 'danger' },
  FROZEN: { label: '已停用', tone: 'neutral' },
};

export const RUN_STATUS: Record<string, { label: string; tone: Tone }> = {
  PASSED: { label: '通过', tone: 'ok' },
  NEEDS_TRIAGE: { label: '失败 · 待分析', tone: 'attention' },
  REAL_BUG: { label: '发现缺陷', tone: 'danger' },
  BLOCKED: { label: '没测成', tone: 'attention' },
  HEALING_PROPOSED: { label: '脚本待修复', tone: 'attention' },
  HEALED: { label: '脚本已修复', tone: 'neutral' },
};

export const NOTE_STATUS: Record<string, { label: string; tone: Tone }> = {
  PENDING_REVIEW: { label: '待审核', tone: 'attention' },
  PUBLISHED: { label: '团队共享', tone: 'ok' },
  FROZEN: { label: '没采纳', tone: 'neutral' },
  DRAFT: { label: '只有我看得到', tone: 'neutral' },
};

export const PEOPLE: Record<string, { name: string; role: string }> = {
  qa_lead_zhou: { name: '周', role: '测试负责人' },
  qa_lin: { name: '林', role: '接口与安全测试' },
  qa_chen: { name: '陈', role: 'UI 自动化' },
  qa_alice: { name: 'Alice', role: '业务测试' },
  qa_bob: { name: 'Bob', role: '业务测试' },
};

/** 后端给的账号到名字的对照；演示账号没有时用上面写死的 */
let names: Record<string, string> = {};
export function setPeople(map: Record<string, string>) {
  names = map;
}

export const ROLE_LABEL: Record<string, string> = { lead: '测试负责人', tester: '测试工程师' };
export const ROLE_DOES: Record<string, string> = {
  lead: '能评审测试、接入被测系统、管理账号',
  tester: '能让 AI 找 bug、生成和运行测试',
};

export function personName(id: string | null | undefined): string {
  if (!id) return '';
  if (names[id]) return names[id];
  return PEOPLE[id]?.name ?? id.replace(/^qa_/, '');
}

export function timeAgo(iso: string, now = Date.now()): string {
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return '';
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 45) return '刚刚';
  const m = Math.round(s / 60);
  if (m < 60) return `${m} 分钟前`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h} 小时前`;
  const d = Math.round(h / 24);
  if (d < 30) return `${d} 天前`;
  return new Date(t).toLocaleDateString('zh-CN');
}

export function duration(ms: number): string {
  if (!ms && ms !== 0) return '—';
  if (ms >= 60_000) return `${(ms / 60_000).toFixed(1)} 分钟`;
  if (ms >= 1000) return `${(ms / 1000).toFixed(1)} 秒`;
  return `${Math.round(ms)} 毫秒`;
}

export function formatTokens(n: number): string {
  if (n >= 10_000) return `${(n / 1000).toFixed(n >= 100_000 ? 0 : 1)}k`;
  return n.toLocaleString('zh-CN');
}

export function pct(v: number): string {
  return `${(v * 100).toFixed(v >= 0.995 || v === 0 ? 0 : 1)}%`;
}

export const DIMENSION: Record<string, string> = {
  functional: '功能',
  boundary: '边界',
  idor_auth: '越权',
  concurrency: '并发',
  idempotency: '幂等',
  security: '安全',
  accessibility: '无障碍',
  ui: '界面',
  negative: '异常',
  teardown: '清理',
  cleanup: '清理',
  authorization: '权限',
  state_transition: '状态流转',
  validation: '输入校验',
  data_protection: '数据保护',
  visibility: '可见性',
};

export const DOC_TYPE: Record<string, string> = {
  prd: '需求文档',
  openapi: '接口文档',
  defect: '历史缺陷',
  glossary: '术语',
};

/** 从 unified diff 统计增删行数 */
export function diffStat(diff: string): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const ln of (diff || '').split('\n')) {
    if (ln.startsWith('+++') || ln.startsWith('---')) continue;
    if (ln.startsWith('+')) added += 1;
    else if (ln.startsWith('-')) removed += 1;
  }
  return { added, removed };
}
