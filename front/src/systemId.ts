/** 这个页面正在看哪个系统。每次请求都带上，后端按它取问题、资料和套件。 */
export const DEFAULT_SYSTEM = 'default';
const KEY = 'tp-system';

function saved(): string {
  try {
    return localStorage.getItem(KEY) || DEFAULT_SYSTEM;
  } catch {
    return DEFAULT_SYSTEM; // 无痕模式等情况下记不住，用默认的
  }
}
let now = saved();

/** 读一次就记在页面里：另一个标签页切走了，这一页还是原来那个，不会看着甲、测的是乙 */
export const systemId = () => now;
export function pickSystem(id: string) {
  now = id;
  try {
    localStorage.setItem(KEY, id);
  } catch {
    // 记不住也不影响这次切换
  }
}
