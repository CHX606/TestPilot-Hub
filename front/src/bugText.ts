import type { Tone } from './format';
import { bugUrl } from './bugLink';
import type { Finding, FindingStatus, Severity, TraceItem } from './huntApi';

export const SEV: Record<Severity, { label: string; tone: Tone }> = {
  critical: { label: '严重', tone: 'danger' },
  major: { label: '一般', tone: 'attention' },
  minor: { label: '轻微', tone: 'neutral' },
};
export const STATUS: Record<FindingStatus, { label: string; tone: Tone }> = {
  OPEN: { label: '待确认', tone: 'attention' },
  CONFIRMED: { label: '等修复', tone: 'danger' },
  FIXED: { label: '已修好', tone: 'ok' },
  IGNORED: { label: '不算问题', tone: 'neutral' },
  REJECTED: { label: '没采纳', tone: 'neutral' },
};

/** 网页问题的“模块”其实是网址里的一段，带上斜杠才看得出是哪个页面 */
export const moduleText = (f: Finding) => (f.kind === 'web' && f.module !== '首页' ? `/${f.module} 页面` : f.module);
/** 说了等于没说的模块名，卡片上不占地方 */
export const NO_MODULE = ['首页', '其他'];

export const statusText = (t: TraceItem) => (t.web ? '' : Array.isArray(t.status) ? t.status.join('、') : String(t.status || '没有响应'));
const WEB_PATH: Record<string, string> = {
  value: '填的内容', number: '显示的数', count: '的数量', texts: '的内容', numbers: '的数', sum: '加起来', visible: '是否显示', enabled: '是否可用', checked: '是否勾选', clickable: '能不能点到',
  url: '网址', dialog: '弹窗', errors: '页面脚本报错', bad: '服务端报错', writes: '写请求的状态码', overflow: '页面横向多出的像素', opened: '新标签页', download: '下载的文件',
  contrast: '文字和背景的对比度', covered: '被盖住的百分比', clipped: '文字被截断', loaded: '图片显示出来', width_pct: '宽度占比', width: '宽度', height: '高度', left: '左边位置', top: '上边位置',
};
const fileText = (f: NonNullable<TraceItem['files']>[number]) => `${f.name}${f.kb === undefined ? '' : `（${f.kb} KB）`}${f.text ? `（内容：${f.text}）` : ''}`;
/** 网址参数和内容都要写：只写一样，看的人会以为另一样没填 */
export const sentText = (t: TraceItem) =>
  [t.query && Object.keys(t.query).length ? `参数 ${JSON.stringify(t.query)}` : '', t.json ? JSON.stringify(t.json) : '', t.files?.length ? `上传 ${t.files.map(fileText).join('、')}` : ''].filter(Boolean).join(' ');

type Gap = Finding['failed'][number];
const whatText = (f: Gap) =>
  f.path in WEB_PATH ? `${f.where ?? ''}${WEB_PATH[f.path]}` : f.where ? `${f.where}的内容` : f.path === 'status' ? '状态码' : f.path === 'statuses' ? '各次状态码' : f.path === 'text' ? '内容' : `返回的 ${f.path.replace(/\$\.?/g, '')} `;
const OPS: Record<string, string> = { eq: '应该是', ne: '不应该是', in: '应该是其中之一', not_in: '不应该是', contains: '应该包含', not_contains: '不应该包含', exists: '应该有', absent: '不应该有', lt: '应该小于', le: '应该不大于', gt: '应该大于', ge: '应该不小于', len_eq: '数量应该是', unique: '不应该重复', sorted: '应该排好序', all_eq: '应该全是', count_eq: '成功次数应该是' };
const valueText = (v: unknown) => (v === null || v === undefined ? '' : v === '' ? '空的' : v === true ? '是' : v === false ? '否' : typeof v === 'string' ? v : JSON.stringify(v));
export const wantText = (f: Gap) => `${whatText(f)}${OPS[f.op] ?? f.op} ${valueText(f.expected)}`.trimEnd();
/** 对照表用：查的是哪一项、应该是多少。“应该是”写在表头，这里就不重复 */
export const fieldText = (f: Gap) => whatText(f).trim();
export const mustText = (f: Gap) =>
  f.op === 'eq' ? valueText(f.expected) : f.op === 'in' && Array.isArray(f.expected) ? f.expected.map(valueText).join(' 或 ') : `${(OPS[f.op] ?? f.op).replace(/^应该/, '')} ${valueText(f.expected)}`.trimEnd();
export const gotText = (f: Gap) => f.said || f.actual || '是空的';

/** 操作的对象。没有名字的上传框只有选择器，换成人话 */
export const pathText = (t: TraceItem) => t.path.replace('「input[type=file]」', '文件选择框');
export const stepText = (t: TraceItem) =>
  `${t.as === 'anonymous' ? '不登录' : `用 ${t.as}`}${t.parallel > 1 ? `同时发 ${t.parallel} 次` : ''} ${t.method} ${pathText(t)}${sentText(t) ? ` ${sentText(t)}` : ''}${t.web ? '' : ` → ${statusText(t)}`}`;

const quote = (s: string) => `'${s.replace(/'/g, "'\\''")}'`;
/** 带文件的请求按表单发：列表拆成几个同名字段，对象转成 JSON，和平台发的一样 */
const formParts = (t: TraceItem) => [
  ...(t.files ?? []).map((f) => `-F ${quote(`${f.field}=@${f.name}`)}`),
  ...Object.entries((t.json ?? {}) as Record<string, unknown>).filter(([, v]) => v !== null)
    .flatMap(([k, v]) => (Array.isArray(v) ? v : [v]).map((x) => `--form-string ${quote(`${k}=${typeof x === 'object' ? JSON.stringify(x) : String(x)}`)}`)),
];
/** 这一步的 curl。令牌不在浏览器里，也不该到处贴，所以留个位置让人自己填。以前存的步骤没记登录写法，当时只有 Bearer 一种 */
export function curlText(t: TraceItem, base: string): string {
  const query = new URLSearchParams(Object.entries(t.query ?? {}).flatMap(([k, v]) => (Array.isArray(v) ? v : [v]).map((x) => [k, String(x)])));
  const url = `${base.replace(/\/$/, '')}${t.path}${query.size ? `${t.path.includes('?') ? '&' : '?'}${query}` : ''}`;
  const login = t.as === 'anonymous' ? '' : (t.login ?? 'Authorization: Bearer {token}');
  const at = login.indexOf(': ');
  const headers = { ...(login ? { [login.slice(0, at)]: login.slice(at + 2).replace('{token}', `<${t.as} 的令牌>`) } : {}), ...(t.json && !t.files?.length ? { 'Content-Type': 'application/json' } : {}), ...t.headers };
  const body = t.files?.length ? formParts(t) : t.json ? [`-d ${quote(JSON.stringify(t.json))}`] : [];
  const notes = [t.parallel > 1 ? `# 原来是同时发 ${t.parallel} 次\n` : '', t.files?.length ? `# 先在当前目录准备好 ${t.files.map(fileText).join('、')}\n` : ''].join('');
  return [`${notes}curl -X ${t.method} ${quote(url)}`, ...Object.entries(headers).map(([k, v]) => `-H ${quote(`${k}: ${v}`)}`), ...body].join(' \\\n  ');
}

/** 能直接贴进任何缺陷系统的文字 */
export function ticketText(f: Finding): string {
  return [
    `【${SEV[f.severity].label}】${f.title}`,
    f.impact && `影响：${f.impact}`,
    f.rule && `依据：${f.rule}`,
    ...f.failed.map((x) => `问题：${wantText(x)}，实际：${gotText(x)}${x.why ? `（${x.why}）` : ''}`),
    '\n复现步骤：',
    ...f.trace.map((t, i) => `${i + 1}. ${stepText(t)}`),
    f.code && `\n${f.code.sure ? '出错的代码' : '可能相关的代码'}：${f.code.places.map((p) => `${p.file}:${p.line}`).join('、')}\n原因：${f.code.cause}${f.code.fix ? `\n建议：${f.code.fix}` : ''}`,
    f.suggestion && `\n排查方向：${f.suggestion}`,
    `\n编号：${f.finding_id}`,
    `链接：${bugUrl(f.finding_id)}`,
  ].filter(Boolean).join('\n');
}
