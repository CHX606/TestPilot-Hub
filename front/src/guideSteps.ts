export type View = 'bugs' | 'suites' | 'runs' | 'knowledge' | 'team' | 'system' | 'accounts' | 'settings';

/** 教程分成几段：每段只在用得上的时候出现一次，看过的记在账号上。 */
export type TourId = 'start' | 'bugs' | 'suites' | 'runs' | 'system' | 'accounts';

export interface GuideProgress {
  done: string[];
  /** 用户点过“跳过”：不再自动弹出，仍然可以从问号按钮打开 */
  off: boolean;
}

export interface GuideStep {
  id: string;
  /** 指向哪里：对应元素上的 data-guide；不填就是居中的卡片 */
  target?: string;
  title: string;
  body: string;
  /** 走到这一步前先把页面切过去 */
  enter?: () => void;
  /** 高亮的地方点下去和“下一步”是同一件事 */
  clickable?: boolean;
  /** 目标不一定在：没有就马上跳过，不用等页面加载 */
  optional?: boolean;
  nextLabel?: string;
  /** 点“下一步”时替用户做的事 */
  act?: () => void;
  art?: 'flow';
}

export interface GuideContext {
  name: string;
  isLead: boolean;
  /** 已经接入自己的系统；没接时测的是演示应用 */
  custom: boolean;
  go: (view: View) => void;
}

function keep(steps: Array<GuideStep | false>): GuideStep[] {
  return steps.filter((s): s is GuideStep => Boolean(s));
}

export function tourSteps(id: TourId, c: GuideContext): GuideStep[] {
  switch (id) {
    case 'start':
      return keep([
        {
          id: 'welcome',
          title: `${c.name}，欢迎来到 TestPilot`,
          body: '你给它需求文档和接口文档，AI 去测试环境里反复试，把和文档对不上的地方找出来。跟着箭头走一遍，大约一分钟。',
          nextLabel: '带我走一遍',
          art: 'flow',
        },
        !c.custom && {
          id: 'system',
          target: 'nav-system',
          title: c.isLead ? '先接入你们的系统' : '现在测的是演示应用',
          body: c.isLead
            ? '在“运行环境”里填测试环境的地址和几个测试账号，再到“知识库”上传文档。还没准备好也没关系，自带一个演示应用可以先试。'
            : '测试负责人接入你们自己的系统后，这里会自动换过去。之前可以放心拿演示应用练手。',
        },
        {
          id: 'bugs',
          target: 'nav-bugs',
          title: '让 AI 去找 bug',
          body: '最常用的一页。权限、状态、金额、并发，它一个方向一个方向地试。每个问题都重做一遍确认过，才会报给你。',
          enter: () => c.go('bugs'),
        },
        {
          id: 'suites',
          target: 'nav-suites',
          title: '把规则变成固定的测试',
          body: `描述一个功能，AI 写好用例和脚本，${c.isLead ? '你评审通过后启用' : '测试负责人评审后启用'}。以后每次改完代码都能重跑，不再花 AI 的钱。`,
        },
        {
          id: 'runs',
          target: 'nav-runs',
          title: '每次的结果在这里',
          body: '跑失败了，AI 会帮你分清是系统坏了，还是页面改版导致脚本过期。',
        },
        {
          id: 'help',
          target: 'help',
          title: '想不起来就点问号',
          body: '每一页怎么用，都能从这里再看一遍。',
          nextLabel: '开始用',
        },
      ]);
    case 'bugs':
      return [
        {
          id: 'focus',
          target: 'hunt-start',
          title: '选好怎么测，点“开始找”',
          body: '“测接口”快，适合查权限和金额；“测网页”会打开浏览器像人一样点。它会真的造数据，所以只能指向测试环境。',
          optional: true,
        },
        {
          id: 'list',
          target: 'hunt-list',
          title: '找到的问题都在这里',
          body: '点开能看到依据和复现步骤，可以直接复制成缺陷单。开发说修好了，点“全部再测一次”就知道，不花钱。',
          nextLabel: '知道了',
        },
      ];
    case 'suites':
      return [
        {
          id: 'new',
          target: 'suite-new',
          title: '从这里生成一套测试',
          body: '写清楚要测什么功能就行，不用写代码。通常几分钟后出来。',
        },
        {
          id: 'panel',
          target: 'suite-panel',
          optional: true,
          title: c.isLead ? '你来评审' : '等测试负责人评审',
          body: '看过用例，在这里启用，之后每次回归都会跑它。自己生成的，要由另一位负责人来审。',
          nextLabel: '知道了',
        },
      ];
    case 'runs':
      return [
        {
          id: 'all',
          target: 'run-all',
          title: '一次跑完所有启用的测试',
          body: '不用 AI，不花钱。每次发版前点一下。',
          nextLabel: '知道了',
        },
      ];
    case 'system':
      return [
        {
          id: 'target',
          target: 'target-setup',
          title: c.isLead ? '要测哪个系统，在这里填' : '现在测的是哪个系统',
          body: c.isLead
            ? '地址，加上每种角色一个测试账号。接口文档和需求文档在“知识库”里传，写得越清楚，找到的 bug 越多。'
            : '地址、测试账号和文档由测试负责人维护。文档缺了哪块，那一块就测不到，记得提醒补上。',
          nextLabel: '知道了',
        },
      ];
    case 'accounts':
      return [
        {
          id: 'invite',
          target: 'invite',
          title: '发个链接，同事自己加入',
          body: '对方打开后自己填名字、设密码。测试工程师能生成和运行测试，测试负责人还能评审、接入系统和管理账号。',
          nextLabel: '知道了',
        },
      ];
  }
}

const PAGE_TOURS: TourId[] = ['bugs', 'suites', 'runs', 'system', 'accounts'];

/** 每一页对应的小教程：第一次打开这一页时出现，问号按钮里也能单独打开。 */
export function pageTour(view: View): TourId | null {
  return PAGE_TOURS.find((t) => t === view) ?? null;
}
