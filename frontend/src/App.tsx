import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import {
  Activity, AlertCircle, AlertTriangle, ArrowRight,
  BarChart3, Check, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, CircleHelp,
  Clock3, Copy, ExternalLink, FileCode2, GitBranch, Github,
  LayoutDashboard, ListFilter, Menu, RefreshCw, Search, Settings2, ShieldCheck,
  Sparkles, TrendingUp, X, Zap,
} from 'lucide-react';
import {
  CartesianGrid, Cell, Line, LineChart, Pie, PieChart, ResponsiveContainer,
  Tooltip, XAxis, YAxis,
} from 'recharts';
import { API_BASE_URL, ApiRequestError, apiRequest, checkApiHealth, describeApiError, GITHUB_SYNC_TIMEOUT_MS, type ApiHealth, ANALYSIS_TIMEOUT_MS } from './api';

type Analysis = {
  category?: string;
  summary?: string;
  confidence?: number;
  is_live_ai?: boolean;
  analysis_source?: string;
  evidence?: { line?: number; excerpt: string }[];
  possible_causes?: string[];
  suggested_checks?: string[];
  uncertainties?: string[];
};
type Run = {
  id: number; github_id: string; repository: string; workflow_name: string; branch: string;
  commit_sha: string | null; status: string; conclusion: string | null; started_at: string;
  duration_seconds: number; html_url: string | null; is_synthetic: boolean; analysis: Analysis | null;
};
type RunDetail = Run & { log_text: string };
type Repository = { id: number; full_name: string; is_synthetic: boolean };
type Overview = {
  total_runs: number; successful_runs: number; failed_runs: number; failure_rate: number;
  categories: Record<string, number>; recent_runs: Run[];
  recurring_patterns: { category: string; count: number }[]; sample_size: number; range: string;
};
type Failures = { sample_size: number; by_day: Record<string, unknown>[]; by_category: Record<string, number> };
type Evaluation = {
  sample_count: number; accuracy: number | null; confusion_matrix: Record<string, Record<string, number>>;
  mean_time_reduction_percent: number | null; time_sample_count: number;
  summary_score_mean: number | null; evidence_score_mean: number | null;
  clarity_mean: number | null; usefulness_mean: number | null; correctness_mean: number | null;
  evaluation_samples: number; synthetic_fixture_count: number;
};
type Page = 'Overview' | 'Pipeline Runs' | 'Run History' | 'Failure Trends' | 'Evaluation' | 'Settings' | 'Workspace';
type Appearance = 'dark' | 'light' | 'system';
type ConnectionStatus = 'connecting' | 'connected' | 'backend-unavailable' | 'database-unavailable';
type GitHubStatus = 'checking' | 'connected' | 'not_configured' | 'authentication_failed' | 'rate_limited' | 'temporarily_unavailable';
type GitHubIntegration = {
  status: Exclude<GitHubStatus, 'checking'>;
  token_configured: boolean;
  account_login: string | null;
  last_successful_sync_at: string | null;
  message: string | null;
};
type RunResponse = { items: Run[]; total: number; page: number; page_size: number };
type AuthStatus = { connected: boolean; account: { login: string; avatar_url: string | null } | null; synced: boolean; repository_count: number; last_synced_at?: string | null };
type AvailableRepository = { id: number | null; github_id: number; full_name: string; private: boolean; description: string | null; selected: boolean };


const PAGE_SIZE = 20;
const PALETTE = ['var(--blue)', 'var(--green)', 'var(--amber)', 'var(--red)', 'var(--purple)', 'var(--cyan)'];
const NAV: { title: Page; group: string; icon: typeof Activity }[] = [
  { title: 'Overview', group: 'Monitor', icon: LayoutDashboard },
  { title: 'Pipeline Runs', group: 'Monitor', icon: Activity },
  { title: 'Run History', group: 'Monitor', icon: GitBranch },
  { title: 'Failure Trends', group: 'Insights', icon: TrendingUp },
  { title: 'Evaluation', group: 'Insights', icon: ShieldCheck },
  { title: 'Workspace', group: 'Workspace', icon: Settings2 },
  { title: 'Settings', group: 'Workspace', icon: CircleHelp },
];
const PAGE_PATH: Record<Page, string> = {
  Overview: '/', 'Pipeline Runs': '/runs', 'Run History': '/history',
  'Failure Trends': '/trends', Evaluation: '/evaluation', Settings: '/settings', Workspace: '/workspace',
};
function pageAtPath(path: string): Page {
  if (/^\/runs\/\d+\/?$/.test(path) || /^\/runs\/?$/.test(path)) return 'Pipeline Runs';
  return ({ '/history': 'Run History', '/trends': 'Failure Trends', '/evaluation': 'Evaluation', '/settings': 'Settings', '/workspace': 'Workspace' } as Record<string, Page>)[path.replace(/\/$/, '')] || 'Pipeline Runs';
}
const enc = (value: string) => encodeURIComponent(value);
const formatDate = (value: string, options: Intl.DateTimeFormatOptions = { month: 'short', day: 'numeric', year: 'numeric' }) =>
  new Date(value).toLocaleString([], options);
const formatDuration = (seconds: number) => `${Math.floor((seconds || 0) / 60)}m ${Math.max(0, (seconds || 0) % 60)}s`;
const titleCase = (value: string) => value.replace(/_/g, ' ').replace(/\b\w/g, (letter: string) => letter.toUpperCase());

export default function App() {
  const [page, setPage] = useState<Page>(() => pageAtPath(window.location.pathname));
  const [authStatus, setAuthStatus] = useState<AuthStatus | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [availableRepos, setAvailableRepos] = useState<AvailableRepository[]>([]);
  const [selectedRepoIds, setSelectedRepoIds] = useState<number[]>([]);
  const [repoPickerLoading, setRepoPickerLoading] = useState(false);
  const [appearance, setAppearance] = useState<Appearance>(() => {
    try {
      const stored = window.localStorage.getItem('deploysense.appearance');
      return stored === 'light' || stored === 'system' ? stored : 'dark';
    } catch { return 'dark'; }
  });
  const [overview, setOverview] = useState<Overview | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [runTotal, setRunTotal] = useState(0);
  const [repositories, setRepositories] = useState<Repository[]>([]);
  const [failures, setFailures] = useState<Failures | null>(null);
  const [evaluation, setEvaluation] = useState<Evaluation | null>(null);
  const [connection, setConnection] = useState<ConnectionStatus>('connecting');
  const [githubConfigured, setGithubConfigured] = useState<boolean | null>(null);
  const [githubIntegration, setGithubIntegration] = useState<GitHubIntegration | null>(null);
  const [toastIsError, setToastIsError] = useState(false);
  const [syntheticDataMode, setSyntheticDataMode] = useState<boolean | null>(null);
  const [failureError, setFailureError] = useState('');
  const [evaluationError, setEvaluationError] = useState('');
  const [workspaceMenuOpen, setWorkspaceMenuOpen] = useState(false);
  const workspaceMenuRef = useRef<HTMLDivElement>(null);
  const [repo, setRepo] = useState('');
  const [query, setQuery] = useState('');
  const [conclusion, setConclusion] = useState('');
  const [runPage, setRunPage] = useState(1);
  const [selected, setSelected] = useState<Run | null>(null);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [similar, setSimilar] = useState<Run[]>([]);
  const [loading, setLoading] = useState(true);
  const [detailLoading, setDetailLoading] = useState(false);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const [toast, setToast] = useState('');
  const [syncProgress, setSyncProgress] = useState('');
  const [mobileNav, setMobileNav] = useState(false);
  const loadSequence = useRef(0);

  useEffect(() => {
    document.documentElement.dataset.theme = appearance;
    try { window.localStorage.setItem('deploysense.appearance', appearance); } catch { /* Keep the in-memory preference if storage is unavailable. */ }
  }, [appearance]);

  const load = useCallback(async (showLoader = true) => {
    const sequence = ++loadSequence.current;
    if (showLoader) setLoading(true);
    setError('');
    const params = new URLSearchParams({ page: String(runPage), page_size: String(PAGE_SIZE) });
    if (repo) params.set('repository', repo);
    if (query.trim()) params.set('q', query.trim());
    if (conclusion) params.set('conclusion', conclusion);
    const results = await Promise.allSettled([
      apiRequest<RunResponse>(`/api/runs?${params}`),
      apiRequest<Overview>(`/api/analytics/overview${repo ? `?repository=${enc(repo)}` : ''}`),
      apiRequest<Failures>('/api/analytics/failures'),
      apiRequest<Evaluation>('/api/evaluations'),
      apiRequest<Repository[]>('/api/repositories'),
    ]);
    if (sequence !== loadSequence.current) return false;
    const [runResult, overviewResult, failureResult, evaluationResult, repoResult] = results;
    if (runResult.status === 'fulfilled') { setRuns(runResult.value.items); setRunTotal(runResult.value.total); }
    if (overviewResult.status === 'fulfilled') setOverview(overviewResult.value);
    if (failureResult.status === 'fulfilled') { setFailures(failureResult.value); setFailureError(''); }
    else { setFailures(null); setFailureError(describeApiError(failureResult.reason)); }
    if (evaluationResult.status === 'fulfilled') { setEvaluation(evaluationResult.value); setEvaluationError(''); }
    else { setEvaluation(null); setEvaluationError(describeApiError(evaluationResult.reason)); }
    if (repoResult.status === 'fulfilled') setRepositories(repoResult.value);

    const coreError = runResult.status === 'rejected' ? runResult.reason
      : overviewResult.status === 'rejected' ? overviewResult.reason
        : repoResult.status === 'rejected' ? repoResult.reason : null;
    if (coreError) {
      try {
        const health = await checkApiHealth();
        if (sequence !== loadSequence.current) return false;
        setConnection(health.database_connected ? 'connected' : 'database-unavailable');
        setSyntheticDataMode(health.synthetic_data_mode); setGithubConfigured(health.github_configured);
        setError(health.database_connected ? describeApiError(coreError) : 'The API is running, but its database connection is unavailable.');
      } catch {
        if (sequence !== loadSequence.current) return false;
        setConnection('backend-unavailable'); setError(describeApiError(coreError));
      }
    }
    setLoading(false);
    return runResult.status === 'fulfilled' && overviewResult.status === 'fulfilled' && repoResult.status === 'fulfilled';
  }, [repo, query, conclusion, runPage]);

  const probeHealth = useCallback(async () => {
    setConnection('connecting');
    try {
      const health: ApiHealth = await checkApiHealth();
      setConnection(health.database_connected ? 'connected' : 'database-unavailable');
      setSyntheticDataMode(health.synthetic_data_mode); setGithubConfigured(health.github_configured);
      if (!health.database_connected) setError('The API is running, but its database connection is unavailable.');
      return health.database_connected;
    } catch (healthError) {
      setConnection('backend-unavailable');
      setError(describeApiError(healthError));
      return false;
    }
  }, []);
  const probeGithub = useCallback(async () => {
    try {
      const status = await apiRequest<GitHubIntegration>('/api/integrations/github');
      setGithubIntegration(status); setGithubConfigured(status.token_configured);
      return status;
    } catch (statusError) {
      const unavailable: GitHubIntegration = {
        status: 'temporarily_unavailable', token_configured: githubConfigured ?? false,
        account_login: githubIntegration?.account_login ?? null,
        last_successful_sync_at: githubIntegration?.last_successful_sync_at ?? null,
        message: describeApiError(statusError),
      };
      setGithubIntegration(unavailable);
      return unavailable;
    }
  }, [githubConfigured, githubIntegration?.last_successful_sync_at]);

  useEffect(() => { if (authStatus?.connected && authStatus.synced) void load(); }, [load, authStatus?.connected, authStatus?.synced]);
  useEffect(() => {
    apiRequest<AuthStatus>('/api/auth/status').then((status) => {
      setAuthStatus(status); setAuthChecked(true);
      if (status.connected && !status.synced) void fetchAvailableRepositories();
    }).catch((authError) => { setAuthChecked(true); setError(describeApiError(authError)); });
  }, []);
  useEffect(() => { if (authStatus?.connected) { void probeHealth(); void probeGithub(); } }, [authStatus?.connected, probeHealth, probeGithub]);
  useEffect(() => {
    const onOffline = () => { setConnection('backend-unavailable'); setError('Your browser is offline. Reconnect and retry the DeploySense API.'); };
    const onOnline = () => { void probeHealth(); void probeGithub(); };
    const onFocus = () => { void probeHealth(); void probeGithub(); };
    window.addEventListener('offline', onOffline);
    window.addEventListener('online', onOnline);
    window.addEventListener('focus', onFocus);
    return () => { window.removeEventListener('offline', onOffline); window.removeEventListener('online', onOnline); window.removeEventListener('focus', onFocus); };
  }, [probeHealth, probeGithub]);
  useEffect(() => { if (!toast) return; const timer = window.setTimeout(() => setToast(''), 3600); return () => window.clearTimeout(timer); }, [toast]);
  useEffect(() => { setRunPage(1); }, [repo, conclusion]);
  useEffect(() => {
    const showLocation = async () => {
      const path = window.location.pathname;
      const runMatch = path.match(/^\/runs\/(\d+)\/?$/);
      if (!runMatch) {
        setPage(pageAtPath(path)); setSelected(null); setDetail(null);
        return;
      }
      setPage('Pipeline Runs'); setDetailLoading(true);
      const [runResult, similarResult] = await Promise.allSettled([
        apiRequest<RunDetail>(`/api/runs/${runMatch[1]}`), apiRequest<Run[]>(`/api/runs/${runMatch[1]}/similar`),
      ]);
      if (runResult.status === 'fulfilled') { setSelected(runResult.value); setDetail(runResult.value); }
      else setError(describeApiError(runResult.reason));
      setSimilar(similarResult.status === 'fulfilled' ? similarResult.value : []);
      setDetailLoading(false);
    };
    const onPopState = () => { void showLocation(); };
    window.addEventListener('popstate', onPopState);
    if (/^\/runs\/\d+\/?$/.test(window.location.pathname)) void showLocation();
    return () => window.removeEventListener('popstate', onPopState);
  }, []);
  useEffect(() => {
    if (!workspaceMenuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (!workspaceMenuRef.current?.contains(event.target as Node)) setWorkspaceMenuOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setWorkspaceMenuOpen(false);
        workspaceMenuRef.current?.querySelector<HTMLButtonElement>('.workspace-switch')?.focus();
      }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        const items = Array.from(workspaceMenuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') || []);
        const current = items.indexOf(document.activeElement as HTMLButtonElement);
        if (items.length) {
          event.preventDefault();
          items[(current + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
        }
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => { document.removeEventListener('mousedown', onPointerDown); document.removeEventListener('keydown', onKeyDown); };
  }, [workspaceMenuOpen]);

  const navigate = (next: Page) => {
    const path = PAGE_PATH[next];
    if (window.location.pathname !== path) window.history.pushState({}, '', path);
    setPage(next); setSelected(null); setDetail(null); setMobileNav(false); setWorkspaceMenuOpen(false);
  };
  const openRun = async (run: Run) => {
    if (window.location.pathname !== `/runs/${run.id}`) window.history.pushState({}, '', `/runs/${run.id}`);
    setPage('Pipeline Runs');
    setSelected(run); setDetail(null); setSimilar([]); setDetailLoading(true); setError('');
    const [dataResult, matchesResult] = await Promise.allSettled([
      apiRequest<RunDetail>(`/api/runs/${run.id}`), apiRequest<Run[]>(`/api/runs/${run.id}/similar`),
    ]);
    if (dataResult.status === 'fulfilled') setDetail(dataResult.value);
    else setError(describeApiError(dataResult.reason));
    setSimilar(matchesResult.status === 'fulfilled' ? matchesResult.value : []);
    setDetailLoading(false);
  };
  const refresh = async () => {
    const [refreshed, connected] = await Promise.all([load(true), probeHealth()]);
    void probeGithub();
    setToastIsError(false);
    setToast(refreshed && connected ? 'Workspace data refreshed' : 'Workspace refresh failed');
  };
  const fetchAvailableRepositories = async () => {
    setRepoPickerLoading(true);
    try {
      const items = await apiRequest<AvailableRepository[]>('/api/repositories/available', undefined, GITHUB_SYNC_TIMEOUT_MS);
      setAvailableRepos(items);
      setSelectedRepoIds(items.filter((item) => item.selected).map((item) => item.github_id));
    } catch (e) { setToastIsError(true); setToast(describeApiError(e)); }
    finally { setRepoPickerLoading(false); }
  };
  const syncGithub = async () => {
    setWorking(true); setError(''); setToast(''); setSyncProgress('Synchronizing selected repositories and workflow runs...');
    try {
      await apiRequest('/api/repositories/sync', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ repository_ids: selectedRepoIds }) }, GITHUB_SYNC_TIMEOUT_MS);
      const status = await apiRequest<AuthStatus>('/api/auth/status');
      setAuthStatus(status); setGithubIntegration(await apiRequest<GitHubIntegration>('/api/integrations/github'));
      setToastIsError(false); setToast('Repositories and workflow runs synchronized');
      await load(false);
    } catch (e) { setToastIsError(true); setToast(describeApiError(e)); }
    finally { setWorking(false); setSyncProgress(''); }
  };
  const syncExistingRepositories = async () => {
    setWorking(true); setError(''); setSyncProgress('Checking selected GitHub repositories…');
    try {
      const items = await apiRequest<AvailableRepository[]>('/api/repositories/available', undefined, GITHUB_SYNC_TIMEOUT_MS);
      const ids = items.filter((item) => item.selected).map((item) => item.github_id);
      await apiRequest('/api/repositories/sync', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ repository_ids: ids }) }, GITHUB_SYNC_TIMEOUT_MS);
      setToastIsError(false); setToast('Selected repositories synchronized');
      await load(false);
      setAuthStatus(await apiRequest<AuthStatus>('/api/auth/status'));
    } catch (e) { setToastIsError(true); setToast(describeApiError(e)); }
    finally { setWorking(false); setSyncProgress(''); }
  };
  const disconnectGithub = async () => {
    setWorking(true);
    try {
      await apiRequest('/api/auth/disconnect', { method: 'POST' });
      setAuthStatus({ connected: false, account: null, synced: false, repository_count: 0 });
      setOverview(null); setRuns([]); setRepositories([]); setFailures(null); setEvaluation(null); setSelected(null); setDetail(null);
      window.history.replaceState({}, '', '/'); setToast('GitHub disconnected'); setToastIsError(false);
    } catch (e) { setToast(describeApiError(e)); setToastIsError(true); }
    finally { setWorking(false); }
  };
  const analyze = async (mode: 'deterministic' | 'gemini') => {
    if (!selected) return;
    setWorking(true); setError('');
    try {
      const result = await apiRequest<Analysis>(`/api/runs/${selected.id}/analyze`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode }),
      }, ANALYSIS_TIMEOUT_MS);
      setDetail((current) => current ? { ...current, analysis: result } : current);
      setToastIsError(false); setToast('Failure analysis complete'); await load(false);
    } catch (e) { const message = describeApiError(e); setError(message); setToastIsError(true); setToast(message); }
    finally { setWorking(false); }
  };
  const copyLogs = async () => {
    if (!detail?.log_text) return;
    try { await navigator.clipboard.writeText(detail.log_text); setToastIsError(false); setToast('Workflow logs copied'); }
    catch { setToastIsError(true); setToast('Clipboard access is unavailable in this browser'); }
  };

  const maxPages = Math.max(1, Math.ceil(runTotal / PAGE_SIZE));
  const categories = Object.entries(overview?.categories || {}).map(([name, value]) => ({ name, value }));
  const failureByDay = (failures?.by_day || []).map((row) => ({
    ...row, date: String(row.date || '').slice(5),
    total: Object.entries(row).filter(([key, value]) => key !== 'date' && typeof value === 'number').reduce((sum, [, value]) => sum + Number(value), 0),
  }));
  const trendKeys = Array.from(new Set((failures?.by_day || []).flatMap((row) => Object.keys(row).filter((key) => key !== 'date'))));

  const activeTitle = selected ? 'Run Analysis' : page;
  if (!authChecked) return <div className="auth-loading"><span className="spinner" /><p>Preparing your DeploySense workspace…</p></div>;
  if (!authStatus?.connected) return <LandingPage error={new URLSearchParams(window.location.search).get('auth_error') || (authStatus === null && error ? 'api_unavailable' : null)} onConnect={() => { window.location.href = `${API_BASE_URL}/api/auth/github`; }} />;
  if (!authStatus.synced) return <RepositoryOnboarding account={authStatus.account} repositories={availableRepos} selected={selectedRepoIds} setSelected={setSelectedRepoIds} loading={repoPickerLoading} working={working} onRefresh={fetchAvailableRepositories} onSync={() => void syncGithub()} onDisconnect={() => void disconnectGithub()} />;
  return <div className="app-shell">
    {mobileNav && <button className="drawer-scrim" aria-label="Close navigation" onClick={() => setMobileNav(false)} />}
    <aside className={`sidebar ${mobileNav ? 'sidebar-open' : ''}`}>
      <div className="brand"><div className="brand-mark"><Zap size={18} fill="currentColor" /></div><div><b>DeploySense</b><small>CI/CD intelligence</small></div><button className="drawer-close" aria-label="Close menu" onClick={() => setMobileNav(false)}><X size={18} /></button></div>
      <div className="workspace-menu-wrap" ref={workspaceMenuRef}>
        <button className="workspace-switch" aria-haspopup="menu" aria-expanded={workspaceMenuOpen} onClick={() => setWorkspaceMenuOpen((open) => !open)} onKeyDown={(event) => { if (event.key === 'ArrowDown') { event.preventDefault(); setWorkspaceMenuOpen(true); requestAnimationFrame(() => workspaceMenuRef.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus()); } }}>
          <span className="workspace-avatar">DS</span><span><b>Developer Workspace</b><small>Local Workspace</small></span><ChevronDown size={14} />
        </button>
        {workspaceMenuOpen && <div className="workspace-dropdown" role="menu" aria-label="Workspace menu">
          <button role="menuitem" onClick={() => navigate('Workspace')}>View Workspace</button>
          <button role="menuitem" onClick={() => navigate('Settings')}>Workspace Settings</button>
        </div>}
      </div>
      {['Monitor', 'Insights', 'Workspace'].map((group) => <div className="nav-group" key={group}>
        <p className="nav-label">{group}</p><nav aria-label={`${group} navigation`}>
          {NAV.filter((item) => item.group === group).map(({ title, icon: Icon }) => <button key={title} className={`nav-item ${page === title && !selected ? 'active' : ''}`} onClick={() => navigate(title)} aria-current={page === title && !selected ? 'page' : undefined}>
            <Icon size={17} /><span>{title}</span>{title === 'Pipeline Runs' && <span className="nav-count">{runTotal}</span>}
          </button>)}
        </nav>
      </div>)}
      <div className="sidebar-footer"><div className="environment"><span className={`live-dot ${connectionDot(connection)}`} /><span>{connectionLabel(connection)}</span>
      </div>
        <div className="profile-row"><div className="profile-avatar">{authStatus.account?.login?.slice(0,1).toUpperCase()}</div><div className="profile-copy"><b>@{authStatus.account?.login}</b><small>GitHub connected</small></div></div>
      </div>
    </aside>

    <main className="main-area">
      <header className="topbar"><button className="mobile-menu" onClick={() => setMobileNav(true)} aria-label="Open navigation"><Menu size={20} /></button>
        <div className="topbar-brand"><span className="brand-symbol"><Activity size={17} /></span><b>DeploySense</b><nav className="top-nav" aria-label="Main navigation"><button className={page === 'Pipeline Runs' && !selected ? 'active' : ''} onClick={() => navigate('Pipeline Runs')}>Workflows</button><button className={page === 'Overview' || page === 'Failure Trends' ? 'active' : ''} onClick={() => navigate('Overview')}>Analytics</button></nav></div>
        <div className="topbar-actions"><span className="connected-account">{authStatus.account?.login ? `@${authStatus.account.login}` : 'GitHub connected'}</span>
          <button className="icon-button" onClick={refresh} disabled={loading} aria-label="Refresh dashboard" title="Refresh"><RefreshCw size={16} className={loading ? 'spin-icon' : ''} /></button>
          <details className="account-menu"><summary><span className="account-avatar">{authStatus.account?.login?.slice(0,1).toUpperCase()}</span><ChevronDown size={14} /></summary><div className="account-dropdown"><strong>@{authStatus.account?.login}</strong><button onClick={() => void syncExistingRepositories()}>Sync repositories</button><button className="danger-action" onClick={() => void disconnectGithub()}>Disconnect GitHub</button></div></details>
        </div>
      </header>
      <div className="page-content">
        {working && syncProgress && <div className="sync-progress" role="status" aria-live="polite"><RefreshCw size={15} className="spin-icon" /><span>{syncProgress}</span></div>}
        {error && <div className="error-banner" role="alert"><AlertTriangle size={17} /><span>{error}</span><button onClick={() => selected ? void openRun(selected) : void refresh()}>Retry</button><button className="banner-close" aria-label="Dismiss error" onClick={() => setError('')}><X size={15} /></button></div>}
        {!selected && page === 'Overview' && connection === 'connected' && githubIntegration && githubIntegration.status !== 'connected' && <GitHubNotice integration={githubIntegration} onConfigure={() => navigate('Settings')} onRetry={() => void probeGithub()} />}
        {selected ? <RunAnalysis run={selected} detail={detail} similar={similar} loading={detailLoading} working={working} onBack={() => window.history.length > 1 ? window.history.back() : navigate('Pipeline Runs')} onAnalyze={(mode) => void analyze(mode)} onOpen={openRun} onCopyLogs={() => void copyLogs()} /> : <>
          {page !== 'Settings' && <PageHeading page={page} subtitle={pageDescription(page)} action={page === 'Overview' || page === 'Pipeline Runs' || page === 'Run History' ? <>
            <label className="select-wrap"><GitBranch size={15} /><select aria-label="Filter by repository" value={repo} onChange={(event) => setRepo(event.target.value)}><option value="">All repositories</option>{repositories.map((item) => <option value={item.full_name} key={item.id}>{item.full_name}</option>)}</select><ChevronDown size={14} /></label>
            <button className="button button-secondary" onClick={refresh} disabled={loading}><RefreshCw size={15} />Refresh</button>
          </> : undefined} />}
          {loading && !overview ? <LoadingState /> : !overview ? <div className="unavailable-panel"><EmptyState icon={AlertCircle} title="Workspace data is unavailable" description="DeploySense could not load the API data. Check the backend connection and retry." /></div> : page === 'Overview' ? <OverviewPage overview={overview} runs={overview.recent_runs || []} failures={failures} failureByDay={failureByDay} categories={categories} analyticsError={failureError} onOpen={openRun} onNavigate={navigate} />
            : page === 'Pipeline Runs' ? <RunsPage runs={runs} total={runTotal} page={runPage} maxPages={maxPages} query={query} conclusion={conclusion} onQuery={(value) => { setQuery(value); setRunPage(1); }} onConclusion={(value) => { setConclusion(value); setRunPage(1); }} onPage={setRunPage} onClear={() => { setQuery(''); setConclusion(''); setRepo(''); setRunPage(1); }} onOpen={openRun} loading={loading} />
              : page === 'Run History' ? <HistoryPage runs={runs} total={runTotal} page={runPage} maxPages={maxPages} query={query} conclusion={conclusion} onQuery={(value) => { setQuery(value); setRunPage(1); }} onConclusion={(value) => { setConclusion(value); setRunPage(1); }} onPage={setRunPage} onOpen={openRun} loading={loading} />
                : page === 'Failure Trends' ? <TrendsPage failures={failures} failureByDay={failureByDay} trendKeys={trendKeys} analyticsError={failureError} />
                  : page === 'Evaluation' ? <EvaluationPage evaluation={evaluation} evaluationError={evaluationError} />
                    : page === 'Workspace' ? <WorkspacePage connection={connection} githubConfigured={githubConfigured} githubIntegration={githubIntegration} syntheticDataMode={syntheticDataMode} overview={overview} repositories={repositories} apiUrl={API_BASE_URL} />
                      : <SettingsPage connection={connection} syntheticDataMode={syntheticDataMode} appearance={appearance} onAppearanceChange={setAppearance} repositories={repositories} apiUrl={API_BASE_URL} githubConfigured={githubConfigured} githubIntegration={githubIntegration} onSyncGithub={() => void syncGithub()} working={working} />}
        </>}
      </div>
    </main>
    {toast && <div className={`toast ${toastIsError ? 'toast-error' : ''}`} role="status">{toastIsError ? <AlertCircle size={16} /> : <Check size={16} />}{toast}<button aria-label="Dismiss notification" onClick={() => setToast('')}><X size={14} /></button></div>}
  </div>;
}

function LandingPage({ error, onConnect }: { error: string | null; onConnect: () => void }) {
  return <main className="landing-page"><header className="landing-nav"><div className="landing-brand"><span className="brand-symbol"><Activity size={18} /></span><b>DeploySense</b></div><span className="landing-tag">CI/CD observability</span></header>
    <section className="landing-hero"><div className="hero-copy"><div className="hero-kicker"><span className="live-dot" /> BUILT FOR ENGINEERING TEAMS</div><h1>Know why your<br/><em>builds break.</em></h1><p className="hero-description">Monitor GitHub Actions, detect failed workflows, and turn noisy build logs into clear, evidence-backed explanations.</p>
      {error && <div className="landing-error" role="alert">{error === 'invalid_state' ? 'GitHub authorization could not be verified. Please try connecting again.' : error === 'api_unavailable' ? 'Cannot reach the DeploySense API. Start the backend and refresh this page.' : 'GitHub authorization was unsuccessful. Please try again.'}</div>}
      <button className="connect-button" onClick={onConnect}><Github size={19}/> Connect GitHub <ArrowRight size={17}/></button><div className="permission-note"><ShieldCheck size={16}/><span>Secure sign-in. Your GitHub token stays encrypted on the DeploySense server.</span></div></div>
      <div className="hero-preview" aria-label="Workflow monitoring preview"><div className="preview-top"><span className="preview-dot"/><span>WORKFLOW HEALTH</span><span className="preview-live">LIVE VIEW</span></div><div className="preview-title">Deployment pipeline <span className="preview-pill">3 workflows</span></div><div className="preview-metric"><strong>94.8%</strong><span>success rate <small>Last 30 days</small></span><div className="preview-spark"><i/><i/><i/><i/><i/><i/><i/><i/><i/><i/><i/><i/></div></div><div className="preview-run"><span className="run-state failed"><AlertTriangle size={14}/></span><div><b>build-and-test.yml</b><small>main · 2 minutes ago</small></div><span className="run-failed">Failed</span></div><div className="preview-analysis"><span><Sparkles size={15}/> FAILURE INSIGHT</span><b>Dependency installation failed</b><p>Evidence found in step: Install dependencies</p></div><div className="preview-run"><span className="run-state passed"><CheckCircle2 size={14}/></span><div><b>deploy-production.yml</b><small>main · 18 minutes ago</small></div><span className="run-passed">Passed</span></div></div></section>
    <section className="capability-grid"><article><span><Activity size={18}/></span><h3>Workflow monitoring</h3><p>Bring repository workflow runs into one focused workspace.</p></article><article><span><AlertTriangle size={18}/></span><h3>Failure detection</h3><p>Find failed executions and inspect the logs behind them.</p></article><article><span><Sparkles size={18}/></span><h3>AI-powered analysis</h3><p>Get deterministic diagnostics or Gemini-assisted explanations with supporting evidence.</p></article></section>
    <footer className="landing-footer"><span>DeploySense</span><span>GitHub access is used to read repository metadata, Actions runs, and workflow logs for repositories you select.</span></footer>
  </main>;
}

function RepositoryOnboarding({ account, repositories, selected, setSelected, loading, working, onRefresh, onSync, onDisconnect }: {
  account: AuthStatus['account']; repositories: AvailableRepository[]; selected: number[]; setSelected: (ids: number[]) => void; loading: boolean; working: boolean; onRefresh: () => void; onSync: () => void; onDisconnect: () => void;
}) {
  const toggle = (id: number, checked: boolean) => setSelected(checked ? [...selected, id] : selected.filter((item) => item !== id));
  return <main className="repo-onboarding"><header className="landing-nav"><div className="landing-brand"><span className="brand-symbol"><Activity size={18}/></span><b>DeploySense</b></div><button className="text-button" onClick={onDisconnect}>Disconnect @{account?.login}</button></header><section className="repo-card"><div className="repo-step">GITHUB CONNECTED <span>STEP 2 OF 2</span></div><h1>Choose what to monitor.</h1><p className="repo-intro">Select the repositories whose GitHub Actions workflows you want to bring into DeploySense.</p><div className="connected-user"><img src={account?.avatar_url || ''} alt=""/><span><b>@{account?.login}</b><small>Authenticated with GitHub</small></span><span className="verified"><CheckCircle2 size={15}/> Connected</span></div><div className="repo-list-heading"><b>Available repositories</b><button className="text-button" onClick={onRefresh} disabled={loading}><RefreshCw size={14}/> Refresh list</button></div>
      {loading ? <div className="repo-empty"><span className="spinner"/>Loading accessible repositories…</div> : repositories.length ? <div className="repo-list">{repositories.map((repo) => <label className="repo-option" key={repo.github_id}><input type="checkbox" checked={selected.includes(repo.github_id)} onChange={(event) => toggle(repo.github_id,event.target.checked)}/><span className="repo-glyph"><GitBranch size={16}/></span><span className="repo-option-copy"><b>{repo.full_name}</b><small>{repo.description || (repo.private ? 'Private repository' : 'Public repository')}</small></span><span className="repo-visibility">{repo.private ? 'Private' : 'Public'}</span></label>)}</div> : <div className="repo-empty"><Github size={22}/><b>No accessible repositories found</b><span>Check that your GitHub account has repositories and refresh the list.</span></div>}
      <div className="repo-actions"><span>{selected.length} selected</span><button className="connect-button" onClick={onSync} disabled={working || loading || (repositories.length > 0 && selected.length === 0)}>{working ? 'Synchronizing…' : repositories.length ? 'Sync selected repositories' : 'Finish setup'} <ArrowRight size={16}/></button></div><p className="repo-security"><ShieldCheck size={15}/> DeploySense only imports repositories you select. You can change this selection later.</p></section></main>;
}

function pageDescription(page: Page) {
  switch (page) {
    case 'Overview': return 'Monitor workflow health, investigate failures, and track CI/CD reliability.';
    case 'Pipeline Runs': return 'Explore and investigate your repository workflow executions.';
    case 'Run History': return 'Review past executions and revisit analyzed workflow failures.';
    case 'Failure Trends': return 'Identify recurring pipeline failures and monitor reliability patterns.';
    case 'Evaluation': return 'Measure classification performance and assess analysis quality.';
    case 'Workspace': return 'Workspace status, service connectivity, and stored workflow data.';
    default: return '';
  }
}
function connectionLabel(status: ConnectionStatus) {
  if (status === 'connecting') return 'Connecting to API';
  if (status === 'database-unavailable') return 'Database unavailable';
  if (status === 'backend-unavailable') return 'API unreachable';
  return 'API connected';
}
function connectionDot(status: ConnectionStatus) {
  return status === 'connected' ? '' : status === 'connecting' ? 'checking' : 'offline';
}
function isGitHubStatus(code: string): code is Exclude<GitHubStatus, 'checking'> {
  return ['connected', 'not_configured', 'authentication_failed', 'rate_limited', 'temporarily_unavailable'].includes(code);
}
function githubStatusMessage(status: GitHubStatus) {
  if (status === 'not_configured') return 'GitHub is not connected. Configure GITHUB_TOKEN in the backend environment to synchronize repositories and workflow runs.';
  if (status === 'authentication_failed') return 'GitHub rejected the configured token. Check its validity and repository permissions.';
  if (status === 'rate_limited') return 'GitHub API rate limit reached. Retry after the reset window.';
  if (status === 'temporarily_unavailable') return 'GitHub is temporarily unavailable. Try again shortly.';
  return '';
}
function githubStatusLabel(status: GitHubStatus | null) {
  if (!status || status === 'checking') return 'Checking…';
  if (status === 'connected') return 'Connected';
  if (status === 'not_configured') return 'Not configured';
  if (status === 'authentication_failed') return 'Authentication failed';
  if (status === 'rate_limited') return 'Rate limited';
  return 'Temporarily unavailable';
}
function PageHeading({ page, subtitle, action }: { page: Page; subtitle: string; action?: ReactNode }) {
  return <div className="page-heading"><div><div className="eyebrow">DEPLOYSENSE / {page.toUpperCase()}</div><h1>{page === 'Overview' ? 'Pipeline Overview' : page}</h1><p>{subtitle}</p></div>{action && <div className="heading-actions">{action}</div>}</div>;
}
function GitHubNotice({ integration, onConfigure, onRetry }: { integration: GitHubIntegration; onConfigure: () => void; onRetry: () => void }) {
  const needsConfiguration = integration.status === 'not_configured' || integration.status === 'authentication_failed';
  const title = integration.status === 'not_configured' ? 'GitHub is not connected'
    : integration.status === 'authentication_failed' ? 'GitHub authentication failed'
      : integration.status === 'rate_limited' ? 'GitHub rate limit reached' : 'GitHub is temporarily unavailable';
  return <div className={`integration-notice ${integration.status === 'authentication_failed' ? 'notice-auth' : ''}`} role="status">
    <Github size={17} /><div><b>{title}</b><span>{integration.message || githubStatusMessage(integration.status)}</span></div>
    <button className="button button-secondary button-small" onClick={needsConfiguration ? onConfigure : onRetry}>{needsConfiguration ? 'Configure Integration' : 'Check again'}</button>
  </div>;
}
function LoadingState() { return <div className="loading-panel"><span className="spinner" /><b>Loading workspace</b><span>Fetching workflow data from the API…</span></div>; }
function EmptyState({ icon: Icon = CircleHelp, title, description }: { icon?: typeof Activity; title: string; description: string }) {
  return <div className="empty-state"><div className="empty-icon"><Icon size={20} /></div><b>{title}</b><p>{description}</p></div>;
}
function StatCard({ label, value, helper, icon: Icon, tone }: { label: string; value: string | number; helper: string; icon: typeof Activity; tone: string }) {
  return <article className="stat-card"><div className={`stat-icon ${tone}`}><Icon size={18} /></div><span className="stat-label">{label}</span><strong>{value}</strong><small>{helper}</small></article>;
}
function StatusBadge({ run }: { run: Pick<Run, 'status' | 'conclusion'> }) {
  const value = run.conclusion || run.status || 'unknown';
  const style = value === 'success' ? 'success' : value === 'failure' ? 'failure' : value === 'in_progress' || value === 'queued' ? 'running' : 'neutral';
  const Icon = value === 'success' ? CheckCircle2 : value === 'failure' ? AlertCircle : Clock3;
  return <span className={`status-badge ${style}`}><Icon size={13} />{titleCase(value)}</span>;
}
function Panel({ title, eyebrow, action, className = '', children }: { title: string; eyebrow?: string; action?: ReactNode; className?: string; children: ReactNode }) {
  return <section className={`panel ${className}`}><div className="panel-heading"><div>{eyebrow && <span className="eyebrow">{eyebrow}</span>}<h2>{title}</h2></div>{action}</div>{children}</section>;
}
function ChartTooltip({ active, payload, label }: { active?: boolean; payload?: { name?: string; value?: number; color?: string }[]; label?: string }) {
  if (!active || !payload?.length) return null;
  return <div className="chart-tooltip"><b>{label}</b>{payload.map((item, index) => <div key={`${item.name}-${index}`}><i style={{ background: item.color }} />{item.name}: <strong>{item.value}</strong></div>)}</div>;
}

function OverviewPage({ overview, runs, failures, failureByDay, categories, analyticsError, onOpen, onNavigate }: {
  overview: Overview | null; runs: Run[]; failures: Failures | null; failureByDay: Record<string, unknown>[];
  categories: { name: string; value: number }[]; analyticsError: string; onOpen: (run: Run) => void; onNavigate: (page: Page) => void;
}) {
  const health = overview?.total_runs ? (overview.successful_runs / overview.total_runs) * 100 : 0;
  return <>
    <div className="stats-grid">
      <StatCard label="Total workflow runs" value={overview?.total_runs ?? '—'} helper="All stored executions" icon={Activity} tone="blue" />
      <StatCard label="Successful runs" value={overview?.successful_runs ?? '—'} helper="Completed successfully" icon={CheckCircle2} tone="green" />
      <StatCard label="Failed runs" value={overview?.failed_runs ?? '—'} helper="Need investigation" icon={AlertTriangle} tone="red" />
      <StatCard label="Failure rate" value={overview ? `${(overview.failure_rate * 100).toFixed(1)}%` : '—'} helper="Failures / total runs" icon={TrendingUp} tone="amber" />
    </div>
    <div className="overview-grid">
      <Panel title="Pipeline health" eyebrow="AT A GLANCE" className="health-panel">
        <div className="health-content"><div className="health-ring" style={{ '--health': `${health}%` } as CSSProperties}><div><b>{health.toFixed(0)}%</b><span>success rate</span></div></div>
          <div className="health-details"><p>Execution outcomes across <b>{overview?.total_runs ?? 0}</b> stored workflow runs.</p>
            <div className="health-stat"><span><i className="legend-dot green-dot" />Successful</span><b>{overview?.successful_runs ?? 0}</b></div>
            <div className="health-stat"><span><i className="legend-dot red-dot" />Failed</span><b>{overview?.failed_runs ?? 0}</b></div>
            <div className="health-stat"><span><i className="legend-dot blue-dot" />Total executions</span><b>{overview?.total_runs ?? 0}</b></div>
          </div></div>
      </Panel>
      <Panel title="Failure distribution" eyebrow="CLASSIFIED FAILURES" className="distribution-panel">
        {categories.length ? <div className="donut-layout"><div className="donut-chart"><ResponsiveContainer width="100%" height="100%"><PieChart><Pie data={categories} dataKey="value" nameKey="name" innerRadius="66%" outerRadius="90%" paddingAngle={3} stroke="none">{categories.map((item, index) => <Cell key={item.name} fill={PALETTE[index % PALETTE.length]} />)}</Pie><Tooltip content={<ChartTooltip />} /></PieChart></ResponsiveContainer><div className="donut-center"><b>{overview?.failed_runs ?? 0}</b><span>failures</span></div></div>
          <div className="legend-list">{categories.map((item, index) => <div className="legend-row" key={item.name}><span><i className="legend-dot" style={{ background: PALETTE[index % PALETTE.length] }} />{item.name}</span><b>{item.value}</b></div>)}</div></div>
          : <EmptyState icon={BarChart3} title="No categorized failures" description="Failure categories appear here when runs have been analyzed." />}
      </Panel>
    </div>
    <div className="dashboard-grid">
      <Panel title="Failure activity" eyebrow="FAILURE VOLUME OVER TIME" className="chart-panel">
        {analyticsError ? <EmptyState icon={AlertTriangle} title="Failure analytics unavailable" description={analyticsError} /> : failureByDay.length ? <div className="chart-area"><ResponsiveContainer width="100%" height="100%"><LineChart data={failureByDay} margin={{ top: 10, right: 12, left: -18, bottom: 0 }}><CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border-subtle)" /><XAxis dataKey="date" tickLine={false} axisLine={false} tick={{ fontSize: 11, fill: 'var(--text-muted)' }} /><YAxis allowDecimals={false} tickLine={false} axisLine={false} tick={{ fontSize: 11, fill: 'var(--text-muted)' }} /><Tooltip content={<ChartTooltip />} /><Line type="monotone" dataKey="total" name="Failed runs" stroke="var(--blue)" strokeWidth={2.5} dot={{ r: 3, fill: 'var(--blue)', strokeWidth: 0 }} activeDot={{ r: 5 }} /></LineChart></ResponsiveContainer></div>
          : <EmptyState icon={TrendingUp} title="No failure activity yet" description="The chart will populate from stored failed runs." />}
      </Panel>
      <Panel title="Recurring patterns" eyebrow="REPEATED SIGNALS" action={<button className="text-button" onClick={() => onNavigate('Failure Trends')}>View trends <ArrowRight size={14} /></button>}>
        {(overview?.recurring_patterns || []).length ? <div className="pattern-list">{overview?.recurring_patterns.slice(0, 6).map((item, index) => <div className="pattern-item" key={item.category}><span className="pattern-index">0{index + 1}</span><span className="pattern-name">{item.category}</span><b>{item.count}</b><small>{item.count === 1 ? 'run' : 'runs'}</small></div>)}</div> : <EmptyState icon={ShieldCheck} title="No recurring patterns" description="Analyzed failure categories will be summarized here." />}
      </Panel>
    </div>
    <Panel title="Recent pipeline activity" eyebrow="LATEST EXECUTIONS" action={<button className="text-button" onClick={() => onNavigate('Pipeline Runs')}>View all runs <ArrowRight size={14} /></button>} className="table-panel">
      {runs.length ? <RunsTable runs={runs} onOpen={onOpen} compact /> : <EmptyState icon={Activity} title="No workflow runs found" description="Choose repositories and synchronize GitHub Actions runs to get started." />}
      <div className="panel-footnote">Showing {runs.length} recent runs from {overview?.sample_size ?? 0} stored executions{failures ? ` · ${failures.sample_size} failed runs in trend data` : ''}.</div>
    </Panel>
  </>;
}

function RunsTable({ runs, onOpen, compact = false }: { runs: Run[]; onOpen: (run: Run) => void; compact?: boolean }) {
  return <div className="table-scroll"><table className="runs-table"><thead><tr><th>Workflow</th><th>Repository</th><th>Branch</th><th>Status</th>{!compact && <th>Commit</th>}<th>Duration</th><th>Started</th><th /></tr></thead><tbody>
    {runs.map((run) => <tr key={run.id} onClick={() => onOpen(run)} tabIndex={0} onKeyDown={(event) => { if (event.key === 'Enter') onOpen(run); }}>
      <td><div className="workflow-cell"><span className={`workflow-icon ${run.conclusion === 'success' ? 'ok' : run.conclusion === 'failure' ? 'bad' : ''}`}>{run.conclusion === 'success' ? <CheckCircle2 size={15} /> : run.conclusion === 'failure' ? <AlertCircle size={15} /> : <Clock3 size={15} />}</span><div className="cell-primary"><b title={run.workflow_name}>{run.workflow_name}</b><small>Run #{run.github_id}{run.is_synthetic && <span className="synthetic-tag">SAMPLE</span>}</small></div></div></td>
      <td><span className="ellipsis-cell" title={run.repository}>{run.repository}</span></td><td><span className="branch-cell"><GitBranch size={13} />{run.branch}</span></td><td><StatusBadge run={run} /></td>
      {!compact && <td><code className="commit-cell" title={run.commit_sha || 'No commit SHA'}>{run.commit_sha ? `${run.commit_sha.slice(0, 8)}…` : '—'}</code></td>}
      <td>{formatDuration(run.duration_seconds)}</td><td>{formatDate(run.started_at, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}</td><td><button className="row-action" aria-label={`Open ${run.workflow_name}`} onClick={(event) => { event.stopPropagation(); onOpen(run); }}><ChevronRight size={16} /></button></td>
    </tr>)}
  </tbody></table></div>;
}

function RunFilters({ query, conclusion, onQuery, onConclusion, onClear }: { query: string; conclusion: string; onQuery: (value: string) => void; onConclusion: (value: string) => void; onClear?: () => void }) {
  const active = !!(query || conclusion);
  return <div className="filter-bar"><label className="search-field"><Search size={16} /><input aria-label="Search runs" placeholder="Search workflow, repository, or branch…" value={query} onChange={(event) => onQuery(event.target.value)} /></label>
    <label className="filter-select"><ListFilter size={15} /><select aria-label="Filter by conclusion" value={conclusion} onChange={(event) => onConclusion(event.target.value)}><option value="">All statuses</option><option value="success">Success</option><option value="failure">Failed</option></select><ChevronDown size={14} /></label>
    {active && onClear && <button className="clear-filters" onClick={onClear}>Clear filters <X size={13} /></button>}
  </div>;
}
function Pagination({ page, maxPages, total, onPage }: { page: number; maxPages: number; total: number; onPage: (value: number) => void }) {
  const start = total ? (page - 1) * PAGE_SIZE + 1 : 0; const end = Math.min(page * PAGE_SIZE, total);
  return <div className="pagination"><span>Showing <b>{start}–{end}</b> of <b>{total}</b></span><div><button aria-label="Previous page" disabled={page <= 1} onClick={() => onPage(page - 1)}><ChevronLeft size={16} /></button><span>Page {page} of {maxPages}</span><button aria-label="Next page" disabled={page >= maxPages} onClick={() => onPage(page + 1)}><ChevronRight size={16} /></button></div></div>;
}
function RunsPage({ runs, total, page, maxPages, query, conclusion, onQuery, onConclusion, onPage, onClear, onOpen, loading }: {
  runs: Run[]; total: number; page: number; maxPages: number; query: string; conclusion: string; onQuery: (value: string) => void;
  onConclusion: (value: string) => void; onPage: (value: number) => void; onClear: () => void; onOpen: (run: Run) => void; loading: boolean;
}) {
  return <Panel title="Workflow executions" eyebrow={`${total} MATCHING RUN${total === 1 ? '' : 'S'}`} className="table-panel explorer-panel">
    <RunFilters query={query} conclusion={conclusion} onQuery={onQuery} onConclusion={onConclusion} onClear={onClear} />
    {loading ? <div className="table-loading"><span className="spinner" />Updating executions…</div> : runs.length ? <RunsTable runs={runs} onOpen={onOpen} /> : <EmptyState icon={Search} title="No matching workflow runs" description="Try a different search or clear the selected filters." />}
    {!loading && total > 0 && <Pagination page={page} maxPages={maxPages} total={total} onPage={onPage} />}
  </Panel>;
}
function HistoryPage({ runs, total, page, maxPages, query, conclusion, onQuery, onConclusion, onPage, onOpen, loading }: {
  runs: Run[]; total: number; page: number; maxPages: number; query: string; conclusion: string; onQuery: (value: string) => void;
  onConclusion: (value: string) => void; onPage: (value: number) => void; onOpen: (run: Run) => void; loading: boolean;
}) {
  const groups = useMemo(() => runs.reduce<Record<string, Run[]>>((acc, run) => { const key = formatDate(run.started_at); (acc[key] ||= []).push(run); return acc; }, {}), [runs]);
  return <Panel title="Execution timeline" eyebrow="STORED RUN HISTORY" className="history-panel">
    <RunFilters query={query} conclusion={conclusion} onQuery={onQuery} onConclusion={onConclusion} />
    {loading ? <div className="table-loading"><span className="spinner" />Loading history…</div> : runs.length ? <div className="timeline">{Object.entries(groups).map(([date, group]) => <div className="timeline-group" key={date}><div className="timeline-date"><span className="timeline-dot" /><b>{date}</b><small>{group.length} {group.length === 1 ? 'execution' : 'executions'}</small></div>
      {group.map((run) => <button className="timeline-run" key={run.id} onClick={() => onOpen(run)}><span className={`timeline-status ${run.conclusion === 'success' ? 'ok' : run.conclusion === 'failure' ? 'bad' : ''}`}>{run.conclusion === 'success' ? <CheckCircle2 size={16} /> : run.conclusion === 'failure' ? <AlertCircle size={16} /> : <Clock3 size={16} />}</span><span className="timeline-main"><b>{run.workflow_name}</b><small>{run.repository} · {run.branch}{run.is_synthetic ? ' · Sample data' : ''}</small></span><StatusBadge run={run} /><span className="timeline-duration">{formatDuration(run.duration_seconds)}</span><span className="timeline-time">{formatDate(run.started_at, { hour: 'numeric', minute: '2-digit' })}</span><ChevronRight size={16} /></button>)}</div>)}</div> : <EmptyState icon={Clock3} title="No run history available" description="Workflow runs will appear here after sample data is loaded or repositories are synced." />}
    {!loading && total > 0 && <Pagination page={page} maxPages={maxPages} total={total} onPage={onPage} />}
  </Panel>;
}

function TrendsPage({ failures, failureByDay, trendKeys, analyticsError }: { failures: Failures | null; failureByDay: Record<string, unknown>[]; trendKeys: string[]; analyticsError: string }) {
  const categories = Object.entries(analyticsError ? {} : failures?.by_category || {}).map(([name, value]) => ({ name, value }));
  return <>
    <div className="stats-grid stats-three"><StatCard label="Failed executions" value={analyticsError ? '—' : failures?.sample_size ?? '—'} helper="All stored failed runs" icon={AlertTriangle} tone="red" /><StatCard label="Failure categories" value={analyticsError ? '—' : categories.length} helper="Categories in current data" icon={BarChart3} tone="blue" /><StatCard label="Observed categories" value={analyticsError ? '—' : categories.length} helper="Across all stored repositories" icon={ShieldCheck} tone="green" /></div>
    <div className="dashboard-grid">
      <Panel title="Failure volume over time" eyebrow="DAILY FAILED RUNS" className="chart-panel chart-wide">
        {analyticsError ? <EmptyState icon={AlertTriangle} title="Failure analytics unavailable" description={analyticsError} /> : failureByDay.length ? <div className="chart-area"><ResponsiveContainer width="100%" height="100%"><LineChart data={failureByDay} margin={{ top: 10, right: 18, left: -18, bottom: 0 }}><CartesianGrid strokeDasharray="3 3" vertical={false} stroke="var(--border-subtle)" /><XAxis dataKey="date" tickLine={false} axisLine={false} tick={{ fontSize: 11, fill: 'var(--text-muted)' }} /><YAxis allowDecimals={false} tickLine={false} axisLine={false} tick={{ fontSize: 11, fill: 'var(--text-muted)' }} /><Tooltip content={<ChartTooltip />} />{trendKeys.map((key, index) => <Line key={key} type="monotone" dataKey={key} name={key} stroke={PALETTE[index % PALETTE.length]} strokeWidth={2.4} dot={{ r: 2.5 }} activeDot={{ r: 5 }} />)}</LineChart></ResponsiveContainer></div> : <EmptyState icon={TrendingUp} title="No failure history to chart" description="The API reports no failed workflow runs yet." />}
      </Panel>
      <Panel title="Failures by category" eyebrow="DISTRIBUTION" className="chart-panel">
        {analyticsError ? <EmptyState icon={AlertTriangle} title="Category data unavailable" description={analyticsError} /> : categories.length ? <div className="trend-donut-layout"><div className="trend-donut"><ResponsiveContainer width="100%" height="100%"><PieChart><Pie data={categories} dataKey="value" nameKey="name" innerRadius="62%" outerRadius="88%" paddingAngle={3} stroke="none">{categories.map((item, index) => <Cell key={item.name} fill={PALETTE[index % PALETTE.length]} />)}</Pie><Tooltip content={<ChartTooltip />} /></PieChart></ResponsiveContainer><div className="donut-center"><b>{failures?.sample_size ?? 0}</b><span>total</span></div></div></div> : <EmptyState icon={BarChart3} title="No categorized failures" description="There is no category distribution to display." />}
      </Panel>
      <Panel title="Recurring failure patterns" eyebrow="OBSERVED CATEGORIES" className="chart-panel chart-wide">
        {analyticsError ? <EmptyState icon={AlertTriangle} title="Failure patterns unavailable" description={analyticsError} /> : categories.length ? <div className="trend-patterns">{categories.map((item, index) => <div className="trend-pattern" key={item.name}><span className="trend-pattern-color" style={{ background: PALETTE[index % PALETTE.length] }} /><div><b>{item.name}</b><small>Observed among failed runs</small></div><strong>{item.value}</strong><span>{item.value === 1 ? 'run' : 'runs'}</span></div>)}</div> : <EmptyState icon={ShieldCheck} title="No recurring patterns" description="Failure categories will appear after failed runs are stored." />}
      </Panel>
    </div>
    <p className="data-note"><CircleHelp size={15} />Trends use the stored failed-run data returned by the API. This endpoint does not provide workflow success volume, date filters, or per-repository failure rankings.</p>
  </>;
}

function EvaluationPage({ evaluation, evaluationError }: { evaluation: Evaluation | null; evaluationError: string }) {
  const labels = Object.keys(evaluation?.confusion_matrix || {});
  const measured = evaluationError ? 0 : evaluation?.sample_count || 0;
  return <>
    <div className="notice-card"><ShieldCheck size={19} /><div><b>Measured results use evaluator submissions</b><span>Synthetic fixtures are shown separately and excluded from model performance metrics.</span></div><span className="notice-tag">EVIDENCE BASED</span></div>
    <div className="stats-grid">
      <StatCard label="Evaluated samples" value={evaluationError ? '—' : measured} helper="Real evaluator-submitted records" icon={Activity} tone="blue" />
      <StatCard label="Classification accuracy" value={evaluation?.accuracy == null ? '—' : `${(evaluation.accuracy * 100).toFixed(1)}%`} helper={measured ? 'Correct categories / evaluated samples' : 'No measured score yet'} icon={CheckCircle2} tone="green" />
      <StatCard label="Summary rating" value={evaluation?.summary_score_mean == null ? '—' : `${evaluation.summary_score_mean.toFixed(1)} / 5`} helper="Human rubric average" icon={Sparkles} tone="amber" />
      <StatCard label="Evidence relevance" value={evaluation?.evidence_score_mean == null ? '—' : `${evaluation.evidence_score_mean.toFixed(1)} / 5`} helper="Human rubric average" icon={ShieldCheck} tone="blue" />
    </div>
    {evaluationError ? <Panel title="Evaluation data" eyebrow="MODEL QUALITY" className="empty-eval-panel"><EmptyState icon={AlertTriangle} title="Evaluation data unavailable" description={evaluationError} /></Panel> : measured ? <Panel title="Classification confusion matrix" eyebrow={`${measured} REAL EVALUATION${measured === 1 ? '' : 'S'}`} className="matrix-panel">
      {labels.length ? <div className="matrix-scroll"><table className="matrix-table"><thead><tr><th>Actual ↓ / Predicted →</th>{labels.map((label) => <th key={label}>{label}</th>)}</tr></thead><tbody>{labels.map((actual) => <tr key={actual}><th>{actual}</th>{labels.map((predicted) => <td className={actual === predicted ? 'matrix-correct' : ''} key={predicted}>{evaluation?.confusion_matrix[actual]?.[predicted] ?? 0}</td>)}</tr>)}</tbody></table></div> : <EmptyState title="No confusion matrix" description="No category labels are available for these evaluations." />}
    </Panel> : <Panel title="Evaluation data" eyebrow="MODEL QUALITY" className="empty-eval-panel"><EmptyState icon={ShieldCheck} title="No real evaluations yet" description="Classification metrics become available after evaluators submit labeled runs and human ratings through the evaluation API." /></Panel>}
    <div className="evaluation-foot"><span><b>{evaluationError ? '—' : evaluation?.synthetic_fixture_count ?? 0}</b> synthetic fixtures excluded</span><span><b>{evaluationError ? '—' : evaluation?.evaluation_samples ?? 0}</b> total evaluation records including fixtures</span><span>Precision, recall, and F1 are not returned by this API.</span></div>
  </>;
}

function RunAnalysis({ run, detail, similar, loading, working, onBack, onAnalyze, onOpen, onCopyLogs }: {
  run: Run; detail: RunDetail | null; similar: Run[]; loading: boolean; working: boolean; onBack: () => void;
  onAnalyze: (mode: 'deterministic' | 'gemini') => void; onOpen: (run: Run) => void; onCopyLogs: () => void;
}) {
  const [analysisMode, setAnalysisMode] = useState<'deterministic' | 'gemini'>('deterministic');
  const analysis = detail?.analysis || run.analysis;
  const canAnalyze = run.conclusion === 'failure';
  const confidence = Math.max(0, Math.min(100, Math.round((analysis?.confidence || 0) * 100)));
  return <>
    <button className="back-link" onClick={onBack}><ChevronLeft size={16} />Back to runs</button>
    <div className="analysis-header"><div className="analysis-run-icon"><FileCode2 size={20} /></div><div className="analysis-run-title"><div className="analysis-title-line"><h1>{run.workflow_name}</h1><StatusBadge run={run} />{run.is_synthetic && <span className="synthetic-tag">SAMPLE RUN</span>}</div><div className="run-metadata"><span>{run.repository}</span><i>·</i><span><GitBranch size={13} />{run.branch}</span><i>·</i><span>Run #{run.github_id}</span><i>·</i><span><Clock3 size={13} />{formatDate(run.started_at)}</span></div></div>
      <div className="analysis-header-actions">{run.html_url && <a className="button button-secondary" href={run.html_url} target="_blank" rel="noreferrer"><ExternalLink size={15} />View on GitHub</a>}{canAnalyze && <><label className="select-wrap"><span>Method</span><select aria-label="Analysis method" value={analysisMode} onChange={(event) => setAnalysisMode(event.target.value as 'deterministic' | 'gemini')}><option value="deterministic">Deterministic</option><option value="gemini">Gemini AI</option></select><ChevronDown size={14} /></label><button className="button button-primary" disabled={working || loading} onClick={() => onAnalyze(analysisMode)}>{working ? <span className="spinner light" /> : <Sparkles size={15} />}{working ? 'Analyzing…' : analysis ? 'Re-analyze' : 'Analyze failure'}</button></>}</div>
    </div>
    {loading ? <LoadingState /> : <div className="analysis-layout">
      <div className="analysis-main-column">
        <Panel title="Failure analysis" eyebrow="WHAT HAPPENED" className="summary-panel">
          {analysis ? <><div className="summary-category"><span className="category-chip"><AlertTriangle size={14} />{analysis.category || 'Unclassified failure'}</span><span className={`source-chip ${analysis.is_live_ai ? 'ai' : ''}`}><span />{analysis.is_live_ai ? 'Gemini AI' : 'Deterministic'}</span></div><p className="analysis-summary">{analysis.summary || 'No summary was returned for this run.'}</p><div className="confidence-row"><span>Model confidence</span><div className="confidence-track"><i style={{ width: `${confidence}%` }} /></div><b>{confidence}%</b></div></>
            : <div className="analysis-empty"><div className="empty-icon"><Sparkles size={20} /></div><div><b>{canAnalyze ? 'Analysis has not been run' : 'No failure analysis available'}</b><p>{canAnalyze ? 'Analyze this failed run to classify it and surface log evidence.' : 'Analysis is available for runs with a failure conclusion.'}</p></div>{canAnalyze && <button className="button button-primary" disabled={working} onClick={() => onAnalyze(analysisMode)}>{working ? 'Analyzing…' : 'Analyze failure'}</button>}</div>}
        </Panel>
        <Panel title="Supporting log evidence" eyebrow="SOURCE LINES" className="evidence-panel">
          {analysis?.evidence?.length ? <div className="evidence-list">{analysis.evidence.map((item, index) => <div className="evidence-row" key={`${item.line}-${index}`}><span className="evidence-line">{item.line ? `L${item.line}` : '—'}</span><code>{item.excerpt}</code></div>)}</div> : <div className="section-empty">{analysis ? 'No validated log excerpts were returned.' : 'Run an analysis to surface supporting lines from the log.'}</div>}
        </Panel>
        <Panel title="Raw workflow logs" eyebrow="LOG CONTEXT" action={<button className="text-button" onClick={onCopyLogs} disabled={!detail?.log_text}><Copy size={14} />Copy logs</button>} className="log-panel">
          {detail?.log_text ? <div className="log-viewer"><div className="log-toolbar"><span><i />Workflow output</span><span>{detail.log_text.split('\n').length} lines</span></div><pre>{detail.log_text}</pre></div> : <div className="section-empty">No log text is stored for this workflow run.</div>}
        </Panel>
      </div>
      <div className="analysis-side-column">
        <Panel title="Possible causes" eyebrow="HYPOTHESES" className="side-panel">
          {analysis?.possible_causes?.length ? <div className="hypothesis-list">{analysis.possible_causes.map((cause, index) => <div className="hypothesis-item" key={cause}><span>{index + 1}</span><p>{cause}</p></div>)}</div> : <div className="section-empty">Potential causes are hypotheses and appear after analysis.</div>}
        </Panel>
        <Panel title="Suggested checks" eyebrow="DEBUGGING STEPS" className="side-panel">
          {analysis?.suggested_checks?.length ? <ul className="suggestion-list">{analysis.suggested_checks.map((item) => <li key={item}><CheckCircle2 size={16} /><span>{item}</span></li>)}</ul> : <div className="section-empty">Suggested checks will appear after analysis. These are recommendations, not actions performed by DeploySense.</div>}
          {analysis?.uncertainties?.length ? <div className="uncertainty-box"><CircleHelp size={15} /><div><b>Uncertainty</b>{analysis.uncertainties.map((item) => <p key={item}>{item}</p>)}</div></div> : null}
        </Panel>
        <Panel title="Similar historical failures" eyebrow="RELATED RUNS" className="side-panel similar-panel">
          {similar.length ? <div className="similar-list">{similar.map((item) => <button className="similar-item" key={item.id} onClick={() => onOpen(item)}><span className="similar-icon"><AlertTriangle size={15} /></span><span className="similar-copy"><b>{item.workflow_name}</b><small>{item.repository} · {formatDate(item.started_at, { month: 'short', day: 'numeric', year: 'numeric' })}</small></span><span className="similar-category">{item.analysis?.category || 'Failure'}</span><ChevronRight size={15} /></button>)}</div> : <div className="section-empty">No matching analyzed failures in the stored runs.</div>}
        </Panel>
        <div className="hypothesis-note"><ShieldCheck size={16} /><span>Evidence-backed hypotheses. Root cause is not confirmed by this analysis.</span></div>
      </div>
    </div>}
  </>;
}

function WorkspacePage({ connection, githubConfigured, githubIntegration, syntheticDataMode, overview, repositories, apiUrl }: {
  connection: ConnectionStatus; githubConfigured: boolean | null; githubIntegration: GitHubIntegration | null; syntheticDataMode: boolean | null;
  overview: Overview | null; repositories: Repository[]; apiUrl: string;
}) {
  const databaseStatus = connection === 'connected' ? 'Connected' : connection === 'database-unavailable' ? 'Unavailable' : connection === 'connecting' ? 'Checking…' : 'Unknown while API is offline';
  const githubStatus = githubIntegration ? githubStatusLabel(githubIntegration.status) : githubConfigured === null ? 'Checking…' : githubConfigured ? 'Configured; checking status' : 'Not configured';
  const syntheticCount = repositories.filter((item) => item.is_synthetic).length;
  const githubCount = repositories.filter((item) => !item.is_synthetic).length;
  return <div id="workspace-information" tabIndex={-1}>
    <div className="stats-grid stats-three">
      <StatCard label="Total workflow runs" value={overview?.total_runs ?? '—'} helper="Stored executions" icon={Activity} tone="blue" />
      <StatCard label="Successful runs" value={overview?.successful_runs ?? '—'} helper="From stored run records" icon={CheckCircle2} tone="green" />
      <StatCard label="Failed runs" value={overview?.failed_runs ?? '—'} helper="From stored run records" icon={AlertTriangle} tone="red" />
    </div>
    <div className="settings-grid workspace-grid">
      <Panel title="Workspace overview" eyebrow="LOCAL WORKSPACE"><div className="settings-rows">
        <SettingsRow label="Workspace name" value="DeploySense local workspace" />
        <SettingsRow label="Workspace type" value="Local workspace" />
        <SettingsRow label="Workspace status" value={connectionLabel(connection)} tone={connection === 'connected' ? 'green' : connection.includes('unavailable') ? 'red' : ''} />
        <SettingsRow label="Sample data mode" value={syntheticDataMode === null ? 'Unknown' : syntheticDataMode ? 'Enabled' : 'Disabled'} />
        <SettingsRow label="API base URL" value={apiUrl} mono />
      </div></Panel>
      <Panel title="Integration status" eyebrow="LIVE CHECKS"><div className="settings-rows">
        <SettingsRow label="Backend API" value={connection === 'backend-unavailable' ? 'Unavailable' : connection === 'connecting' ? 'Connecting' : 'Connected'} tone={connection === 'connected' ? 'green' : connection === 'backend-unavailable' ? 'red' : ''} />
        <SettingsRow label="Database" value={databaseStatus} tone={databaseStatus === 'Connected' ? 'green' : databaseStatus === 'Unavailable' ? 'red' : ''} />
        <SettingsRow label="GitHub integration" value={githubStatus} tone={githubIntegration?.status === 'connected' ? 'green' : githubIntegration?.status === 'authentication_failed' ? 'red' : ''} />
        <SettingsRow label="Synthetic sample repositories" value={String(syntheticCount)} />
        <SettingsRow label="GitHub repositories" value={String(githubCount)} />
      </div></Panel>
    </div>
    <p className="settings-note"><CircleHelp size={16} /><span>GitHub status reflects whether a backend token is configured. The token itself is never sent to this page.</span></p>
  </div>;
}

function SettingsPage({ connection, syntheticDataMode, appearance, onAppearanceChange, repositories, apiUrl, githubConfigured, githubIntegration, onSyncGithub, working }: {
  connection: ConnectionStatus; syntheticDataMode: boolean | null; repositories: Repository[]; apiUrl: string; githubConfigured: boolean | null;
  appearance: Appearance; onAppearanceChange: (appearance: Appearance) => void;
  githubIntegration: GitHubIntegration | null; onSyncGithub: () => void; working: boolean;
}) {
  const syntheticCount = repositories.filter((item) => item.is_synthetic).length;
  const connectedCount = repositories.filter((item) => !item.is_synthetic).length;
  const tokenConfigured = githubIntegration?.token_configured ?? githubConfigured;
  return <><PageHeading page="Settings" subtitle="Workspace and integration status. These values are reported by the current application." />
    <div className="settings-grid"><Panel title="Workspace information" eyebrow="LOCAL ENVIRONMENT"><div className="settings-rows"><SettingsRow label="Workspace" value="Developer workspace" /><SettingsRow label="Sample data mode" value={syntheticDataMode === null ? 'Unknown' : syntheticDataMode ? 'Enabled' : 'Disabled'} /><SettingsRow label="Synthetic sample repositories" value={String(syntheticCount)} /><SettingsRow label="GitHub repositories" value={String(connectedCount)} /></div></Panel>
      <Panel title="Service connectivity" eyebrow="APPLICATION STATUS"><div className="settings-rows"><SettingsRow label="API status" value={connectionLabel(connection)} tone={connection === 'connected' ? 'green' : connection.includes('unavailable') ? 'red' : ''} /><SettingsRow label="API base URL" value={apiUrl} mono /><SettingsRow label="AI provider" value="Configuration status is not exposed by the API" /></div></Panel>
      <Panel title="Appearance" eyebrow="DISPLAY PREFERENCE"><label className="appearance-select"><span>Theme</span><select value={appearance} onChange={(event) => onAppearanceChange(event.target.value as Appearance)} aria-label="Appearance theme"><option value="dark">Dark</option><option value="light">Light</option><option value="system">System</option></select></label><p className="appearance-hint">Saved in this browser. System follows your operating system preference.</p></Panel>
    </div>
    <Panel title="GitHub integration" eyebrow="REPOSITORY SYNCHRONIZATION" className="github-settings-panel">
      <div className="settings-rows github-settings-rows">
        <SettingsRow label="Integration status" value={githubStatusLabel(githubIntegration?.status ?? null)} tone={githubIntegration?.status === 'connected' ? 'green' : githubIntegration?.status === 'authentication_failed' ? 'red' : ''} />
        <SettingsRow label="Token" value={tokenConfigured === null ? 'Unknown' : tokenConfigured ? 'Configured; value hidden' : 'Not configured'} />
        <SettingsRow label="Last successful sync" value={githubIntegration?.last_successful_sync_at ? formatDate(githubIntegration.last_successful_sync_at, { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' }) : 'No successful sync recorded this session'} />
      </div>
      {githubIntegration?.message && githubIntegration.status !== 'connected' && <p className="github-settings-message">{githubIntegration.message}</p>}
      <div className="github-instructions"><b>Configure integration</b><p>Set <code>GITHUB_TOKEN</code> in the repository root <code>.env</code>, <code>backend/.env</code>, or the backend process environment, then restart the API. Use a token with read-only repository metadata and Actions access.</p></div>
      <button className="button button-primary" onClick={onSyncGithub} disabled={working || connection !== 'connected'}><Github size={15} />{working ? 'Syncing…' : 'Sync GitHub'}</button>
    </Panel>
    <div className="settings-note"><CircleHelp size={16} /><span>Secrets, API keys, and provider settings are managed by the backend environment. The token value is never sent to this page.</span></div>
  </>;
}
function SettingsRow({ label, value, tone = '', mono = false }: { label: string; value: string; tone?: string; mono?: boolean }) {
  return <div className="settings-row"><span>{label}</span><b className={`${tone ? `tone-${tone}` : ''} ${mono ? 'mono-value' : ''}`} title={value}>{value}</b></div>;
}
