import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, Monitor, Moon, Sun } from 'lucide-react';
import { UNAUTHORIZED_EVENT, clearLegacyToken, hubApi, type AuthMethods, type HubUser, type SystemItem } from './api';
import { AccountsView } from './AccountsView';
import { NotificationBell } from './NotificationBell';
import type { HubNotification } from './types';
import { KnowledgeView } from './KnowledgeView';
import { openBug } from './bugLink';
import { BugsView } from './BugsView';
import { RunsView } from './RunsView';
import { SuiteSide } from './SuiteSide';
import { NewSuiteForm, SuiteDetail, SuiteList } from './SuitesView';
import { SystemPicker } from './SystemPicker';
import { useSystems, type Arrive } from './system';
import { TargetSetup } from './TargetSetup';
import { SystemView, type StressResult } from './SystemView';
import { TeamView } from './TeamView';
import type {
  AccountStatusItem,
  DashboardOverview,
  DefectReport,
  ExperienceNote,
  HealingProposal,
  RegressionRun,
  TargetFaultFlags,
  TestSuite,
} from './types';
import { Empty } from './ui';
import { AccountMenu } from './AccountMenu';
import { ROLE_LABEL, setPeople } from './format';
import { Guide, HelpMenu } from './Guide';
import { pageTour, tourSteps, type GuideStep, type TourId, type View } from './guideSteps';
import { InvitePage, takeInviteToken } from './InvitePage';
import { Login } from './Login';
import { SettingsView } from './SettingsView';
import { Sheet } from './Sheet';
import { Sidebar, type NavItem } from './Sidebar';
import { SuiteHead } from './SuiteHead';

type Theme = 'system' | 'light' | 'dark';
/** 换系统后留在原来那一页 */
const KEEP: View[] = ['bugs', 'suites', 'runs', 'knowledge', 'system'];

function readPref(key: string, fallback: string): string {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch {
    return fallback;
  }
}
function writePref(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // 无痕模式等情况下忽略
  }
}
function applyTheme(t: Theme) {
  if (t === 'system') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', t);
}
const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));

function Workspace({
  me,
  methods,
  systems,
  system,
  arrive,
  onSwitch,
  onSystems,
  onGuide,
  onLogout,
}: {
  me: HubUser;
  methods: AuthMethods;
  systems: SystemItem[];
  /** 正在看的系统。换系统时整个工作区重新来过，不会留着上一个系统的内容 */
  system: string;
  arrive: Arrive;
  onSwitch: (id: string, to: Arrive) => void;
  onSystems: () => Promise<void>;
  onGuide: (done: string[], off?: boolean) => void;
  onLogout: () => void;
}) {
  const persona = me.user_id;
  const [view, setView] = useState<View>(arrive.view);
  const [theme, setTheme] = useState<Theme>(() => readPref('tp-theme', 'system') as Theme);
  const [overview, setOverview] = useState<DashboardOverview | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [suites, setSuites] = useState<TestSuite[]>([]);
  const [suiteDetail, setSuiteDetail] = useState<TestSuite | null>(null);
  const [selectedSuiteId, setSelectedSuiteId] = useState<string | null>(arrive.suiteId ?? null);
  const [notifs, setNotifs] = useState<{ items: HubNotification[]; unread: number }>({ items: [], unread: 0 });

  useEffect(() => {
    const load = () =>
      hubApi
        .notifications()
        .then((r) => setNotifs({ items: r.items ?? [], unread: r.unread ?? 0 }))
        .catch(() => undefined);
    void load();
    const id = window.setInterval(load, 15_000);
    return () => window.clearInterval(id);
  }, []);
  const [composing, setComposing] = useState(false);
  const [runs, setRuns] = useState<RegressionRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [defects, setDefects] = useState<DefectReport[]>([]);
  const [healings, setHealings] = useState<HealingProposal[]>([]);
  const [notes, setNotes] = useState<ExperienceNote[]>([]);
  const [accounts, setAccounts] = useState<AccountStatusItem[]>([]);
  const [stress, setStress] = useState<StressResult | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [toast, setToast] = useState<{ text: string; tone: 'ok' | 'danger' } | null>(null);

  useEffect(() => applyTheme(theme), [theme]);

  const notify = useCallback((text: string, tone: 'ok' | 'danger' = 'ok') => {
    setToast({ text, tone });
    window.setTimeout(() => setToast((c) => (c?.text === text ? null : c)), 4500);
  }, []);
  useEffect(() => {
    if (arrive.note) notify(arrive.note, arrive.tone);
  }, [arrive, notify]);

  const loadAll = useCallback(async () => {
    try {
      const [ov, s, r, d, h, n, pool, people] = await Promise.all([
        hubApi.getOverview(),
        hubApi.listSuites(persona),
        hubApi.listRuns(),
        hubApi.listDefects(),
        hubApi.listHealings(),
        hubApi.listExperiences(persona),
        hubApi.getAccountPool(),
        hubApi.people(),
      ]);
      setPeople(people);
      setOverview(ov);
      setSuites(s.suites);
      setRuns(r.runs);
      setDefects(d.defects);
      setHealings(h.proposals);
      setNotes(n.experiences);
      setAccounts(pool.accounts);
      setLoadError(null);
      setSelectedSuiteId((cur) => (cur && s.suites.some((x) => x.suite_id === cur) ? cur : null));
    } catch (e) {
      setLoadError(errText(e));
    }
  }, [persona]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const loadSuite = useCallback(
    async (id: string) => {
      try {
        setSuiteDetail(await hubApi.getSuite(id));
      } catch (e) {
        notify(`读取套件失败：${errText(e)}`, 'danger');
      }
    },
    [notify]
  );

  useEffect(() => {
    if (selectedSuiteId) void loadSuite(selectedSuiteId);
  }, [selectedSuiteId, loadSuite]);

  const canReview = me.role === 'lead';
  const suite = suiteDetail && suiteDetail.suite_id === selectedSuiteId ? suiteDetail : null;

  const act = async (key: string, fn: () => Promise<void>, fail: string) => {
    setBusy(key);
    try {
      await fn();
    } catch (e) {
      notify(`${fail}：${errText(e)}`, 'danger');
    } finally {
      setBusy(null);
    }
  };

  // ===== 套件 =====

  const generate = (p: { title: string; requirement: string; type: 'api' | 'ui'; tier: string; exclusive: boolean }) =>
    act(
      'generate',
      async () => {
        const res = await hubApi.generateSuite({
          title: p.title,
          requirement_input: p.requirement,
          target_type: p.type,
          role_required: 'member_a',
          exclusive_env: p.exclusive,
          visibility_tier: p.tier,
          creator_id: persona,
          run_smoke_check: true,
          use_live_llm: true,
        });
        notify(`已生成 ${res.valid_cases_count} 条用例${res.smoke_passed ? '，正常系统试跑通过' : '，但在正常系统上试跑没通过，暂时不能启用'}`);
        setComposing(false);
        await loadAll();
        setSelectedSuiteId(res.suite.suite_id);
        setSuiteDetail(res.suite);
      },
      '生成失败'
    );

  const reviewSuite = (action: 'approve' | 'reject' | 'freeze') =>
    suite &&
    act(
      'review',
      async () => {
        const updated = await hubApi.reviewSuite(suite.suite_id, {
          action,
          reviewer_id: persona,
          expected_version: suite.version,
        });
        setSuiteDetail(updated);
        notify({ approve: '已启用', reject: '已驳回', freeze: '已停用' }[action]);
        await loadAll();
      },
      '操作失败'
    );

  const rollbackSuite = (toVersion: number) =>
    suite &&
    act(
      'review',
      async () => {
        setSuiteDetail(await hubApi.rollbackSuite(suite.suite_id, toVersion, persona));
        notify(`已恢复到第 ${toVersion} 版`);
        await loadAll();
      },
      '恢复失败'
    );

  const openSuite = (id: string) => {
    setComposing(false);
    setSelectedSuiteId(id);
    setView('suites');
  };

  const openRun = (runId: string) => {
    setSelectedRunId(runId);
    setView('runs');
  };

  const showBug = (id: string) => {
    openBug(id);
    setView('bugs');
  };

  const runSuite = () =>
    suite &&
    act(
      'run',
      async () => {
        const run = await hubApi.runSuite(suite.suite_id);
        notify(run.passed ? '回归通过' : run.triage_status === 'REAL_BUG' ? '有 bug 还在' : run.triage_status === 'BLOCKED' ? '有的没测成' : '回归失败，可以让 AI 分析原因', run.passed ? 'ok' : 'danger');
        await loadAll();
        openRun(run.run_id);
      },
      '运行失败'
    );

  // ===== 回归 =====

  const runAll = () =>
    act(
      'run-all',
      async () => {
        const res = await hubApi.runAllApproved();
        notify(
          `运行了 ${res.executed_count} 个套件：通过 ${res.passed_count}，失败 ${res.failed_count}${res.skipped.length ? `；测试账号不够用，${res.skipped.length} 个没跑：${res.skipped.join('、')}` : ''}`,
          res.failed_count || res.skipped.length ? 'danger' : 'ok'
        );
        await loadAll();
        if (res.runs[0]) setSelectedRunId(res.runs[0].run_id);
      },
      '运行失败'
    );

  const triage = (runId: string) =>
    act(
      'triage',
      async () => {
        const res = await hubApi.triageRun(runId, true);
        notify(res.classification === 'REAL_BUG' ? '判定为被测系统缺陷，已生成缺陷报告' : res.classification === 'TEST_DEFECT' ? '这个测试从没通过过，更可能是测试本身写错了，没有开缺陷单' : '判定为脚本过期，已生成修复');
        await loadAll();
      },
      '分析失败'
    );

  const reviewHealing = (p: HealingProposal, action: 'approve' | 'reject') =>
    act(
      'healing',
      async () => {
        await hubApi.reviewHealing(p.proposal_id, { action, reviewer_id: persona, expected_version: p.version });
        notify(action === 'approve' ? '已采纳修复，套件已更新' : '已标记为不采纳');
        await loadAll();
      },
      '操作失败'
    );

  // ===== 其他 =====

  const search = async (p: { query: string; rewrite: boolean; dedup: boolean; rerank: boolean }) => {
    try {
      return await hubApi.searchKnowledge({
        query: p.query,
        top_k: 5,
        enable_rewrite: p.rewrite,
        max_per_section: p.dedup ? 2 : null,
        enable_rerank: p.rerank,
      });
    } catch (e) {
      notify(`搜索失败：${errText(e)}`, 'danger');
      return null;
    }
  };

  const reviewNote = (n: ExperienceNote, action: 'approve' | 'freeze') =>
    act(
      'note',
      async () => {
        await hubApi.reviewExperience(n.note_id, action, persona);
        notify(action === 'approve' ? '已发布给团队' : '已标记为不采纳');
        await loadAll();
      },
      '操作失败'
    );

  const createNote = async (p: { title: string; content: string; module: string; version: string; share: boolean; everywhere: boolean }) => {
    setBusy('note');
    try {
      await hubApi.createExperience({
        owner_id: persona,
        tier: p.share ? 'pending_review' : 'personal',
        module: p.module || 'general',
        title: p.title,
        content: p.content,
        applicable_version: p.version || 'v1.0',
        everywhere: p.everywhere,
      });
      notify(p.share ? '已提交，等测试负责人审核' : '已保存');
      await loadAll();
      return true;
    } catch (e) {
      notify(`保存失败：${errText(e)}`, 'danger');
      return false;
    } finally {
      setBusy(null);
    }
  };

  const toggleFault = (key: keyof TargetFaultFlags) =>
    overview &&
    act(
      'fault',
      async () => {
        const flags = { ...overview.target.fault_flags, [key]: !overview.target.fault_flags[key] };
        const updated = await hubApi.updateTargetFaults(flags);
        setOverview({ ...overview, target: updated });
      },
      '切换失败'
    );

  const runStress = () =>
    act(
      'stress',
      async () => {
        setStress(await hubApi.runPoolBurstStress());
        setAccounts((await hubApi.getAccountPool()).accounts);
      },
      '测试失败'
    );

  const cycleTheme = () => {
    const next: Theme = theme === 'system' ? 'light' : theme === 'light' ? 'dark' : 'system';
    setTheme(next);
    writePref('tp-theme', next);
  };
  const themeLabel = { system: '跟随系统', light: '浅色', dark: '深色' }[theme];

  // ===== 新手引导 =====
  const [tour, setTour] = useState<{ id: TourId; steps: GuideStep[] } | null>(null);
  // 刚看完一段，人还停在原地时不接着弹下一段；换了页面再说
  const [quietAt, setQuietAt] = useState<View | null>(null);
  const guide = me.guide;
  const pageTourId = pageTour(view);
  const openTour = (id: TourId) =>
    setTour({ id, steps: tourSteps(id, { name: me.display_name, isLead: canReview, custom: Boolean(overview?.target.custom), go: setView }) });
  const openTourRef = useRef(openTour);
  openTourRef.current = openTour;
  let autoTour: TourId | null = null;
  if (guide && !guide.off && !tour && overview) {
    autoTour = !guide.done.includes('start') ? 'start' : view === quietAt ? null : pageTourId;
    if (autoTour && guide.done.includes(autoTour)) autoTour = null;
  }
  useEffect(() => {
    if (!autoTour) return;
    const id = window.setTimeout(() => openTourRef.current(autoTour), 450); // 等页面排好版
    return () => window.clearTimeout(id);
  }, [autoTour]);
  const closeTour = (skipped: boolean) => {
    if (!tour) return;
    const opening = tour.id === 'start';
    onGuide([tour.id], skipped && opening ? true : undefined);
    if (skipped && opening) notify('已跳过。想看的时候，点问号按钮');
    setQuietAt(view);
    setTour(null);
  };

  const pendingSuites = suites.filter((s) => s.status === 'PENDING_REVIEW').length;
  const runsTodo = runs.filter((r) => r.triage_status === 'NEEDS_TRIAGE' || r.triage_status === 'HEALING_PROPOSED').length;
  const pendingNotes = notes.filter((n) => n.status === 'PENDING_REVIEW').length;

  const groups = [
    { label: '检验', items: [{ id: 'bugs', label: '找 bug' }, { id: 'suites', label: '测试套件', todo: pendingSuites }, { id: 'runs', label: '回归', todo: runsTodo }] },
    { label: '依据', items: [{ id: 'knowledge', label: '知识库' }, { id: 'team', label: '团队经验', todo: pendingNotes }] },
    { label: '管理', items: [{ id: 'system', label: '运行环境' }, ...(me.role === 'lead' ? [{ id: 'accounts', label: '账号管理' }] : [])] },
  ] as Array<{ label: string; items: NavItem[] }>;
  /** 点左栏就是回到这一页的开头，不停在上次打开的那一条里 */
  const go = (to: View) => {
    openBug('');
    void loadAll(); // 换页时顺手刷新，同事改过的、系统恢复了都能看到
    setView(to);
    setComposing(false);
    setSelectedSuiteId(null);
    setSelectedRunId(null);
  };

  /** 提醒和链接可能是别的系统的：先切过去。返回 false 表示就在当前系统 */
  const moved = async (ref: string, to: Arrive) => {
    const owner = await hubApi.systemOf(ref).catch(() => null);
    if (!owner || owner.id === system) return false;
    onSwitch(owner.id, { ...to, note: `已切到${systems.find((x) => x.id === owner.id)?.name ?? '另一个系统'}` });
    return true;
  };

  const openNotification = async (n: HubNotification) => {
    if (!n.read_at) {
      try {
        setNotifs(await hubApi.markRead([n.notification_id]));
      } catch {
        // 标记失败不影响跳转
      }
    }
    if (n.kind === 'suite_review' || n.kind === 'suite_result') {
      if (!n.ref_id) setView('suites');
      else if (!(await moved(n.ref_id, { view: 'suites', suiteId: n.ref_id }))) openSuite(n.ref_id);
    } else if (n.kind === 'hunt_done' && (await moved(n.ref_id, { view: 'bugs' }))) {
      return;
    } else if (n.kind === 'hunt_done' || n.kind === 'finding_assigned') {
      openBug(n.kind === 'finding_assigned' ? n.ref_id : '');
      setView('bugs');
    } else if (n.kind === 'healing_review' && !(await moved(n.ref_id, { view: 'runs' }))) {
      setView('runs');
    }
  };

  return (
    <div className="app">
      <Sidebar
        groups={groups}
        view={view}
        onGo={go}
        system={overview && <SystemPicker items={systems} current={system} reachable={overview.target.reachable} onPick={(s) => { openBug(''); onSwitch(s.id, { view: KEEP.includes(view) ? view : 'bugs', note: `已切到${s.name}` }); }} onManage={() => go('system')} />}
        tools={
          <>
            <AccountMenu name={me.display_name} role={ROLE_LABEL[me.role]} onSettings={() => setView('settings')} onLogout={onLogout} />
            <NotificationBell
              items={notifs.items}
              unread={notifs.unread}
              onOpenItem={(n) => void openNotification(n)}
              onReadAll={() => void hubApi.markRead().then(setNotifs).catch(() => undefined)}
            />
            <HelpMenu onStart={() => openTour('start')} onPage={pageTourId ? () => openTour(pageTourId) : undefined} />
            <button type="button" className="icon-btn" onClick={cycleTheme} title={`配色：${themeLabel}`} aria-label={`配色：${themeLabel}`}>
              {theme === 'system' ? <Monitor size={15} /> : theme === 'light' ? <Sun size={15} /> : <Moon size={15} />}
            </button>
          </>
        }
      />

      {loadError && !overview && (
        <div className="fatal">
          <Empty title="连不上服务">{loadError}。确认后端已在 18000 端口启动后刷新页面。</Empty>
        </div>
      )}

      {!overview && !loadError && view !== 'accounts' && view !== 'settings' && (
        <div className="page-loading" role="status" aria-label="正在读取">
          <Loader2 size={20} className="spin" />
        </div>
      )}

      {view === 'accounts' && me.role === 'lead' && (
        <main className="page-wrap">
          <AccountsView viewerId={me.user_id} ssoName={methods.sso?.name} passwordLogin={methods.password} notify={notify} />
        </main>
      )}

      {view === 'settings' && (
        <main className="page-wrap">
          <SettingsView passwordLogin={methods.password} notify={notify} />
        </main>
      )}

      {overview && view === 'suites' && (
        <main className="page-wrap">
          {composing ? (
            <Sheet back="测试套件" onBack={() => setComposing(false)}>
              <NewSuiteForm busy={busy === 'generate'} onCancel={() => setComposing(false)} onCreate={(p) => void generate(p)} />
            </Sheet>
          ) : selectedSuiteId ? (
            <Sheet wide back="测试套件" onBack={() => setSelectedSuiteId(null)}>
              {suite && (
                <>
                  <SuiteHead
                    suite={suite}
                    canReview={canReview}
                    selfAuthored={suite.creator_id === persona}
                    soleLead={Boolean(me.sole_lead)}
                    busy={busy}
                    onReview={(a) => void reviewSuite(a)}
                    onRun={() => void runSuite()}
                  />
                  <div className="suite-body">
                    <SuiteDetail suite={suite} onOpenBug={showBug} />
                    <SuiteSide suite={suite} runs={runs} canReview={canReview} busy={Boolean(busy)} onRollback={(v) => void rollbackSuite(v)} onOpenRun={openRun} />
                  </div>
                </>
              )}
            </Sheet>
          ) : (
            <SuiteList suites={suites} custom={Boolean(overview.target.custom)} onNew={() => setComposing(true)} onSelect={openSuite} />
          )}
        </main>
      )}

      {overview && view === 'bugs' && (
        <main className="page-wrap">
          <BugsView custom={Boolean(overview.target.custom)} targetUrl={overview.target.url} reachable={overview.target.reachable} hasCode={Boolean(overview.target.has_code)} onRetry={() => void loadAll()} onRegression={() => void loadAll()} onMissing={(id) => void moved(id, { view: 'bugs' }).then((gone) => { if (!gone) { notify(`没找到 ${id}`, 'danger'); openBug(''); } })} me={me.user_id} notify={notify} />
        </main>
      )}

      {overview && view === 'runs' && (
        <RunsView
          runs={runs}
          defects={defects}
          healings={healings}
          selectedId={selectedRunId}
          onSelect={setSelectedRunId}
          canReview={canReview}
          busy={busy}
          onOpenSuite={openSuite}
          onOpenBug={showBug}
          onRunAll={() => void runAll()}
          onTriage={(id) => void triage(id)}
          onReviewHealing={(p, a) => void reviewHealing(p, a)}
        />
      )}

      {overview && view === 'knowledge' && (
        <main className="page-wrap">
          <KnowledgeView canEdit={me.role === 'lead'} notify={notify} onSearch={search} />
        </main>
      )}

      {overview && view === 'team' && (
        <main className="page-wrap">
          <TeamView
            notes={notes}
            viewerId={persona}
            canReview={canReview}
            soleLead={Boolean(me.sole_lead)}
            busy={busy}
            onReview={(n, a) => void reviewNote(n, a)}
            onCreate={createNote}
          />
        </main>
      )}

      {overview && view === 'system' && (
        <main className="page-wrap">
          <SystemView
            overview={overview}
            accounts={accounts}
            showDevTools={me.role === 'lead' && !overview.target.custom}
            setup={<TargetSetup canEdit={me.role === 'lead'} reachable={overview.target.reachable} error={overview.target.error} notify={notify} systems={systems} current={system} onSwitch={(id, note, tone) => { void onSystems(); onSwitch(id, { view: 'system', note, tone }); }} onChanged={() => { void onSystems(); void loadAll(); }} />}
            busy={busy}
            stress={stress}
            onToggleFault={(k) => void toggleFault(k)}
            onStress={() => void runStress()}
          />
        </main>
      )}

      {tour && <Guide key={tour.id} steps={tour.steps} onDone={() => closeTour(false)} onSkip={() => closeTour(true)} />}

      {toast && (
        <div className={`toast tone-${toast.tone}`} role="status">
          {toast.text}
        </div>
      )}
    </div>
  );
}

/** 统一登录失败时，后端跳回 /#sso_error=原因。 */
function readSsoError(): string | null {
  const m = /^#sso_error=(.*)$/.exec(window.location.hash);
  if (!m) return null;
  try {
    return decodeURIComponent(m[1]) || '公司登录失败';
  } catch {
    return m[1] || '公司登录失败';
  }
}

/** 登录闸门：没有有效登录时只显示登录页；登录后身份只来自后端返回的账号。 */
export default function App() {
  const [me, setMe] = useState<HubUser | null>(null);
  const [checking, setChecking] = useState(true);
  const [ssoError] = useState(() => readSsoError());
  const [loginError, setLoginError] = useState<string | null>(ssoError);
  const [methods, setMethods] = useState<AuthMethods>({ password: true, sso: null });
  const [invite, setInvite] = useState(() => takeInviteToken());
  const { items: systems, current: system, arrive, reload, switchTo } = useSystems(Boolean(me));

  useEffect(() => {
    hubApi
      .authMethods()
      .then(setMethods)
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    clearLegacyToken();
    if (ssoError) window.history.replaceState(null, '', window.location.pathname + window.location.search);
    // 登录在 HttpOnly Cookie 里：直接问后端“我是谁”
    hubApi
      .me()
      .then((r) => setMe(r.user))
      .catch(() => undefined)
      .finally(() => setChecking(false));
  }, [ssoError]);

  useEffect(() => {
    const onExpired = () => setMe(null);
    window.addEventListener(UNAUTHORIZED_EVENT, onExpired);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onExpired);
  }, []);

  if (checking) return null;
  if (invite) {
    return (
      <InvitePage
        token={invite}
        account={me}
        onJoined={(user) => {
          setInvite(null);
          setMe(user);
        }}
        onClose={() => setInvite(null)}
      />
    );
  }
  if (!me) {
    return (
      <Login
        methods={methods}
        initialError={loginError}
        onLogin={async (username, password) => {
          try {
            const res = await hubApi.login(username, password);
            setLoginError(null);
            setMe(res.user);
            return null;
          } catch (e) {
            return errText(e);
          }
        }}
      />
    );
  }
  if (!systems) return null;
  return (
    <Workspace
      key={`${me.user_id} ${system}`}
      me={me}
      systems={systems}
      system={system}
      arrive={arrive}
      onSwitch={switchTo}
      onSystems={reload}
      methods={methods}
      onGuide={(done, off) => {
        // 先在本地记上，免得保存慢的时候又弹一遍
        setMe((u) => u && { ...u, guide: { done: [...new Set([...(u.guide?.done ?? []), ...done])], off: off ?? u.guide?.off ?? false } });
        void hubApi.saveGuide(done, off).catch(() => undefined);
      }}
      onLogout={() => {
        void hubApi.logout().catch(() => undefined);
        setMe(null);
      }}
    />
  );
}
