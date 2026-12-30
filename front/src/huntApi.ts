import { requestJson } from './api';
import { systemId } from './systemId';

export type Severity = 'critical' | 'major' | 'minor';
export type HuntKind = 'api' | 'web';
export type FindingStatus = 'OPEN' | 'CONFIRMED' | 'FIXED' | 'IGNORED' | 'REJECTED';

export interface ProbeStep {
  id: string;
  as?: string;
  method?: string;
  path: string;
  query?: Record<string, unknown>;
  headers?: Record<string, unknown>;
  json?: unknown;
  parallel?: number;
}

export interface TraceItem {
  id: string;
  as: string;
  method: string;
  path: string;
  query: Record<string, unknown> | null;
  json: unknown;
  /** 上传的文件：只记名字、文字和大小，内容是平台现做的 */
  files?: { field: string; name: string; text?: string; kb?: number }[];
  parallel: number;
  status: number | number[];
  response: string;
  headers?: Record<string, string>;
  /** 登录用的请求头怎么写，如 Authorization: Token {token}。空的表示这一步没带登录 */
  login?: string;
  /** 网页上的操作：没有状态码，response 是页面上的变化 */
  web?: boolean;
}

/** 代码里的一处：code 是前后几行，从第 from 行开始 */
export interface CodePlace {
  file: string;
  line: number;
  from: number;
  code: string;
  why: string;
}

export interface Finding {
  finding_id: string;
  hunt_id: string;
  kind: HuntKind;
  title: string;
  rule: string;
  severity: Severity;
  status: FindingStatus;
  steps: ProbeStep[];
  failed: Array<{ step: string; path: string; op: string; expected: unknown; actual: string; why: string; where?: string; /** 实际情况，后端已经说成人话 */ said?: string }>;
  trace: TraceItem[];
  reproduced: string;
  reason: string;
  suggestion: string;
  note: string;
  handled_by: string;
  /** 一句话说清影响谁 */
  impact: string;
  /** 文档没写清楚，要人来定 */
  unsure: boolean;
  module: string;
  owner: string;
  /** 加进回归了：每次回归都会重放它 */
  in_regression: boolean;
  /** 评审判成同一个问题的其他报告 */
  twins: Array<{ title: string; reason: string; trace: TraceItem[]; failed: Finding['failed'] }>;
  /** check 是复测：to 是测完的状态（跑不下去是 ERROR），was / now 是前后各看到什么 */
  log: Array<{ at: string; by: string; what: 'status' | 'owner' | 'check' | 'regression'; to: string; note?: string; was?: string; now?: string }>;
  /** 是哪段代码造成的；没找过是 null */
  code: { places: CodePlace[]; cause: string; fix: string; sure: boolean } | null;
  created_at: string;
  checked_at: string;
}

/** 依据那句话在资料里的原文；hits 是对上的那几句 */
export interface RuleSource {
  filename: string;
  section: string;
  content: string;
  hits: string[];
}

export interface Hunt {
  hunt_id: string;
  creator_id: string;
  focus: string;
  depth: 'quick' | 'normal' | 'deep';
  kind: HuntKind;
  status: 'RUNNING' | 'DONE' | 'STOPPED' | 'FAILED';
  target_url: string;
  error: string;
  events: Array<{ at: string; text: string }>;
  summary: {
    found?: number;
    critical?: number;
    requests?: number;
    tokens?: number;
    seconds?: number;
    rules_tested?: string[];
    rules_untested?: string[];
    /** 这一轮哪里没测成：模型断过、系统没回应、令牌过期 */
    troubles?: string[];
    rejected?: number;
  };
  started_at: string;
  finished_at: string;
}

const post = <T,>(url: string, body?: unknown) => requestJson<T>(url, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) });

export const huntApi = {
  hunts: async () => (await requestJson<{ items: Hunt[] }>('/api/hunts')).items,
  findings: async () => (await requestJson<{ items: Finding[] }>('/api/findings')).items,
  assign: (id: string, owner: string) => post<Finding>(`/api/findings/${encodeURIComponent(id)}/owner`, { owner }),
  /** 下载链接带不了请求头，系统写在网址里 */
  reportUrl: () => `/api/findings/report?system=${encodeURIComponent(systemId())}`,
  shotUrl: (id: string) => `/api/findings/${encodeURIComponent(id)}/shot`,
  source: async (id: string) => (await requestJson<{ source: RuleSource | null }>(`/api/findings/${encodeURIComponent(id)}/source`)).source,
  start: (p: { focus: string; depth: Hunt['depth']; kind: HuntKind; use_code: boolean }) => post<Hunt>('/api/hunts', p),
  stop: (id: string) => post<Hunt>(`/api/hunts/${encodeURIComponent(id)}/stop`),
  handle: (id: string, status: FindingStatus, note = '') => post<Finding>(`/api/findings/${encodeURIComponent(id)}`, { status, note }),
  /** suite_on 是 false 表示“Bug 复查”被停用了，加了也不会跑 */
  setRegression: (id: string, on: boolean) => post<Finding & { suite_on: boolean }>(`/api/findings/${encodeURIComponent(id)}/regression`, { on }),
  recheck: (id: string) => post<Finding>(`/api/findings/${encodeURIComponent(id)}/recheck`),
  locate: (id: string) => post<Finding>(`/api/findings/${encodeURIComponent(id)}/locate`),
  recheckAll: () => post<{ checked: number; fixed: number; items: Finding[] }>('/api/findings/recheck'),
};
