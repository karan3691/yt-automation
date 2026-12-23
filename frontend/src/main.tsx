import { StrictMode, useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import {
  Activity, ArrowDownToLine, ArrowDown, ArrowUp, ArrowUpRight, AudioLines, BarChart3, CalendarDays,
  Check, ChevronDown, ChevronRight, CircleHelp, CirclePlay, Clapperboard, Clock3, ExternalLink,
  Film, Gauge, ListFilter, Menu, Pause, Play, Plus, Radio, RefreshCw, Search, Settings2, ShieldCheck,
  Sparkles, SquareTerminal, TrendingUp, Upload as UploadIcon, Video, X, Zap,
} from 'lucide-react'
import { api, dateLabel, labelFor, modeLabel, number, stages,
  type Analytics, type EditorDraft, type Event, type Job, type MetricRow, type Project, type Rights, type Scene,
  type Settings, type Trend, type Provider, type ShotType } from './data'
import './styles.css'

const nav = [
  ['Overview', '/', Gauge], ['Trends Explorer', '/trends', TrendingUp], ['Production Pipeline', '/pipeline', Activity],
  ['Video Library', '/library', Film], ['Calendar', '/calendar', CalendarDays], ['Analytics', '/analytics', BarChart3],
  ['Media Rights', '/rights', ShieldCheck], ['System Logs', '/logs', SquareTerminal], ['Settings', '/settings', Settings2],
] as const

const pageInfo: Record<string, [string, string]> = {
  '/': ['Overview', 'Track production, trending topics, and upcoming publications.'],
  '/trends': ['Trends Explorer', 'Ranked opportunities drawn from your configured sources.'],
  '/pipeline': ['Production Pipeline', 'Track each project from research through publication.'],
  '/library': ['Video Library', 'Preview, edit, and export your finished Shorts.'],
  '/calendar': ['Publishing Calendar', 'Manage upcoming YouTube publications and local jobs.'],
  '/analytics': ['Analytics', 'Explore measured performance for your connected channel.'],
  '/rights': ['Media Rights', 'Inspect licensing, attribution, and approval for source assets.'],
  '/logs': ['System Logs', 'Inspect activity, provider errors, and job history.'],
  '/settings': ['Studio Settings', 'Configure your channel, creative defaults, and publishing controls.'],
}

type Run = (action: () => Promise<unknown>, success?: string) => Promise<boolean>
const asError = (error: unknown) => error instanceof Error ? error.message : 'Something went wrong'
const cx = (...names: (string | false | undefined)[]) => names.filter(Boolean).join(' ')

function go(to: string) {
  if (window.location.pathname !== to) {
    history.pushState(null, '', to)
    window.dispatchEvent(new PopStateEvent('popstate'))
    window.scrollTo(0, 0)
  }
}

function Link({to, children, className, current}: {to: string; children: ReactNode; className?: string; current?: boolean}) {
  return <a className={className} href={to} aria-current={current ? "page" : undefined} onClick={e => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return
    e.preventDefault()
    go(to)
  }}>{children}</a>
}

function Badge({children, tone}: {children: ReactNode; tone?: string}) {
  return <span className={cx('badge', tone && 'badge-' + tone)}><i />{children}</span>
}

function stateTone(stage: string) {
  if (['Ready','Published','Approved','done','Verified','Scheduled'].includes(stage)) return 'green'
  if (['Failed','Rejected','failed','Upload issue','error'].includes(stage)) return 'red'
  if (['running','Uploading','Editing','queued','warning','Needs render'].includes(stage)) return 'amber'
  return 'neutral'
}

function Empty({icon: Icon = Film, title, children, action}: {icon?: typeof Film; title: string; children?: ReactNode; action?: ReactNode}) {
  return <div className="empty"><div className="empty-icon"><Icon size={21}/></div><strong>{title}</strong>
    {children && <p>{children}</p>}{action}</div>
}

function Section({title, icon: Icon, action, children}: {title: string; icon?: typeof Film; action?: ReactNode; children: ReactNode}) {
  return <section className="panel"><div className="panel-head"><h2>{Icon && <Icon size={17}/>} {title}</h2>{action}</div>{children}</section>
}

function App() {
  const [path, setPath] = useState(location.pathname)
  const [settings, setSettings] = useState<Settings>()
  const [projects, setProjects] = useState<Project[]>([])
  const [jobs, setJobs] = useState<Job[]>([])
  const [trendData, setTrendData] = useState<{trends: Trend[]; providers: Provider[]}>({trends: [], providers: []})
  const [metrics, setMetrics] = useState<Analytics>({series: {}, learning: {}})
  const [notice, setNotice] = useState<{text: string; error?: boolean}>()
  const [loadError, setLoadError] = useState('')
  const [loaded, setLoaded] = useState(false)
  const [busy, setBusy] = useState(false)
  const [menu, setMenu] = useState(false)
  const [newOpen, setNewOpen] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const [search, setSearch] = useState('')
  const [now, setNow] = useState(Date.now())
  const work = useRef(false)
  const projectId = path.match(/^\/library\/(\d+)$/)?.[1]
  const active = projectId ? '/library' : path
  const [title, subtitle] = projectId ? ['Video Editor', 'Edit scenes, narration, and upload metadata.'] : pageInfo[path] || pageInfo['/']

  const refresh = useCallback(async () => {
    try {
      const [s, p, j, t, a] = await Promise.all([
        api<Settings>('/settings'), api<Project[]>('/projects'), api<Job[]>('/jobs'),
        api<typeof trendData>('/trends'), api<Analytics>('/analytics'),
      ])
      setSettings(s); setProjects(p); setJobs(j); setTrendData(t); setMetrics(a)
      setLoadError(''); setLoaded(true)
    } catch (error) {
      setLoadError(asError(error))
    }
  }, [])

  useEffect(() => {
    const handle = () => {setPath(location.pathname); setNewOpen(false); setMenu(false); setSearchOpen(false)}
    const keyboard = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {event.preventDefault(); setSearchOpen(x => !x)}
      if (event.key === 'Escape') {setSearchOpen(false); setNewOpen(false)}
    }
    addEventListener('popstate', handle)
    addEventListener('keydown', keyboard)
    void refresh()
    const interval = setInterval(() => {setNow(Date.now()); void refresh()}, 4500)
    return () => {removeEventListener('popstate', handle); removeEventListener('keydown', keyboard); clearInterval(interval)}
  }, [refresh])

  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(undefined), notice.error ? 9500 : 4500)
    return () => clearTimeout(timer)
  }, [notice])

  const run: Run = async (action, success) => {
    if (work.current) return false
    work.current = true
    setBusy(true)
    try {
      await action()
      await refresh()
      if (success) setNotice({text: success})
      return true
    } catch (error) {
      setNotice({text: asError(error), error: true})
      return false
    } finally {
      setBusy(false)
      work.current = false
    }
  }

  const sample = projects.find(p => p.sample)
  const newMenu = <div className="dropdown"><Link to="/trends"><TrendingUp size={16}/> Create from a trend</Link>
    {sample ? <Link to={`/library/${sample.id}`}><Clapperboard size={16}/> Open sample Short</Link> :
    <button onClick={() => {setNewOpen(false); void run(async () => {const result = await api<Project>('/sample', 'POST', {}); go(`/library/${result.id}`)})}}><Clapperboard size={16}/> Generate sample Short</button>}
    <button onClick={() => {setNewOpen(false); void run(() => api('/tasks/daily','POST',{}), 'Production cycle queued.')}}><Zap size={16}/> Run production cycle</button></div>

  return <div className="shell">
    <a className="skip" href="#main">Skip to main content</a>
    {menu && <button className="nav-dimmer" aria-label="Close navigation" onClick={() => setMenu(false)} />}
    <aside inert={searchOpen} className={cx('sidebar', menu && 'sidebar-open')}>
      <Link to="/" className="brand"><span className="brand-mark"><Play size={19} fill="currentColor"/></span>
        <span>Shorts Autopilot<small>PRODUCTION STUDIO</small></span></Link>
      <div className="workspace"><span className="workspace-icon"><Video size={17}/></span>
        <div><b>{settings?.channel.title || settings?.preferences.channel_name || 'Local studio'}</b><small>{settings?.channel.external_id ? 'YouTube connected' : 'Local workspace'}</small></div>
        <Link to="/settings" className="workspace-link"><ChevronRight size={15}/><span className="sr-only">Channel settings</span></Link></div>
      <nav className="navigation" aria-label="Studio">
        <div className="nav-label">WORKSPACE</div>
        {nav.slice(0, 7).map(([name, to, Icon]) => <Link key={to} to={to} current={active === to} className={cx('nav-link', active === to && 'current')}>
          <Icon size={17}/>{name}{active === to && <span className="nav-indicator"/>}</Link>)}
        <div className="nav-label nav-label-second">SYSTEM</div>
        {nav.slice(7).map(([name, to, Icon]) => <Link key={to} to={to} current={active === to} className={cx('nav-link', active === to && 'current')}><Icon size={17}/>{name}</Link>)}
      </nav>
      <div className="side-footer"><Link to="/settings"><CircleHelp size={16}/> Setup & connection <ArrowUpRight size={13}/></Link>
        <small><i/> Local engine · macOS</small></div>
    </aside>
    <div className="main-shell" inert={searchOpen}>
      <header className="topbar"><div className="crumb"><button className="icon-button mobile-menu" aria-label="Open navigation" onClick={() => setMenu(!menu)}><Menu size={21}/></button><span>Studio</span><ChevronRight size={13}/><b>{title}</b></div>
        <div className="top-actions"><button className="system-search" onClick={() => setSearchOpen(true)} aria-label="Search studio"><Search size={15}/><span>Search</span><kbd>⌘ K</kbd></button>
          <Badge tone={settings?.preferences.paused ? 'amber' : 'green'}>{settings?.preferences.paused ? 'Paused' : modeLabel(settings?.preferences.mode)}</Badge>
          <span className="profile" aria-label="Local workspace">{(settings?.channel.title || settings?.preferences.channel_name || 'DL').split(' ').map(x => x[0]).slice(0, 2).join('')}</span></div>
      </header>
      <main id="main" className="page">
        <div className="page-title"><div><h1>{title}</h1><p>{subtitle}</p></div>
          <div className="page-actions">
            {settings && <button className="button secondary pause-top" disabled={busy} onClick={() => void run(
              () => api('/pause', 'POST', {paused: !settings.preferences.paused}),
              settings.preferences.paused ? 'Automation resumed.' : 'Automation paused.')} >
              {settings.preferences.paused ? <Play size={15}/> : <Pause size={15}/>}<span>{settings.preferences.paused ? 'Resume' : 'Pause'}</span>
            </button>}
            <div className="new-group"><button className="button primary" onClick={() => setNewOpen(!newOpen)} aria-expanded={newOpen}><Plus size={17}/> New Short <ChevronDown size={14}/></button>{newOpen && newMenu}</div>
          </div>
        </div>
        {loadError && <div className="inline-error" role="alert">Studio connection unavailable. {loadError} <button className="text-button" onClick={() => void refresh()}>Retry</button></div>}
        {!loaded && !loadError && <div className="loading" role="status"><RefreshCw size={16} className="spinner"/> Loading studio</div>}
        {loaded && <>
          {path === '/' && <Overview {...{settings, projects, jobs, metrics, now, run, busy}} trends={trendData.trends} />}
          {path === '/trends' && <Trends {...trendData} {...{run, busy, settings, projects}} />}
          {path === '/pipeline' && <Pipeline {...{projects, jobs, run, busy}}/>}
          {path === '/library' && <Library projects={projects} run={run}/>}
          {projectId && <Editor key={projectId} id={Number(projectId)} updated={projects.find(p => p.id === Number(projectId))} {...{run,busy,settings,jobs}}/>}
          {path === '/calendar' && <Calendar {...{projects, jobs, run, busy, settings}} />}
          {path === '/analytics' && <AnalyticsPage {...{metrics, settings, projects, run, busy}} />}
          {path === '/rights' && <MediaRights {...{jobs, projects, run, busy}}/>}
          {path === '/logs' && <Logs jobs={jobs}/>}
          {path === '/settings' && settings && <SettingsPage {...{settings, run, busy}}/>}
        </>}
      </main>
    </div>
    {notice && <div className={cx('toast', notice.error && 'toast-error')} role={notice.error ? 'alert' : 'status'}>
      {notice.error ? <Activity size={18}/> : <Check size={18}/>}<span>{notice.text}</span><button className="icon-button" aria-label="Dismiss" onClick={() => setNotice(undefined)}><X size={17}/></button></div>}
    {searchOpen && <div className="overlay" onClick={() => setSearchOpen(false)}><div role="dialog" aria-modal="true" aria-label="Search studio" className="search-dialog" onClick={e => e.stopPropagation()}>
      <div className="search-input"><Search size={20}/><input autoFocus placeholder="Search pages and Shorts…" aria-label="Search pages and Shorts" value={search} onChange={e => setSearch(e.target.value)}/><button className="icon-button" onClick={() => setSearchOpen(false)} aria-label="Close search"><X size={20}/></button></div>
      <div className="search-results">{[...nav.map(([n, to]) => [n, to]), ...projects.map(p => [p.title, `/library/${p.id}`])]
        .filter(([n]) => n.toLowerCase().includes(search.toLowerCase())).slice(0, 12)
        .map(([n, to]) => <Link className="search-result" to={to} key={to}>{n}<ChevronRight size={15}/></Link>)}</div>
    </div></div>}
  </div>
}

function Overview({settings, projects, jobs, trends, metrics, now, run, busy}: {
  settings?: Settings; projects: Project[]; jobs: Job[]; trends: Trend[]; metrics: Analytics; now: number; run: Run; busy: boolean
}) {
  const timeZone = settings?.preferences.timezone || 'America/New_York'
  const day = (date: string | number) => new Intl.DateTimeFormat('en-CA', {timeZone,dateStyle:'short'}).format(new Date(date))
  const count = projects.filter(p => p.rendered_at && day(p.rendered_at) === day(now)).length
  const uploads = projects.filter(p => p.upload?.youtube_id && day(p.upload.created) === day(now)).length
  const scheduled = projects.filter(p => p.stage === 'Scheduled').length
  const failed = jobs.filter(j => j.state === 'failed' && day(j.created) === day(now)).length
  const upcoming = jobs.filter(job => job.state === 'queued').sort((a,b) => a.run_at.localeCompare(b.run_at))[0]
  const daily = metrics.series.daily?.rows
  const local = projects.find(p => p.version)
  const focus = projects.find(p => jobs.some(j => j.project_id === p.id && j.state === 'running')) || local
  const focusIndex = focus ? stages.indexOf(focus.stage) : -1
  const live = jobs.filter(j => j.state === 'running').length
  const date = new Intl.DateTimeFormat('en-US', {weekday: 'long', month: 'long', day: 'numeric',timeZone}).format(new Date(now))
  const cards = [
    ['Generated today', count, Film, 'mint', `Daily target · ${settings?.preferences.daily_limit ?? 5}`],
    ['Uploaded today', uploads, UploadIcon, 'blue', settings?.channel.external_id ? 'YouTube uploads' : 'YouTube disconnected'],
    ['Scheduled', scheduled, CalendarDays, 'purple', 'Upcoming on YouTube'],
    ['Failed jobs', failed, Activity, 'orange', failed ? 'Review the system logs' : 'No failures today'],
  ] as const
  return <>
    <div className="date-row"><span><CalendarDays size={14}/>{date}</span><span><Radio size={14}/>{live ? `${live} active job${live > 1 ? 's' : ''}` : 'Worker idle'}</span></div>
    <div className="stat-grid">{cards.map(([n, value, Icon, tone, foot]) =>
      <section className="stat" key={n}><div className="stat-top"><span>{n}</span><div className={`stat-icon ${tone}`}><Icon size={17}/></div></div><b>{value}</b><small>{foot}</small></section>)}</div>
    <div className="launch-grid">
      <Section title="Get ready to publish" icon={Check}>
        <div className="setup-checklist">
          <div><Badge tone="green">Ready</Badge><span>Local studio</span><Link to="/pipeline">Pipeline</Link></div>
          <div><Badge tone={trends.length ? 'green' : 'neutral'}>{trends.length ? 'Ready' : 'Pending'}</Badge><span>Discover topics</span><Link to="/trends">Trends</Link></div>
          <div><Badge tone={projects.some(p=>p.version>0) ? 'green' : 'neutral'}>{projects.some(p=>p.version>0) ? 'Ready' : 'Pending'}</Badge><span>Render a Short</span><Link to="/library">Library</Link></div>
          <div><Badge tone={settings?.channel.external_id ? 'green' : 'amber'}>{settings?.channel.external_id ? 'Ready' : 'Pending'}</Badge><span>Connect YouTube</span><Link to="/settings">Settings</Link></div>
        </div>
      </Section>
      <Section title="Needs your attention" icon={Activity}>
        <div className="setup-checklist">
          {projects.filter(p=>['Failed','Rejected','Needs render','Ready'].includes(p.stage)).slice(0,4).map(p=>
            <div key={p.id}><Badge tone={stateTone(p.stage)}>{p.stage}</Badge><span>{p.title}</span>
              <Link to={`/library/${p.id}`}>{p.stage === 'Ready' ? 'Preview' : 'Open draft'}</Link></div>)}
          {settings && !settings.channel.external_id && <div><Badge tone="amber">Setup</Badge><span>YouTube is disconnected</span><Link to="/settings">Connect</Link></div>}
          {!projects.length && <div><Badge tone="neutral">Start</Badge><span>Choose a topic</span><Link to="/trends">Explore</Link></div>}
        </div>
      </Section>
    </div>
    <div className="overview-main">
      <Section title="Production pipeline" icon={Activity} action={<Link to="/pipeline" className="text-link">All jobs <ArrowUpRight size={15}/></Link>}>
        {focus ? <div className="pipeline-preview"><div className="pipeline-context"><div><small>{focus.sample ? 'SAMPLE PROJECT' : focus.category.toUpperCase()}</small><h3>{focus.title}</h3></div><Badge tone={stateTone(focus.stage)}>{focus.stage}</Badge></div>
          <div className="timeline">{stages.slice(0,8).filter(s=>s!=='Discovered'&&s!=='Acquiring Media').map((stage, i) => {
            const index = stages.indexOf(stage)
            const reached = focusIndex > index || focus.stage === 'Ready' && stage === 'Ready'
            const current = focusIndex === index && !reached
            return <div className={cx('timeline-step', reached && 'step-reached', current && 'step-current')} key={stage} aria-current={current ? 'step' : undefined}>
              <span>{reached ? <Check size={14}/> : i + 1}</span><small>{stage === 'Generating Voice' ? 'Voice' : stage === 'Quality Review' ? 'Quality' : stage}</small>
            </div>
          })}</div>
          <div className="pipeline-cta">{focus.version > 0 ? <Link to={`/library/${focus.id}`} className="button secondary"><CirclePlay size={16}/> Open project</Link> :
            <Link to="/pipeline" className="button secondary">View progress <ChevronRight size={15}/></Link>}
            <span><Clock3 size={14}/> {upcoming ? `Next · ${dateLabel(upcoming.run_at)}` : settings?.preferences.recurring ? 'Recurring jobs enabled' : 'No upcoming local jobs'}</span>
          </div></div>
          : <Empty icon={Activity} title="Your pipeline is quiet" action={<button className="button secondary" disabled={busy} onClick={() => void run(() => api('/sample','POST',{}),'Sample render queued.')}><Play size={15}/> Generate sample</button>}>Render the included sample or start from a current trend.</Empty>}
      </Section>
      <Section title="Latest render" icon={Clapperboard} action={<Link to="/library" className="text-link">Library <ArrowUpRight size={15}/></Link>}>
        {local ? <Link to={`/library/${local.id}`} className="featured">
          {(local.files['poster.png'] || local.files['diagram-0.png']) && <img src={local.files['poster.png'] || local.files['diagram-0.png']} alt=""/>}
          <span className="featured-play"><Play size={20} fill="currentColor"/></span>
          <span className="featured-copy"><small>{local.sample ? 'ORIGINAL SAMPLE' : local.category.toUpperCase()}</small><b>{local.title}</b><span>{local.duration?.toFixed(1)}s · 1080p vertical</span></span>
        </Link> : <Empty title="No renders yet" icon={Clapperboard}>Finished videos appear here after rendering.</Empty>}
      </Section>
    </div>
    <div className="overview-bottom">
      <Section title="Trending opportunities" icon={TrendingUp} action={<Link to="/trends" className="text-link">Explore trends <ArrowUpRight size={15}/></Link>}>
        {trends.length ? <div className="table-scroll"><table><thead><tr><th>Topic</th><th>Source</th><th>Score</th></tr></thead><tbody>
          {trends.slice(0,5).map(t => <tr key={t.id}><td><Link to="/trends" className="table-title">{t.title}</Link><small>{t.category}</small></td>
            <td>{t.signals[0]?.provider}</td><td><span className="score" title={`${t.score_coverage}% of score weight available`}>{t.score?.toFixed(1) ?? '—'}</span></td></tr>)}</tbody></table></div> :
          <Empty icon={TrendingUp} title="No trend observations yet" action={<button className="button secondary" disabled={busy} onClick={() => void run(() => api('/tasks/trends','POST',{}),'Trend refresh queued.')}><RefreshCw size={15}/> Refresh trends</button>}>Collect the latest topics from your configured feeds.</Empty>}
      </Section>
      <Section title="Channel performance" icon={BarChart3} action={<Link to="/analytics" className="text-link">Analytics <ArrowUpRight size={15}/></Link>}>
        <div className="mini-performance"><div><small>Recent views</small><b>{number(daily?.length ? daily.reduce((a,r)=>a+Number(r.views || 0),0) : undefined)}</b></div>
          <div><small>Subscribers gained</small><b>{number(daily?.length ? daily.reduce((a,r)=>a+Number(r.subscribersGained || 0),0) : undefined)}</b></div></div>
        {daily?.length ? <Bars rows={daily.slice(-14)} metric="views" label="Daily views"/> :
          <div className="performance-note">{settings?.channel.external_id ? 'Analytics are unavailable until YouTube returns report data.' : <Link to="/settings">Connect YouTube to see analytics <ArrowUpRight size={13}/></Link>}</div>}
        <div className="performance-note">Estimated operating cost today <b>${(settings?.usage['openai-usd'] || 0).toFixed(4)}</b></div>
      </Section>
    </div>
  </>
}

function Trends({trends, providers, projects, run, busy, settings}: {
  trends: Trend[]; providers: Provider[]; projects: Project[]; run: Run; busy: boolean; settings?: Settings
}) {
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('')
  const [min, setMin] = useState(0)
  const [selected, setSelected] = useState<number>()
  const matches = trends.filter(t => t.state !== 'Rejected' && (!category || category === t.category) && t.title.toLowerCase().includes(query.toLowerCase()))
  const count80 = matches.filter(t => (t.score ?? -1) >= 80).length
  const visible = trends.filter(t => (!min || t.state !== 'Rejected' && (t.score ?? -1) >= min) &&
    (!category || category === t.category) && t.title.toLowerCase().includes(query.toLowerCase()))
  const current = visible.find(t => t.id === selected)
  const draftFor = (id: number) => projects.find(project => project.candidate_id === id)
  const nextAction = (topic: Trend, compact = false) => {
    const draft = draftFor(topic.id)
    const className = `button secondary${compact ? ' small' : ''}`
    if (draft) return <Link className={className} to={`/library/${draft.id}`}>
      {['Failed','Rejected','Needs render'].includes(draft.stage) ? 'Revise' : 'Open draft'} <ArrowUpRight size={14}/></Link>
    return <button className={className} disabled={busy || topic.state === 'Rejected'} onClick={() => void run(async () => {
      const result = await api<Project>(`/trends/${topic.id}/generate`,'POST',{})
      go(`/library/${result.id}`)
    })}>Generate</button>
  }
  return <div className="stack">
    <div className="toolbar"><label className="filter-search"><Search size={16}/><input aria-label="Search topics" placeholder="Search topics…" value={query} onChange={e => setQuery(e.target.value)}/></label>
      <select aria-label="Filter by category" value={category} onChange={e => setCategory(e.target.value)}><option value="">All categories</option>
        {[...new Set(trends.map(t => t.category))].sort().map(c => <option key={c}>{c}</option>)}</select>
      <label className="control-inline"><ListFilter size={16}/> Min. score <input aria-label="Minimum score" type="number" min="0" max="100" value={min} onChange={e => setMin(Math.max(0, Math.min(100, +e.target.value)))}/></label>
      <button className={cx('button', min === 80 ? 'primary' : 'secondary')} aria-pressed={min === 80}
        onClick={() => setMin(min === 80 ? 0 : 80)}>80+ shortlist ({count80})</button>
      <button className="button secondary push" disabled={busy} onClick={() => void run(() => api('/tasks/trends', 'POST', {}), 'Trend refresh queued.')}><RefreshCw size={15}/> Refresh trends</button></div>
    <details className="rating-guide">
      <summary>How topic ratings work</summary>
      <p>Scores are weighted estimates from available trend signals, not a promise of views. Coverage shows how much of the configured score weight had data. Compare topics with your own Shorts results before treating a niche or format as a winner.</p>
      {!settings?.youtube_key_configured && <Link to="/settings" className="text-link">Configure a YouTube Data API key for engagement and competition signals <ArrowUpRight size={14}/></Link>}
      {settings?.channel.external_id && <p><a className="text-link" href="https://studio.youtube.com/" target="_blank" rel="noreferrer">Open YouTube Studio Research for audience searches, breakout videos, and Shorts content gaps <ExternalLink size={13}/></a></p>}
    </details>
    <div className={cx('split', current && 'split-detail')}>
      <Section title="Ranked topics" icon={TrendingUp} action={<span className="muted">{visible.length} topics</span>}>
        {visible.length ? <div className="table-scroll"><table><thead><tr><th>Topic</th><th>Region</th><th>Momentum</th><th>Score</th><th>Status</th><th>Action</th></tr></thead><tbody>
          {visible.map(t => <tr key={t.id} className={current?.id === t.id ? 'selected-row' : ''}><td><button className="table-title" onClick={() => setSelected(t.id)}>{t.title}</button><small>{t.signals[0]?.provider} · {t.category}</small></td>
            <td>{t.regions?.join(', ') || 'Global'}</td><td>{t.breakdown.momentum == null ? '—' : Math.round(t.breakdown.momentum)}</td><td><span className="score">{t.score?.toFixed(1) ?? '—'}</span><small className="score-coverage">{t.score_coverage}% coverage</small></td><td><Badge tone={stateTone(draftFor(t.id)?.stage || t.state)}>{draftFor(t.id)?.stage || t.state}</Badge></td><td>{nextAction(t,true)}</td></tr>)}</tbody></table></div> :
          <Empty icon={TrendingUp} title={min && trends.length ? `No topics at ${min} or higher` : trends.length ? 'No matching topics' : 'No topics collected'}>{trends.length ? 'Lower the threshold, change your filters, or refresh for new signals.' : 'Refresh trends to retrieve current feed items.'}</Empty>}
      </Section>
      {current && <Section title="Topic details" action={<button className="icon-button" onClick={() => setSelected(undefined)} aria-label="Close topic details"><X size={18}/></button>}>
        <div className="padded stack"><h3>{current.title}</h3>
          <div className="button-row"><span className="score">{current.score?.toFixed(1) ?? '—'}</span>
            <span className="muted">{current.score_coverage}% score coverage{current.score_coverage < 100 ? ' · Provisional' : ''}</span></div>
          {current.score_basis_title && <p className="muted">Rating based on related coverage: {current.score_basis_title}</p>}
          <p className="muted">{current.eligibility}</p>
          <div className="button-row">{(['approve','reject'] as const).map(action => <button key={action} className="button secondary" disabled={busy} onClick={() => void run(
            () => api(`/trends/${current.id}/${action}`, 'POST', {}), action === 'approve' ? 'Topic approved.' : 'Topic rejected.')}>{action === 'approve' ? 'Approve' : 'Reject'}</button>)}
            {nextAction(current)}
          </div>
          <div className="breakdown">{Object.entries(current.breakdown || {}).map(([key,value]) => <div key={key}>
            <span>{labelFor(key)}{settings && <small> · {settings.preferences.weights[key]}%</small>}</span>
            {value == null ? <span className="muted">Unavailable</span> : <progress aria-label={labelFor(key)} max={100} value={value}/>}
            <b>{value == null ? '—' : Math.round(value)}</b></div>)}</div>
          <p className="muted">{current.velocity_kind ? `${current.velocity_kind} · ${current.views_per_hour?.toFixed(1)}` : 'Engagement velocity unavailable'}{current.adjustment ? ` · Category adjustment ${current.adjustment}` : ''}</p>
          <div className="source-list">{current.signals.map(s => <a href={s.url} target="_blank" rel="noreferrer" key={s.url}><span>{s.title}<small>{s.provider}{s.external_id ? ' · YouTube reference' : ''}</small></span><ExternalLink size={14}/></a>)}</div>
        </div></Section>}
    </div>
    {!!providers.length && <Section title="Source status" icon={Radio}><div className="source-list padded">
      {providers.map(p => <div key={p.id}><span>{p.name}<small>{dateLabel(p.last_fetch)} · {p.error || `${p.items} entries returned`}</small></span><Badge tone={p.error ? 'amber' : 'green'}>{p.error ? 'Unavailable' : 'Fetched'}</Badge></div>)}
    </div></Section>}
  </div>
}

function JobTable({jobs, projects = [], run, busy}: {jobs: Job[]; projects?: Project[]; run: Run; busy: boolean}) {
  if (!jobs.length) return <Empty icon={Activity} title="No jobs to display">Queued, running, and completed jobs appear here.</Empty>
  return <div className="table-scroll"><table><thead><tr><th>Job</th><th>Status</th><th>Run time</th><th>Attempts</th><th>Actions</th></tr></thead><tbody>
    {jobs.slice(0,80).map(j => <tr key={j.id}><td><b className="capitalize">{j.kind}</b> <small>#{j.id}{j.error ? ` · ${j.error}` : ''}</small>
      {j.project_id && <Link className="text-link" to={`/library/${j.project_id}`}>{projects.find(p => p.id === j.project_id)?.title || 'Project'}</Link>}</td>
      <td><Badge tone={stateTone(j.state)}>{j.state}</Badge></td><td>{dateLabel(j.run_at)}</td><td>{j.attempts}</td><td><div className="button-row no-wrap">
        {(['queued','paused','failed','skipped'].includes(j.state)) && <button className="button small secondary" disabled={busy} onClick={() => void run(
          () => api(`/jobs/${j.id}/${j.state === 'queued' ? 'pause' : 'resume'}`, 'POST', {}), 'Job updated.')}>{j.state === 'queued' ? 'Pause' : j.state === 'paused' ? 'Resume' : 'Retry'}</button>}
        {['queued','paused'].includes(j.state) && <button className="button small ghost" disabled={busy} onClick={() => void run(() => api(`/jobs/${j.id}/cancel`, 'POST', {}), 'Job canceled.')}>Cancel</button>}
      </div></td></tr>)}
    </tbody></table></div>
}

function Pipeline({projects, jobs, run, busy}: {projects: Project[]; jobs: Job[]; run: Run; busy: boolean}) {
  const [filter, setFilter] = useState('')
  const active = projects.filter(p => !filter || p.stage === filter)
  return <div className="stack">
    <div className="toolbar"><select value={filter} onChange={e => setFilter(e.target.value)} aria-label="Filter production stage">
      <option value="">All stages</option>{[...new Set([...stages, ...projects.map(p => p.stage)])].map(s => <option key={s}>{s}</option>)}</select>
      <button className="button secondary push" disabled={busy} onClick={() => void run(() => api('/tasks/daily','POST',{}),'Production cycle queued.')}><Zap size={15}/> Run production cycle</button></div>
    <Section title="Projects" icon={Activity}>{active.length ? <div className="table-scroll"><table>
      <thead><tr><th>Project</th><th>Stage</th><th>Progress</th><th>Created</th></tr></thead>
      <tbody>{active.map(p => <tr key={p.id}><td><Link className="table-title" to={`/library/${p.id}`}>{p.title}</Link><small>{p.category}</small></td>
        <td><Badge tone={stateTone(p.stage)}>{p.stage}</Badge>
          {jobs.find(j=>j.project_id===p.id&&j.kind!=='hook_compare'&&j.error)?.error && ['Failed','Upload issue','Rejected'].includes(p.stage) &&
            <small>{jobs.find(j=>j.project_id===p.id&&j.kind!=='hook_compare'&&j.error)?.error}</small>}</td><td><progress aria-label={p.stage} max={stages.length}
          value={p.stage === 'Uploading' && p.upload?.size ? 8 + p.upload.committed / p.upload.size : Math.max(0, stages.indexOf(p.stage)+1)}/></td><td>{dateLabel(p.created)}</td></tr>)}</tbody>
    </table></div> : <Empty title="No projects at this stage">Generate a sample or select a topic in Trends Explorer.</Empty>}</Section>
    <Section title="Job history" icon={Clock3}><JobTable {...{jobs, projects, run, busy}}/></Section>
  </div>
}

function Library({projects, run}: {projects: Project[]; run: Run}) {
  const [query, setQuery] = useState('')
  const [view, setView] = useState('all')
  const visible = projects.filter(p => p.title.toLowerCase().includes(query.toLowerCase()) &&
    (view==='all' || view==='ready' && p.stage==='Ready' || view==='attention' && ['Failed','Rejected','Needs render','Upload issue'].includes(p.stage)))
  return <div className="stack">
    <div className="toolbar"><label className="filter-search"><Search size={16}/><input value={query} placeholder="Search Shorts…" aria-label="Search Shorts" onChange={e => setQuery(e.target.value)}/></label>
      <select aria-label="Filter library" value={view} onChange={e=>setView(e.target.value)}>
        <option value="all">All projects</option><option value="ready">Ready</option><option value="attention">Needs attention</option>
      </select><span className="muted push">{visible.length} {visible.length === 1 ? 'project' : 'projects'}</span></div>
    {visible.length ? <div className="library-grid">{visible.map(p => <section className="library-card" key={p.id}>
      <Link to={`/library/${p.id}`} className="cover">
        {p.files['poster.png'] || p.files['diagram-0.png'] ? <img src={p.files['poster.png'] || p.files['diagram-0.png']} alt=""/> : <Film size={36}/>}
        <span className="featured-play"><Play size={20} fill="currentColor"/></span>
        {p.duration && <span className="cover-duration">{p.duration.toFixed(1)}s</span>}
      </Link>
      <div className="padded"><Badge tone={stateTone(p.stage)}>{p.stage}</Badge>
        <h3><Link to={`/library/${p.id}`}>{p.title}</Link></h3><p className="muted">{p.category} · {dateLabel(p.created)}</p>
        <div className="library-meta"><span>{p.rights_status || 'Rights pending'}</span><b>Quality {p.quality ?? '—'}{p.engagement_score != null ? ` · Engagement ${p.engagement_score}` : ''}</b></div>
        <div className="button-row"><Link className="button secondary" to={`/library/${p.id}`}>Open editor <ArrowUpRight size={14}/></Link>
          {p.files['short.mp4'] && <a className="icon-button" href={p.files['short.mp4'] + '?download=true'} aria-label="Download MP4"><ArrowDownToLine size={17}/></a>}</div>
      </div>
    </section>)}</div> : <div className="panel"><Empty icon={Film} title={query || view!=='all' ? 'No matching Shorts' : 'No Shorts yet'}
      action={!query && view==='all' && <button className="button primary" onClick={() => void run(() => api('/sample','POST',{}),'Sample render queued.')}><Clapperboard size={16}/> Generate sample</button>}>Finished renders appear here.</Empty></div>}
  </div>
}

function sceneFields(scene: Scene): Scene {
  return {
    label:scene.label, visual:scene.visual, shot_type:scene.shot_type, shot_intent:scene.shot_intent || '',
    search_query:scene.search_query || undefined, narration:scene.narration,
    caption:scene.caption || undefined, asset_id:scene.asset_id || undefined,
    trim_start:scene.trim_start || 0, trim_end:scene.trim_end || undefined, crop:scene.crop ?? .5,
  }
}

function editorValues(project: Project): EditorDraft {
  return {
    title: project.title, description: project.metadata_edit?.description || project.script_description || project.metadata?.description?.split('\n\nSources\n')[0] || '',
    scenes: (project.scenes || []).map(sceneFields),
    voice:project.draft_voice || project.voice || '', music_id:project.music_id || null,
    made_for_kids:Boolean(project.madeForKids), synthetic:Boolean(project.synthetic), base_version:project.version,
  }
}

function serializeDraft(draft: EditorDraft) {
  return JSON.stringify({
    title:draft.title,description:draft.description,scenes:draft.scenes.map(sceneFields),
    voice:draft.voice || '',music_id:draft.music_id,synthetic:draft.synthetic,made_for_kids:draft.made_for_kids,
    base_version:draft.base_version,
  })
}

function timedLabel(seconds: number) {
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2,'0')}`
}

function Editor({id, updated, run, busy, settings, jobs}: {id:number; updated?:Project; run:Run; busy:boolean; settings?:Settings; jobs:Job[]}) {
  const [detail, setDetail] = useState<Project>()
  const [error, setError] = useState('')
  const [assets, setAssets] = useState<Rights[]>([])
  const [scenes, setScenes] = useState<Scene[]>([])
  const [notice, setNotice] = useState('')
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [active, setActive] = useState(0)
  const [voice, setVoice] = useState('')
  const [at, setAt] = useState('')
  const [music, setMusic] = useState('')
  const [made, setMade] = useState(false)
  const [synthetic, setSynthetic] = useState(false)
  const [authorized, setAuthorized] = useState(false)
  const [alternative, setAlternative] = useState('')
  const [sourceUrl, setSourceUrl] = useState('')
  const [playhead,setPlayhead] = useState(0)
  const [saveStatus, setSaveStatus] = useState('')
  const [pending, setPending] = useState(false)
  const video = useRef<HTMLVideoElement>(null)
  const loadedVersion = useRef<number | undefined>(undefined)
  const loadedScenes = useRef(false)
  const saved = useRef('')
  const saving = useRef<Promise<unknown>>(Promise.resolve())
  const draftKey = `autopilot-draft-${id}`
  const projectJobs = jobs.filter(j=>j.project_id===id)
  const hasActiveJob = projectJobs.some(j=>['queued','running','paused'].includes(j.state))
  const comparison = projectJobs.find(j=>j.kind==='hook_compare')
  const comparisonResult = projectJobs.find(j=>j.kind==='hook_compare' && j.state==='done' && j.previews?.length)
  const issue = projectJobs.find(j=>j.kind!=='hook_compare' && j.state==='failed')
  const updateKey = projectJobs.map(j=>`${j.id}-${j.state}`).join(',')
  const hydrate = useCallback((base: EditorDraft, status: string, media: Rights[], previousScenes: Scene[] = []) => {
    const {saved_at, ...values} = base
    const draft = {...values, scenes: values.scenes.map(scene => {
      const asset = media.find(item => item.id === scene.asset_id)
      const previousType = scene.asset_id ? previousScenes.find(item => item.asset_id === scene.asset_id)?.shot_type : undefined
      return sceneFields({...scene, shot_type: scene.shot_type ?? (asset ? (asset.kind === 'video' ? 'video' : 'photo') : previousType ?? 'photo')})
    })}
    saved.current=serializeDraft(draft)
    loadedVersion.current=draft.base_version
    loadedScenes.current=draft.scenes.length>0
    setScenes(draft.scenes);setTitle(draft.title);setDescription(draft.description);setVoice(draft.voice||'')
    setMusic(draft.music_id?String(draft.music_id):'');setMade(draft.made_for_kids);setSynthetic(draft.synthetic)
    setSaveStatus(status);setPending(Boolean(status))
    setActive(0)
  },[])
  const reload = useCallback(async () => {
    try {
      const [project,media] = await Promise.all([api<Project>(`/projects/${id}`),api<Rights[]>('/media')])
      setDetail(project);setAssets(media);setError('')
      if (loadedVersion.current!==project.version || (!loadedScenes.current && project.scenes?.length)) {
        let source = project.editor_draft?.base_version===project.version ? project.editor_draft : undefined
        try {
          const local = JSON.parse(localStorage.getItem(draftKey)||'null') as EditorDraft | null
          if (local && local.base_version===project.version && (local.saved_at || '')>(source?.saved_at || '')) source=local
        } catch { /* The server draft remains available when local storage is unavailable. */ }
        hydrate(source||editorValues(project),source?'Draft restored':'',media,project.scenes)
      }
    } catch (e) {setError(asError(e))}
  },[id,draftKey,hydrate])
  useEffect(()=>{void reload()},[reload,updated?.version,updated?.stage,updateKey])
  useEffect(()=>{if(notice)document.getElementById('opening-notice')?.scrollIntoView({block:'center'})},[notice])
  const draft:EditorDraft = {title,description,scenes,voice,music_id:music?Number(music):null,
    synthetic,made_for_kids:made,base_version:detail?.version ?? 0}
  const snapshot = serializeDraft(draft)
  useEffect(()=>{
    if (busy || !detail || !loadedScenes.current || loadedVersion.current!==detail.version || !scenes.length || detail.upload || snapshot===saved.current) return
    setPending(true)
    setSaveStatus('Saving draft…')
    try {localStorage.setItem(draftKey,JSON.stringify({...JSON.parse(snapshot),saved_at:new Date().toISOString()}))} catch { /* Continue with server autosave. */ }
    if (hasActiveJob) {setSaveStatus('Draft stored in this browser');return}
    let current = true
    const timer=setTimeout(()=>{
      const body=JSON.parse(snapshot)
      saving.current=saving.current.catch(()=>undefined).then(async()=>{
        if (!current) return
        const persisted=await api<{saved_at:string}>(`/projects/${id}/draft`,'PUT',body)
        if (current) {
          saved.current=snapshot
          try {localStorage.setItem(draftKey,JSON.stringify({...body,saved_at:persisted.saved_at}))} catch { /* Server autosave succeeded. */ }
          setSaveStatus('Draft autosaved')
        }
      }).catch(e=>{if(current)setSaveStatus(`Saved in this browser. ${asError(e)}`)})
    },650)
    return ()=>{current=false;clearTimeout(timer)}
  },[id,draftKey,busy,detail?.version,detail?.upload?.youtube_id,hasActiveJob,scenes.length,snapshot])
  const seek = (seconds: number) => {
    if(video.current && Number.isFinite(video.current.duration)) video.current.currentTime=seconds
    setPlayhead(seconds)
  }
  const selectScene = (index: number) => {
    setActive(index)
    const scene=scenes[index]
    const rendered=detail?.timeline?.find(t=>t.label===scene?.label && t.narration===scene?.narration)
    if(rendered)seek(rendered.start)
  }
  const change = (patch: Partial<Scene>) => setScenes(rows=>rows.map((s,i)=>i===active?{...s,...patch}:s))
  const move = (direction: number) => {
    const next=active+direction
    if(next<0||next>=scenes.length)return
    const result=[...scenes];[result[active],result[next]]=[result[next],result[active]]
    setScenes(result);setActive(next)
  }
  if (error) return <div className="inline-error" role="alert">{error} <button className="text-button" onClick={()=>void reload()}>Retry</button></div>
  if (!detail) return <div className="loading"><RefreshCw className="spinner" size={16}/> Loading project</div>
  const p={...detail,...updated}
  const file=p.files['short.mp4']
  const scene=scenes[active]
  const shotType = scene?.shot_type ?? 'photo'
  const changeShotType = (type: ShotType) => {
    const asset = assets.find(item => item.id === scene?.asset_id)
    const matches = asset?.kind === (type === 'video' ? 'video' : 'image')
    change(matches ? {shot_type:type} : {shot_type:type,asset_id:undefined,trim_start:0,trim_end:undefined})
  }
  const action=(name:string,body={},status='Project updated.')=>run(()=>api(`/projects/${id}/${name}`,'POST',body),status)
  const save=async()=>{
    await saving.current
    const {base_version,...body}=JSON.parse(snapshot) as EditorDraft
    await api(`/projects/${id}`,'PUT',body)
    saved.current=snapshot
    try {localStorage.removeItem(draftKey)} catch { /* The project edits were saved on the server. */ }
    setPending(false);setSaveStatus('Edits saved')
  }
  const saveAndRender=async()=>{await save();await api(`/projects/${id}/render`,'POST',{voice:voice||undefined})}
  const discard=async()=>{
    await saving.current
    await api(`/projects/${id}/draft`,'DELETE')
    try {localStorage.removeItem(draftKey)} catch { /* The server draft was removed. */ }
    hydrate(editorValues(detail),'',assets)
  }
  const compare=()=>run(()=>api(`/projects/${id}/hook-comparisons`,'POST',{
    opening:sceneFields(scenes[0]),alternative,voice:voice||undefined,
  }),'Both opening previews are queued.')
  const useAlternative=()=>{
    const chosen=(comparisonResult?.alternative||alternative).trim()
    if(!chosen||!scenes.length)return
    const punctuation=/[.!?]$/.test(chosen)?'':'.'
    const [,rest]=scenes[0].narration.trim().split(/(?<=[.!?])\s+(.+)/s,2)
    setScenes(rows=>rows.map((item,index)=>index?item:{...item,narration:[chosen+punctuation,rest].filter(Boolean).join(' '),caption:undefined}))
    setActive(0)
    const unchanged=[chosen+punctuation,rest].filter(Boolean).join(' ')===scenes[0].narration.trim()
    setNotice(unchanged?`Opening B is already the first line of scene 1: “${chosen}”.`:
      `Opening B is now the first line of scene 1: “${chosen}”. Choose Save & render to use it in the video.`)

  }
  return <div className="stack">
    <div className="toolbar"><Link to="/library" className="text-link">← Back to library</Link>
      <Badge tone={stateTone(p.stage)}>{p.stage}</Badge>{p.approved && <Badge tone="green">Approved</Badge>}
      {p.upload?.youtube_id && <a className="text-link push" href={`https://studio.youtube.com/video/${p.upload.youtube_id}/edit`} target="_blank" rel="noreferrer">YouTube Studio <ExternalLink size={14}/></a>}</div>
    {issue && ['Failed','Rejected','Upload issue'].includes(p.stage) && <div className="inline-error">
      <strong>{issue.kind==='upload' ? 'Upload needs attention' : 'Draft needs attention'}</strong><p>{issue.error}</p>
      <a className="text-link" href="#review">Read the quality review</a>
    </div>}
    <div className="editor-grid">
      <Section title="Preview" icon={CirclePlay}><div className="padded stack">
        {file ? <video ref={video} className="video-preview" key={p.version} controls playsInline preload="metadata" src={`${file}?v=${p.version}`} poster={p.files['poster.png'] ? `${p.files['poster.png']}?v=${p.version}` : undefined}
          onTimeUpdate={e=>setPlayhead(e.currentTarget.currentTime)}/> :
          <Empty icon={Video} title="No finished render">Production and quality review must finish before preview.</Empty>}
        {file && p.duration && <div className="rendered-timeline">
          <label>Rendered timeline <input type="range" min="0" max={p.duration} step=".1" value={Math.min(playhead,p.duration)}
            onChange={e=>seek(+e.target.value)} aria-valuetext={timedLabel(playhead)}/></label>
          <div className="timeline-time"><span>{timedLabel(playhead)}</span><span>{timedLabel(p.duration)}</span></div>
          <div className="timeline-scenes">{(detail.timeline || []).map(t=><button key={t.id}
            style={{flexGrow:t.end-t.start}} className={cx('scene-marker',playhead>=t.start&&playhead<t.end&&'active')}
            aria-label={`Scene ${t.id} ${t.label}`} onClick={()=>seek(t.start)}>{t.id}</button>)}</div>
        </div>}
        {file && <><a className="button primary" href={file + '?download=true'}><ArrowDownToLine size={16}/> Download MP4</a>
          <div className="exports">{Object.entries(p.files).filter(([name]) => !['short.mp4','diagram-0.png','poster.png'].includes(name))
            .map(([name,url])=><a className="file-link" href={url+'?download=true'} key={name}>{name} <ArrowDownToLine size={13}/></a>)}</div></>}
      </div></Section>
      <div className="stack">
        <Section title="Scenes" icon={Clapperboard}><div className="padded stack">
          {notice && <p className="muted" role="status" id="opening-notice">{notice}</p>}
          {!!scenes.length && <div className="scene-tabs">{scenes.map((s,i) => <button className={cx('scene-tab',i===active && 'scene-active')} onClick={() => selectScene(i)} key={i}>{i+1} · {s.label}</button>)}</div>}
          {scene ? <>
            <div className="button-row"><button className="button secondary small" disabled={!active} onClick={() => move(-1)}><ArrowUp size={15}/> Move earlier</button>
              <button className="button secondary small" disabled={active+1===scenes.length} onClick={() => move(1)}><ArrowDown size={15}/> Move later</button></div>
            <div className="form-grid"><label>Scene label<input value={scene.label} maxLength={65} onChange={e => change({label:e.target.value})}/></label>
              <label>Visual direction<input value={scene.visual} maxLength={220} placeholder="Describe the actual subject, framing and camera move" onChange={e => change({visual:e.target.value})}/></label></div>
            <div className="form-grid"><label>Shot type<select value={shotType} onChange={e=>changeShotType(e.target.value as ShotType)}>
              <option value="photo">Photo</option><option value="video">Video</option></select></label>
              <label>Shot intent<input value={scene.shot_intent || ''} maxLength={140} placeholder="What should this shot show?" onChange={e=>change({shot_intent:e.target.value})}/></label></div>
            <label>Photo / video search words<input value={scene.search_query || ''} maxLength={180} placeholder="Specific person, place, object or scene detail" onChange={e => change({search_query:e.target.value})}/></label>
            <label>Scene asset<select value={scene.asset_id || ''} onChange={e => change({asset_id:e.target.value ? Number(e.target.value) : undefined})}>
              <option value="">Automatic licensed {shotType} search</option>{assets.filter(a=>a.approved && a.kind===(shotType==='video'?'video':'image')).map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
            {!!scene.asset_id && <div className="form-grid triple"><label>Trim start (seconds)<input type="number" min="0" step=".1" value={scene.trim_start || 0} onChange={e => change({trim_start:+e.target.value})}/></label>
              <label>Trim end (seconds)<input type="number" min=".1" step=".1" value={scene.trim_end || ''} onChange={e => change({trim_end:e.target.value ? +e.target.value : undefined})}/></label>
              <label>Horizontal focal point<input type="range" min="0" max="1" step=".01" value={scene.crop ?? .5} onChange={e=>change({crop:+e.target.value})}/></label></div>}
            <label>Narration<textarea rows={3} value={scene.narration} onChange={e=>change({narration:e.target.value})}/></label>
            <label>Caption override<textarea rows={2} placeholder="Generated from narration" value={scene.caption || ''} onChange={e=>change({caption:e.target.value || undefined})}/></label>
          </> : <p className="muted">Scenes become available after scripting.</p>}
        </div></Section>
        <Section title="Metadata & audio" icon={AudioLines}><div className="padded stack">
          <label>Title<input maxLength={100} value={title} onChange={e=>setTitle(e.target.value)}/></label>
          <label>Description<textarea rows={4} value={description} onChange={e=>setDescription(e.target.value)}/></label>
          <div className="form-grid"><label>Voice<select value={voice} onChange={e=>setVoice(e.target.value)}><option value="">Studio default</option>{settings?.voices.map(v=><option key={v}>{v}</option>)}</select></label>
            <label>Background audio<select value={music} onChange={e=>setMusic(e.target.value)}><option value="">Disabled</option>{assets.filter(a=>a.kind==='audio' && a.approved).map(a=><option key={a.id} value={a.id}>{a.name}</option>)}</select></label></div>
          <label className="checkbox"><input type="checkbox" checked={made} onChange={e=>setMade(e.target.checked)}/> Designate made for kids</label>
          <label className="checkbox"><input type="checkbox" checked={synthetic} onChange={e=>setSynthetic(e.target.checked)}/> Disclose realistic altered or synthetic content</label>
          {saveStatus && <p role="status" className="muted">{saveStatus}</p>}
          <div className="button-row">
            {pending && <button className="button ghost" disabled={busy || hasActiveJob || !!p.upload} onClick={()=>void run(discard,'Draft discarded.')}>Discard draft</button>}
            <button className="button secondary" disabled={busy || hasActiveJob || !!p.upload || !scenes.length} onClick={()=>void run(save,'Edits saved. Render the updated project to run quality checks.')}>Save edits</button>
            <button className="button primary" disabled={busy || hasActiveJob || !!p.upload || !scenes.length} onClick={()=>void run(saveAndRender,'Render queued with updated scenes, voice, and captions.')}><Play size={15}/> Save & render</button>
            <button className="button secondary" disabled={busy || hasActiveJob || !!p.upload} onClick={()=>void action('render',{regenerate:true,voice:voice || undefined},'Script regeneration queued.')}><Sparkles size={15}/> Regenerate script</button>
          </div>
        </div></Section>
      </div>
    </div>
    {detail.report?.engagement_review && <Section title="Opening & pacing" icon={Play}>
      <div className="padded stack">
        <div className="engagement-review">
          <div><small>First spoken line</small><strong>{detail.report.engagement_review.hook}</strong></div>
          <div><small>Engagement score</small><strong>{detail.report.engagement_review.engagement_score ?? detail.report.engagement_score ?? '—'}/100</strong></div>
          <div><small>Hook finishes</small><strong>{detail.report.engagement_review.hook_finish.toFixed(2)}s</strong></div>
          <div><small>First scene change</small><strong>{detail.report.engagement_review.first_cut.toFixed(2)}s</strong></div>
          {detail.report.engagement_review.max_scene != null && <div><small>Slowest scene</small><strong>{detail.report.engagement_review.max_scene.toFixed(2)}s</strong></div>}
          {detail.report.engagement_review.scene_count != null && <div><small>Scene count</small><strong>{detail.report.engagement_review.scene_count}</strong></div>}
        </div>
        {detail.report.engagement_review.warnings.map(warning => <p key={warning} className="muted">{warning}</p>)}
      </div>
    </Section>}
    {!!scenes.length && <Section title="Compare two openings" icon={Clapperboard}><div className="padded stack">
      <label>Alternative first line<input value={alternative} onChange={e=>setAlternative(e.target.value)} maxLength={95}
        placeholder="Try a different question or observation"/></label>
      <p className="muted">Each preview is a short test clip of the first shot. A preview never goes into the final video. Preview B swaps in the alternative first line. <b>Use opening B in draft</b> copies that first line into scene 1, and <b>Save &amp; render</b> builds the full video with it.</p>
      {!!comparisonResult?.alternative?.trim() && !!alternative.trim() && comparisonResult.alternative.trim()!==alternative.trim() && <p className="muted">Preview B used “{comparisonResult.alternative.trim()}”. Render the previews again to test the new line.</p>}
      <div className="button-row"><button className="button secondary" disabled={busy || hasActiveJob || !!p.upload || alternative.trim().length<3} onClick={()=>void compare()}>
        <Play size={15}/> Render opening previews</button>
        {comparison && <Badge tone={stateTone(comparison.state)}>{comparison.state}</Badge>}</div>
      {comparison?.state==='failed' && <div className="inline-error" role="alert">{comparison.error}</div>}
      {comparisonResult && comparisonResult.opening?.asset_id!==scenes[0]?.asset_id && <p className="muted">These previews used an older scene asset. Render the previews again to match the current photo or clip.</p>}
      {comparisonResult && <><div className="preview-pair">{comparisonResult.previews?.map(preview=><div key={preview.name}>
        <h3>{preview.name === 'A' ? 'A · Original' : 'B · Alternative'}</h3>
        <video className="video-preview" src={preview.url} controls playsInline preload="metadata" aria-label={`Opening ${preview.name}`}/>
        <small className="muted">{preview.duration.toFixed(1)} seconds</small>
      </div>)}</div>
        <div><button className="button secondary" disabled={busy || hasActiveJob || !!p.upload} onClick={useAlternative}>Use opening B in draft</button></div></>}
    </div></Section>}
    <div className="overview-main" id="review">
      <Section title="Quality review" icon={ShieldCheck}><div className="padded stack">
        {detail.report ? <><div className="button-row"><span className="score">{detail.report.score}</span>{detail.report.engagement_score != null && <Badge tone={detail.report.engagement_score >= 85 ? 'green' : 'neutral'}>Engagement {detail.report.engagement_score}</Badge>}{detail.report.technical_score != null && <Badge tone="neutral">Technical {detail.report.technical_score}</Badge>}<Badge tone={detail.report.passed ? 'green' : 'red'}>{detail.report.passed ? 'Passed' : 'Failed'}</Badge></div>
          <div className="check-list">{Object.entries(detail.report.checks).filter(([,v])=>typeof v==='boolean').map(([name,value])=>
            <div key={name}>{value ? <Check size={16}/> : <X size={16}/>}<span>{name}</span></div>)}</div>
          {detail.report.issues?.map((match,index)=><div className="evidence-match" key={index}>
            {match.scene && <button className="text-button" onClick={()=>selectScene(match.scene! - 1)}>Open scene {match.scene}</button>}
            {match.sentence && <p>{match.sentence}</p>}
            {match.matched_text && <small>Matched wording · {match.matched_text}</small>}
            {match.source_url && <a className="text-link" href={match.source_url} target="_blank" rel="noreferrer">{match.source_title || 'Open source'} <ExternalLink size={13}/></a>}
          </div>)}
          {detail.report.warnings?.map(w=><p className="muted" key={w}>{w}</p>)}{detail.report.failures?.map(w=><p className="inline-error" key={w}>{w}</p>)}</> :
          <p className="muted">There is no quality report for this project yet.</p>}
      </div></Section>
      <Section title="Publishing & performance" icon={UploadIcon}><div className="padded stack">
        <div className="setup-checklist">
          <div><span>Publication status</span><Badge tone={stateTone(p.upload?.stage || p.stage)}>{p.upload?.stage || modeLabel(settings?.preferences.mode)}</Badge></div>
          <div><span>Scheduled time</span><strong>{dateLabel(p.upload?.publish_at || projectJobs.find(j=>j.kind==='upload'&&['queued','paused','running'].includes(j.state))?.publish_at)}</strong></div>
          <div><span>Published at</span><strong>{dateLabel(detail.performance?.current?.published_at as string | undefined)}</strong></div>
        </div>
        <ShortPerformance project={detail}/>
        {p.upload?.youtube_id && <Link to="/analytics" className="text-link">Compare uploads in Analytics <ArrowUpRight size={14}/></Link>}
        <div className="button-row"><button className="button secondary" disabled={busy || pending || p.stage!=='Ready' || p.approved || !!p.upload} onClick={()=>void action('approve',{},'Project approved.')}><Check size={15}/> Approve</button>
          <button className="button secondary" disabled={busy || !!p.upload || p.stage==='Rejected'} onClick={()=>void action('reject',{},'Project rejected.')}>Reject</button></div>
        {settings?.preferences.mode !== 'dry_run' && settings?.channel.external_id ? <>
          <label>Publication time (browser timezone)<input type="datetime-local" value={at} onChange={e=>setAt(e.target.value)}/></label>
          <label className="checkbox"><input type="checkbox" checked={authorized} onChange={e=>setAuthorized(e.target.checked)}/> Authorize {at ? 'public scheduling' : 'private upload'} for this Short</label>
          <button className="button primary" disabled={busy || pending || !p.approved || !authorized || !!at && !settings.preferences.public_enabled}
            onClick={()=>void action('upload',{authorize:true,publish_at:at ? new Date(at).toISOString() : null},'YouTube job queued.')}>
            {at ? 'Schedule on YouTube' : p.sample ? 'Start private upload test' : 'Upload privately'}</button>
        </> : <Link to="/settings" className="text-link">Manage YouTube connection <ArrowUpRight size={15}/></Link>}
      </div></Section>
    </div>
    <Section title="Research & claims" icon={Search}><div className="padded stack">
      {!p.sample && !p.upload && <form className="source-form" onSubmit={async event=>{
        event.preventDefault()
        if(await run(()=>api(`/projects/${id}/sources`,'POST',{url:sourceUrl.trim()}),'Supporting source added.')) {
          setSourceUrl(''); await reload()
        }
      }}>
        <label>Supporting source URL<input value={sourceUrl} onChange={e=>setSourceUrl(e.target.value)} type="url" required
          placeholder="https://publisher.org/article"/></label>
        <button className="button secondary" disabled={busy || hasActiveJob}>Add source</button>
      </form>}
      <div className="source-list">{[...(detail.research || []),...(detail.references || [])].map(s=><a target="_blank" rel="noreferrer" href={s.url} key={s.url}><span>{s.title}<small>{s.publisher || 'YouTube reference'}{s.published ? ` · ${s.published.slice(0,10)}`:''}</small></span><ExternalLink size={15}/></a>)}</div>
      {detail.claims?.map(c=><div key={c.claim}><b>{c.claim}</b><p className="muted">{c.status} · {c.confidence} · {c.sources.length} sources</p></div>)}
      {detail.research?.filter(source=>source.excerpt).map(source=><details className="rating-guide" key={source.url}>
        <summary>Evidence excerpt · {source.title}</summary><p>{source.excerpt}</p>
      </details>)}
      {!detail.research?.length && <p className="muted">No evidence records yet.</p>}
    </div></Section>
  </div>
}

function ShortPerformance({project}: {project:Project}) {
  const report = project.performance?.video_report as MetricRow | null | undefined
  const snapshot = project.performance?.current as {metrics?:Record<string,number>} | undefined
  const stats = snapshot?.metrics
  if (!project.upload?.youtube_id) return <p className="muted">Performance data appears after this Short is published and analytics are collected.</p>
  const raw = [
    ['Views',report?.views ?? stats?.viewCount],
    ['Avg. viewed',report?.averageViewPercentage != null ? `${Number(report.averageViewPercentage).toFixed(1)}%` : undefined],
    ['Likes',report?.likes ?? stats?.likeCount],
    ['Subscribers gained',report?.subscribersGained],
  ]
  if (raw.every(([,value])=>value===undefined)) return <p className="muted">Performance data is unavailable for this upload.</p>
  const periods = [['Near 24 hours', '24h'], ['Near 7 days', '168h']] as const
  return <div className="stack"><div className="performance-cards">{raw.map(([label,value])=><div key={label}>
    <small>{label}</small><b>{typeof value==='number' ? number(value) : (value ?? '—')}</b>
  </div>)}</div>
    {periods.some(([,key])=>project.performance?.[key]) && <div className="source-list">
      {periods.map(([label,key])=>{
        const period=project.performance?.[key] as {metrics?:Record<string,number>} | undefined
        return <div key={key}><span>{label}</span><b>{period?.metrics?.viewCount == null ? 'Unavailable' : `${number(period.metrics.viewCount)} views`}</b></div>
      })}
    </div>}
  </div>
}

function Calendar({projects, jobs, run, busy, settings}: {projects: Project[]; jobs: Job[]; run: Run; busy: boolean; settings?: Settings}) {
  const [view, setView] = useState('month')
  const [offset, setOffset] = useState(0)
  const zone = settings?.preferences.timezone || 'America/New_York'
  const calendarDate = (value: string) => new Intl.DateTimeFormat('en-CA',{timeZone:zone,year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(value))
  const today = new Date()
  const month = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth()+offset, 1))
  const weekdays = ['Sun','Mon','Tue','Wed','Thu','Fri','Sat']
  const dated = projects.filter(p=>p.upload?.publish_at)
    .sort((a,b)=>Date.parse(a.upload!.publish_at!) - Date.parse(b.upload!.publish_at!))
  const awaiting = jobs.filter(j=>j.kind==='upload'&&['queued','paused','running'].includes(j.state))
  return <div className="stack">
    <div className="toolbar"><div className="segmented">{['month','timeline'].map(v=><button key={v} className={view===v?'segment-active':''} onClick={()=>setView(v)}>{v}</button>)}</div>
      <span className="muted push">{zone}</span></div>
    {view==='month' && <Section title={new Intl.DateTimeFormat('en-US',{month:'long',year:'numeric',timeZone:'UTC'}).format(month)} icon={CalendarDays}
      action={<div className="button-row"><button className="button secondary small" onClick={()=>setOffset(offset-1)}>Previous</button><button className="button secondary small" onClick={()=>setOffset(0)}>Today</button><button className="button secondary small" onClick={()=>setOffset(offset+1)}>Next</button></div>}>
      <div className="calendar-grid">{weekdays.map(d=><b key={d}>{d}</b>)}
        {Array.from({length:42},(_,i)=>{
          const date=new Date(Date.UTC(month.getUTCFullYear(),month.getUTCMonth(),i-month.getUTCDay()+1))
          const key=date.toISOString().slice(0,10)
          return <div key={key} className={cx('calendar-day', date.getUTCMonth()!==month.getUTCMonth() && 'outside')}>{date.getUTCDate()}
            {dated.filter(p=>p.upload?.publish_at && calendarDate(p.upload.publish_at)===key).map(p=>
              <Link to={`/library/${p.id}`} className="calendar-entry" key={p.id}>{p.title}</Link>)}</div>
        })}
      </div></Section>}
    <Section title="YouTube publication schedule" icon={CalendarDays}>{dated.length ? <div className="table-scroll"><table>
      <thead><tr><th>Short</th><th>Local publication time</th><th>Status</th><th>Action</th></tr></thead><tbody>
        {dated.map(p=><tr key={p.id}><td><Link className="table-title" to={`/library/${p.id}`}>{p.title}</Link></td><td>{p.upload?.publish_at &&
          new Intl.DateTimeFormat(undefined,{dateStyle:'medium',timeStyle:'short',timeZone:zone}).format(new Date(p.upload.publish_at))}</td>
          <td><Badge tone={stateTone(p.stage)}>{p.stage}</Badge></td><td><div className="button-row">
            <Link to={`/library/${p.id}`} className="button secondary small">Open publishing</Link>
            <button className="button secondary small" disabled={busy||p.stage!=='Scheduled'} onClick={()=>void run(
              ()=>api(`/projects/${p.id}/unschedule`,'POST',{}),'YouTube schedule removal queued.')}>Remove schedule</button></div></td></tr>)}</tbody>
    </table></div> : <Empty icon={CalendarDays} title="No scheduled publications"
      action={settings?.preferences.mode==='dry_run' ? <Link to="/settings" className="button secondary">Configure publishing</Link> : undefined}>
      {settings?.preferences.mode==='dry_run' ? 'The studio is in Dry Run. Finished Shorts stay local.' : 'YouTube-confirmed publication times will appear here.'}</Empty>}</Section>
    <Section title="Pending upload jobs" icon={Clock3}><JobTable jobs={awaiting} {...{projects,run,busy}}/></Section>
  </div>
}

function Bars({rows, metric, label}: {rows: MetricRow[]; metric: string; label: string}) {
  if (!rows.some(r => typeof r[metric] === 'number')) return <Empty icon={BarChart3} title="No report data available"/>
  const max = Math.max(...rows.map(r=>Number(r[metric] || 0)),1)
  return <div className="chart" role="img" aria-label={label}>
    <div className="chart-plot">{rows.map((row,i)=><div key={i} title={`${row.day || row.label || row.country || row.video || i+1} · ${row[metric] ?? 'unavailable'}`}
      style={{height:`${Math.max(2,Number(row[metric] || 0)/max*100)}%`}}/>)}</div>
    <div className="chart-labels"><span>{rows[0]?.day || rows[0]?.label}</span><span>{label}</span><span>{rows.at(-1)?.day || rows.at(-1)?.label}</span></div>
  </div>
}

function AnalyticsPage({metrics, settings, projects, run, busy}: {metrics: Analytics; settings?: Settings; projects:Project[]; run: Run; busy: boolean}) {
  const data = metrics.series
  const current = Object.entries(data).filter(([key])=>key.startsWith('current:')).map(([,v])=>v)
  const projectFor = (videoId: string | number | undefined) => projects.find(p=>p.upload?.youtube_id===videoId)
  const reported = new Set((data.videos?.rows || []).map(row=>row.video))
  const snapshots = Object.entries(data).filter(([key])=>key.startsWith('24h:')).map(([,v])=>v)
  const groups = (key: 'hook'|'category'|'style') => Object.entries(snapshots.reduce<Record<string, number[]>>((out,s)=>{
    const views=s.metrics?.engagedViews ?? s.metrics?.viewCount
    if (s[key] && s.age_hours && views !== undefined) (out[s[key]] ??= []).push(views/s.age_hours)
    return out
  },{})).filter(([, values])=>values.length>=4).map(([label, v])=>({label,views_per_hour:Math.round(v.reduce((a,b)=>a+b,0)/v.length)}))
  const timeGroups: Record<string, number[]> = {}
  for (const row of snapshots) {
    if (!row.published_at || !row.age_hours || row.metrics?.viewCount === undefined) continue
    const label = new Intl.DateTimeFormat('en-US',{hour:'numeric',timeZone:settings?.preferences.timezone || 'America/New_York'}).format(new Date(row.published_at))
    ;(timeGroups[label] ??= []).push(row.metrics.viewCount / row.age_hours)
  }
  return <div className="stack">
    <div className="toolbar"><Badge tone={settings?.channel.external_id ? 'green':'neutral'}>{settings?.channel.title || 'Channel disconnected'}</Badge>
      <button className="button secondary push" disabled={busy||!settings?.channel.external_id} onClick={()=>void run(()=>api('/tasks/analytics','POST',{}),'Analytics collection queued.')}><RefreshCw size={15}/> Refresh analytics</button></div>
    {!settings?.channel.external_id && <div className="panel"><Empty icon={BarChart3} title="Connect your YouTube channel" action={<Link to="/settings" className="button primary">Open Settings <ArrowUpRight size={15}/></Link>}>Channel-owned metrics will appear once YouTube returns report data.</Empty></div>}
    {settings?.channel.external_id && <>
      <div className="overview-main">
        {[['Daily views','daily','views'],['Engaged views','engagement','engagedViews'],['Subscribers gained','daily','subscribersGained'],
          ['Estimated revenue','revenue','estimatedRevenue']].map(([label,key,metric])=><Section key={label} title={label} icon={BarChart3}>
          <Bars rows={data[key]?.rows || []} metric={metric} label={label}/>{data.availability?.unavailable?.[key] &&
            <p className="padded muted">{data.availability.unavailable[key]}</p>}</Section>)}
        <Section title="Content categories" icon={BarChart3}><Bars rows={groups('category')} metric="views_per_hour" label="Average views/hour near 24h"/></Section>
        <Section title="Hooks" icon={BarChart3}><Bars rows={groups('hook')} metric="views_per_hour" label="Average views/hour near 24h"/></Section>
        <Section title="Visual formats" icon={Clapperboard}><Bars rows={groups('style')} metric="views_per_hour" label="Engaged views/hour near 24h · group needs four Shorts"/></Section>
        <Section title="Publication time" icon={Clock3}><Bars rows={Object.entries(timeGroups).map(([label,v])=>({label,views_per_hour: Math.round(v.reduce((a,b)=>a+b,0)/v.length)}))} metric="views_per_hour" label="Average views/hour near 24h"/></Section>
        <Section title="Duration vs. performance" icon={Activity}><Bars rows={snapshots.filter(s=>s.duration && s.age_hours && s.metrics?.viewCount!==undefined).sort((a,b)=>Number(a.duration)-Number(b.duration))
          .map(s=>({label:`${s.duration?.toFixed(0)}s`,views_per_hour:Math.round(Number(s.metrics?.viewCount)/Number(s.age_hours))}))} metric="views_per_hour" label="Views/hour near 24h"/></Section>
      </div>
      <Section title="Audience geography" icon={Radio}><div className="padded source-list">{data.countries?.rows?.length ? data.countries.rows.map(r=><div key={r.country}><span>{r.country}</span><b>{number(Number(r.views))} views</b></div>) : <p className="muted">Unavailable</p>}</div></Section>
      <Section title="Video performance" icon={Film}>{current.length || data.videos?.rows?.length ? <div className="table-scroll"><table><thead>
        <tr><th>Video</th><th>Views</th><th>Engaged views</th><th>Average viewed</th><th>Subs gained</th><th>Subs / 1k engaged</th><th>Likes</th><th>Shares</th><th>Duration</th></tr></thead><tbody>
        {(data.videos?.rows || []).map(r=>{
          const project=projectFor(r.video)
          return <tr key={r.video}><td>{project ? <Link className="table-title" to={`/library/${project.id}`}>{project.title}</Link> :
            <a className="table-title" href={`https://youtu.be/${r.video}`} target="_blank" rel="noreferrer">{r.video}</a>}</td>
          <td>{r.views ?? '—'}</td><td>{r.engagedViews ?? '—'}</td><td>{r.averageViewPercentage != null ? `${r.averageViewPercentage}%` : '—'}</td><td>{r.subscribersGained ?? '—'}</td><td>{Number(r.engagedViews)>0 && r.subscribersGained!=null ? (Number(r.subscribersGained)/Number(r.engagedViews)*1000).toFixed(1) : '—'}</td><td>{r.likes ?? '—'}</td>
          <td>{r.shares ?? '—'}</td><td>{project?.duration?.toFixed(1) ?? '—'}</td></tr>
        })}
        {current.filter(v=>!reported.has(v.video_id ?? '')).map((v,i)=><tr key={v.video_id || i}><td>{projectFor(v.video_id) ?
          <Link className="table-title" to={`/library/${projectFor(v.video_id)?.id}`}>{projectFor(v.video_id)?.title}</Link> : v.category}<small>{v.hook} · {v.style}</small></td><td>{v.metrics?.viewCount ?? '—'}</td><td>{v.metrics?.engagedViews ?? '—'}</td><td>{v.metrics?.averageViewPercentage != null ? `${v.metrics.averageViewPercentage}%` : '—'}</td><td>{v.metrics?.subscribersGained ?? '—'}</td><td>{Number(v.metrics?.engagedViews)>0 && v.metrics?.subscribersGained!=null ? (Number(v.metrics.subscribersGained)/Number(v.metrics.engagedViews)*1000).toFixed(1) : '—'}</td><td>{v.metrics?.likeCount ?? '—'}</td><td>{v.metrics?.shareCount ?? '—'}</td><td>{v.duration?.toFixed(1)}s</td></tr>)}</tbody></table></div> :
        <Empty title="Video metrics unavailable" icon={BarChart3}/>}</Section>
      <Section title="Performance by format & topic" icon={TrendingUp}><div className="padded source-list">{Object.keys(metrics.learning).length ?
        Object.entries(metrics.learning).map(([name,v])=><div key={name}><span>{name}</span><b>{v>0?'+':''}{v}</b></div>):
        <p className="muted">Category adjustments start after 12 comparable 24-hour observations.</p>}</div></Section>
    </>}
  </div>
}

function MediaRights({jobs, projects, run, busy}: {jobs: Job[]; projects:Project[]; run: Run; busy: boolean}) {
  const [assets, setAssets] = useState<Rights[]>([])
  const [error, setError] = useState('')
  const [show, setShow] = useState(false)
  const [selected, setSelected] = useState<Rights>()
  const [focus, setFocus] = useState('')
  const [commonsUrl, setCommonsUrl] = useState('')
  const load = useCallback(async()=>{try {setAssets(await api<Rights[]>('/media'));setError('')}catch(e){setError(asError(e))}},[])
  const jobUpdates=jobs.map(job=>`${job.id}:${job.state}`).join(',')
  useEffect(()=>{void load()},[load,jobUpdates])
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const body = new FormData(event.currentTarget)
    if (await run(()=>api('/media','POST',body),'Media rights record saved.')) {await load();setShow(false)}
  }
  const clips = jobs.filter(j=>j.kind==='clip' && j.clips?.length)
  const imported = assets.filter(a=>a.acquisition!=='generated')
  const groups = assets.filter(a=>a.acquisition==='generated').reduce<Record<string,Rights[]>>((result,asset)=>{
    const key=asset.project_id ? String(asset.project_id) : 'studio'
    ;(result[key]??=[]).push(asset)
    return result
  },{})
  const assetTable=(items:Rights[]) => <div className="table-scroll"><table><thead>
    <tr><th>Asset</th><th>License</th><th>Creator</th><th>Status</th></tr></thead><tbody>{items.map(a=>
      <tr key={a.id}><td><button className="table-title" onClick={()=>setSelected(a)}>{a.name}</button><small>{a.kind}</small></td>
        <td>{a.license}</td><td>{a.creator}</td><td><Badge tone={a.approved?'green':'red'}>{a.approved?'Verified':'Blocked'}</Badge></td></tr>)}</tbody>
  </table></div>
  return <div className="stack">
    <div className="toolbar"><span className="muted">{assets.filter(a=>a.approved).length} verified · {assets.filter(a=>!a.approved).length} blocked</span>
      <button className="button primary push" onClick={()=>setShow(!show)}><Plus size={16}/>{show?'Close import':'Import media'}</button></div>
    {error && <div className="inline-error">{error}</div>}
    {show && <Section title="Import from Wikimedia Commons" icon={ShieldCheck}><form className="padded stack" onSubmit={async e=>{
      e.preventDefault()
      if(await run(()=>api('/media/commons','POST',{url:commonsUrl}),'Commons asset rights recorded.')) {setCommonsUrl('');await load()}
    }}>
      <label>Commons File page URL<input type="url" value={commonsUrl} required placeholder="https://commons.wikimedia.org/wiki/File:…" onChange={e=>setCommonsUrl(e.target.value)}/></label>
      <div><button className="button secondary" disabled={busy}>Check license & import</button></div>
    </form></Section>}
    {show && <Section title="Add licensed media" icon={ShieldCheck}><form className="padded stack" onSubmit={e=>void submit(e)}>
      <div className="form-grid"><label>Local file<input type="file" name="file" accept="image/*,video/*,audio/*" required/></label>
        <label>License type<select name="license_name">{['User-owned','Original','Creator-authorized','Public domain','CC0','CC BY','CC BY-SA','Commercial stock'].map(s=><option key={s}>{s}</option>)}</select></label>
        <label>Source URL<input name="source" placeholder="https:// or local://…" required/></label><label>Creator<input name="creator" required/></label></div>
      <label>License evidence<textarea name="evidence" rows={3} required/></label>
      <label>Attribution<input name="attribution"/></label>
      <div className="button-row"><label className="checkbox"><input type="checkbox" name="commercial" value="true"/> Commercial use</label>
        <label className="checkbox"><input type="checkbox" name="modifications" value="true"/> Modifications permitted</label>
        <label className="checkbox"><input type="checkbox" name="approved" value="true"/> I verified these asset terms</label></div>
      <div><button className="button primary" disabled={busy}>Import asset</button></div></form></Section>}
    <Section title="Imported media" icon={ShieldCheck}>{imported.length ? assetTable(imported) :
      <Empty icon={ShieldCheck} title="No imported media">Files and Commons images you import appear here.</Empty>}</Section>
    <Section title="Generated assets by project" icon={Film}>
      {Object.entries(groups).length ? Object.entries(groups).map(([key,items])=>{
        const project=projects.find(p=>String(p.id)===key)
        return <details className="asset-group" key={key}>
          <summary><strong>{project?.title || (key==='studio'?'Studio assets':`Project #${key}`)}</strong>
            <span className="muted">{items.length} {items.length===1?'asset':'assets'}</span></summary>
          {project && <Link className="text-link asset-project" to={`/library/${project.id}`}>Open project <ArrowUpRight size={14}/></Link>}
          {assetTable(items)}
        </details>
      }) : <Empty icon={Film} title="No generated assets">Approved photo and video assets used in renders appear here.</Empty>}
    </Section>
    {selected && <Section title={selected.name} action={<button className="icon-button" aria-label="Close asset" onClick={()=>setSelected(undefined)}><X size={18}/></button>}>
      <div className="padded stack"><p>{selected.evidence}</p><p className="muted">{selected.attribution || 'No attribution recorded'} · Verified {dateLabel(selected.verified_at)}</p>
        <code className="hash">{selected.checksum}</code>
        {selected.source_url.startsWith('https://') && <a className="text-link" href={selected.source_url} target="_blank" rel="noreferrer">View source <ExternalLink size={15}/></a>}
        {selected.acquisition==='operator import' && <form className="stack" key={selected.id} onSubmit={async e=>{
          e.preventDefault()
          const form=new FormData(e.currentTarget)
          const body={evidence:form.get('evidence'),attribution:form.get('attribution'),
            commercial:form.has('commercial'),modifications:form.has('modifications'),approved:form.has('approved')}
          let updated: Rights | undefined
          if (await run(async()=>{updated=await api<Rights>(`/media/${selected.id}/rights`,'PUT',body)},'Rights review recorded.')) {
            setSelected(updated);await load()
          }
        }}><label>Updated evidence<textarea name="evidence" rows={2} defaultValue={selected.evidence} required/></label>
          <label>Attribution<input name="attribution" defaultValue={selected.attribution}/></label>
          <div className="button-row">
            <label className="checkbox"><input name="commercial" type="checkbox" defaultChecked={selected.commercial}/>Commercial use</label>
            <label className="checkbox"><input name="modifications" type="checkbox" defaultChecked={selected.modifications}/>Modifications permitted</label>
            <label className="checkbox"><input name="approved" type="checkbox" defaultChecked={selected.approved}/>Verified</label>
            <button className="button secondary" disabled={busy}>Save rights review</button>
          </div></form>}
        {selected.approved && selected.kind==='video' && <div className="toolbar"><input placeholder="Optional clip topic or keyword" aria-label="Clip focus" value={focus} onChange={e=>setFocus(e.target.value)}/>
          <button className="button secondary" disabled={busy} onClick={()=>void run(()=>api(`/media/${selected.id}/clip`,'POST',{focus}),'Clip analysis queued.')}>Analyze clips</button></div>}
      </div></Section>}
    {!!clips.length && <Section title="Candidate clips" icon={Clapperboard}><div className="padded library-grid">
      {clips.flatMap(j=>j.clips?.map(c=><div key={c.url}><video className="video-preview" controls src={c.url} preload="metadata"/><p>{c.text}</p><small>{c.score} · {c.start.toFixed(1)}–{c.end.toFixed(1)} seconds</small></div>))}
    </div></Section>}
  </div>
}

function Logs({jobs}: {jobs: Job[]}) {
  const [events, setEvents] = useState<Event[]>([])
  const [query, setQuery] = useState('')
  const [severity, setSeverity] = useState('')
  const [error, setError] = useState('')
  useEffect(()=>{
    let active=true
    const fetchLogs=()=>void api<Event[]>(`/logs?${new URLSearchParams({q:query,severity})}`).then(rows=>{if(active){setEvents(rows);setError('')}})
      .catch(e=>{if(active)setError(asError(e))})
    fetchLogs()
    const t=setInterval(fetchLogs,5000)
    return ()=>{active=false;clearInterval(t)}
  },[query,severity])
  return <div className="stack"><div className="toolbar">
    <label className="filter-search"><Search size={16}/><input placeholder="Search log messages…" aria-label="Search log messages" value={query} onChange={e=>setQuery(e.target.value)}/></label>
    <select aria-label="Filter severity" value={severity} onChange={e=>setSeverity(e.target.value)}><option value="">All severities</option><option>info</option><option>warning</option><option>error</option></select></div>
    {error && <div className="inline-error" role="alert">{error}</div>}
    <Section title="Audit log" icon={SquareTerminal}>{events.length ? <div className="table-scroll"><table><thead><tr><th>Time</th><th>Severity</th><th>Event</th><th>Project</th></tr></thead>
      <tbody>{events.map(e=><tr key={e.id}><td>{dateLabel(e.created)}</td><td><Badge tone={stateTone(e.severity)}>{e.severity}</Badge></td>
        <td>{e.message}</td><td>{e.project_id ? <Link className="text-link" to={`/library/${e.project_id}`}>#{e.project_id}</Link>:'—'}</td></tr>)}</tbody></table></div> :
      <Empty icon={SquareTerminal} title="No matching events"/>}</Section>
    {!!jobs.filter(j=>j.error).length && <Section title="Job issues" icon={Activity}><div className="source-list padded">{jobs.filter(j=>j.error).map(j=><div key={j.id}><span>{j.kind} #{j.id}<small>{j.error}</small></span><Badge tone={stateTone(j.state)}>{j.state}</Badge></div>)}</div></Section>}
  </div>
}

function SettingsPage({settings, run, busy}: {settings: Settings; run: Run; busy: boolean}) {
  const [prefs,setPrefs]=useState(settings.preferences)
  const [authorize,setAuthorize]=useState(false)
  const [monetary,setMonetary]=useState(false)
  const [slots,setSlots]=useState(settings.preferences.slots.map(s=>s.slice(0,5)).join(', '))
  const [regions,setRegions]=useState(settings.preferences.regions.join(', '))
  const [feeds,setFeeds]=useState(settings.preferences.extra_feeds.join('\n'))
  const [pronunciations,setPronunciations]=useState(Object.entries(settings.preferences.pronunciations || {}).map(([a,b])=>a+' = '+b).join('\n'))
  const [connection] = useState(new URLSearchParams(location.search).get('connection'))
  useEffect(()=>{setPrefs(p=>({...p,paused:settings.preferences.paused}))},[settings.preferences.paused])
  const change = <K extends keyof typeof prefs>(key: K, value: (typeof prefs)[K])=>setPrefs(p=>({...p,[key]:value}))
  const archives = prefs.media_archives || []
  const editArchive = (index: number, field: 'category' | 'name' | 'source', value: string) =>
    change('media_archives', archives.map((archive, i) => i === index ? {...archive, [field]: value} : archive))
  const save=async (event: FormEvent<HTMLFormElement>)=>{
    event.preventDefault()
    const data={...prefs,regions:regions.split(',').map(s=>s.trim().toUpperCase()).filter(Boolean),
      slots:slots.split(',').map(s=>s.trim()).filter(Boolean),extra_feeds:feeds.split('\n').map(s=>s.trim()).filter(Boolean),
      pronunciations:Object.fromEntries(pronunciations.split('\n').map(line=>line.split('=',2).map(value=>value.trim())).filter(items=>items.length===2&&items.every(Boolean)))}
    if(await run(()=>api('/settings','PUT',{preferences:data,authorize_public:authorize}),'Settings saved.')) setAuthorize(false)
  }
  return <form className="stack" onSubmit={e=>void save(e)}>
    <Section title="YouTube connection" icon={Video}><div className="padded stack">
      {connection && <p role="status">{connection}</p>}
      <Badge tone={settings.channel.external_id?'green':'neutral'}>{settings.channel.title || 'YouTube disconnected'}</Badge>
      <p className="muted">{settings.oauth_client_configured?'Desktop OAuth client configured.':'Set GOOGLE_OAUTH_CLIENT_PATH in .env and restart the studio.'} {settings.youtube_key_configured?'Data API key configured.':'A Data API key adds YouTube discovery.'}</p>
      <p className="muted">Media provider keys and status are managed in the section below. YouTube search is used for reference links only.</p>
      {settings.channel.external_id && <p>Channel ID <code>{settings.channel.external_id}</code></p>}
      <label className="checkbox"><input type="checkbox" checked={monetary} onChange={e=>setMonetary(e.target.checked)}/> Request estimated revenue access</label>
      <div><button type="button" className="button secondary" disabled={busy || !settings.oauth_client_configured} onClick={()=>void run(async()=>{
        const result=await api<{url:string}>('/youtube/connect','POST',{monetary});window.location.assign(result.url)
      })}> {settings.channel.external_id?'Reconnect YouTube':'Connect YouTube'} <ExternalLink size={15}/></button></div>
    </div></Section>
    <Section title="Free photo & video sources" icon={Film}><div className="padded stack">
      <p className="muted">Add keys to the local project <code>.env</code> file and restart the studio. Keys stay server-side and are never sent to the browser. The existing <code>OPTIONAL_STOCK_MEDIA_API_KEY</code> remains supported as a Pexels alias.</p>
      <div className="source-list">
        {([
          ['commons','Wikimedia Commons','Keyless image search · CC0/CC BY files with clear attribution are imported'],
          ['pexels','Pexels','Free photos and clips · set PEXELS_API_KEY'],
          ['pixabay','Pixabay','Free photos and clips · set PIXABAY_API_KEY'],
          ['openverse','Openverse','Keyless image search across open collections'],
        ] as const).map(([id,name,description])=>{
          const provider=settings.media_providers?.[id]
          const on=prefs.media_providers?.[id] ?? true
          return <div key={id}><span><b>{name}</b><small>{description}</small>{provider?.last_error && <small role="status">{provider.last_error}</small>}
            {provider?.remaining && <small>{provider.remaining} API requests remaining</small>}
            <label className="checkbox"><input type="checkbox" checked={on} disabled={!provider?.configured && id!=='commons' && id!=='openverse'}
              onChange={e=>change('media_providers',{...(prefs.media_providers||{}),[id]:e.target.checked})}/> Use in scene searches</label></span>
            <Badge tone={provider?.configured&&on?'green':'neutral'}>{!on?'Off':provider?.key_required===false?'Available':provider?.configured?'Connected':'Key needed'}</Badge></div>
        })}
      </div>
      <p className="muted"><a href="https://www.pexels.com/api/" target="_blank" rel="noreferrer">Get a Pexels API key <ExternalLink size={13}/></a> · <a href="https://pixabay.com/api/docs/" target="_blank" rel="noreferrer">Pixabay API and key <ExternalLink size={13}/></a> · Pixabay search responses are cached for 24 hours.</p>
      <p className="muted">Independent integration made with <a href="https://openverse.org/" target="_blank" rel="noreferrer">Openverse <ExternalLink size={13}/></a>.</p>
      <p className="muted">Results are matched to each scene, validated, and recorded with source, creator, license evidence, and attribution. If no eligible photo or video is found, rendering stops and reports what media is missing.</p>
      <p className="muted">{settings.scene_check?.detail || 'Scene media is checked against each scene with a local vision model when one is installed.'}</p>
    </div></Section>
    <Section title="Archives by genre" icon={Film}><div className="padded stack">
      <p className="muted">Add an Openverse collection ID or the HTTPS URL of a public JSON media catalog. The studio searches each archive only for its assigned genre.</p>
      {archives.map((archive, index)=><div className="stack" key={index}>
        <div className="form-grid triple">
          <label>Genre<select value={archive.category} onChange={e=>editArchive(index,'category',e.target.value)}>{settings.categories.map(category=><option key={category}>{category}</option>)}</select></label>
          <label>Archive name<input required maxLength={80} value={archive.name} onChange={e=>editArchive(index,'name',e.target.value)}/></label>
          <label>Collection ID or catalog URL<input required maxLength={1000} value={archive.source} onChange={e=>editArchive(index,'source',e.target.value)}/></label>
        </div>
        <div><button type="button" className="button secondary small" aria-label={"Remove " + (archive.name || "archive " + (index + 1))}
          onClick={()=>change('media_archives',archives.filter((_,i)=>i!==index))}>Remove archive</button></div>
      </div>)}
      <div><button type="button" className="button secondary" disabled={archives.length>=30 || !settings.categories.length}
        onClick={()=>change('media_archives',[...archives,{category:prefs.categories[0] || settings.categories[0],name:'',source:''}])}>Add archive</button></div>
    </div></Section>
    <div className="overview-main">
      <Section title="Channel strategy" icon={TrendingUp}><div className="padded stack">
        <div className="form-grid"><label>Workspace name<input value={prefs.channel_name} onChange={e=>change('channel_name',e.target.value)} required/></label>
          <label>Audience regions<input value={regions} onChange={e=>setRegions(e.target.value)} required/></label></div>
        <label>Content categories</label><div className="category-grid">{settings.categories.map(c=><label className="checkbox" key={c}><input type="checkbox"
          checked={prefs.categories.includes(c)} onChange={e=>change('categories',e.target.checked?[...prefs.categories,c]:prefs.categories.filter(x=>x!==c))}/>{c}</label>)}</div>
        <label>Additional RSS feed URLs<textarea rows={3} placeholder="One HTTPS feed URL per line" value={feeds} onChange={e=>setFeeds(e.target.value)}/></label>
      </div></Section>
      <Section title="Publishing & schedule" icon={CalendarDays}><div className="padded stack">
        <div className="form-grid"><label>Publishing mode<select value={prefs.mode} onChange={e=>change('mode',e.target.value)}>
          <option value="dry_run">Dry run</option><option value="review">Review</option><option value="autopilot" disabled={!settings.public_project_verified}>Autopilot</option></select></label>
          <label>Audience timezone<input value={prefs.timezone} onChange={e=>change('timezone',e.target.value)}/></label>
          <label>Daily limit<input type="number" min="1" max="5" value={prefs.daily_limit} onChange={e=>change('daily_limit',+e.target.value)}/></label>
          <label>Buffer size<input type="number" min="0" max="30" value={prefs.buffer} onChange={e=>change('buffer',+e.target.value)}/></label>
          <label>Production time<input type="time" value={prefs.production_time} onChange={e=>change('production_time',e.target.value)}/></label>
          <label>Publishing slots<input value={slots} onChange={e=>setSlots(e.target.value)} placeholder="08:00, 11:00, 14:00"/></label></div>
        <label className="checkbox"><input type="checkbox" checked={prefs.recurring} onChange={e=>change('recurring',e.target.checked)}/> Enable recurring local production</label>
        <label className="checkbox"><input type="checkbox" checked={prefs.public_enabled} disabled={!settings.public_project_verified || !settings.channel.external_id}
          onChange={e=>{change('public_enabled',e.target.checked);setAuthorize(e.target.checked)}}/> I authorize automatic public scheduling for this channel</label>
        {!settings.public_project_verified && <p className="muted">Public scheduling requires an audited YouTube API project.</p>}
      </div></Section>
      <Section title="Creative defaults" icon={Sparkles}><div className="padded stack">
        <div className="form-grid"><label>Model provider<select value={prefs.model_provider} onChange={e=>change('model_provider',e.target.value)}><option value="ollama">Ollama · local</option><option value="openai">OpenAI · optional paid</option></select></label>
          <label>Ollama model<input value={prefs.model} onChange={e=>change('model',e.target.value)}/></label>
          <label>Voice provider<select value={prefs.voice_provider} onChange={e=>change('voice_provider',e.target.value)}><option value="kokoro">Kokoro</option><option value="say">macOS preview</option></select></label>
          <label>Voice<select value={prefs.voice} onChange={e=>change('voice',e.target.value)}>{settings.voices.map(v=><option key={v}>{v}</option>)}</select></label>
          <label>Editing style<select value={prefs.style} onChange={e=>change('style',e.target.value)}>{settings.styles.map(v=><option key={v}>{v}</option>)}</select></label>
          <label>Voice speed<input type="number" step=".05" min=".8" max="1.25" value={prefs.speed} onChange={e=>change('speed',+e.target.value)}/></label></div>
        <p className="muted">Each scene searches for licensed photos or video that match its subject. A render stops when a scene has no approved media; connect a stock provider or import cleared media.</p>
        <div className="form-grid">
          <label>Caption font<select value={prefs.caption_font || 'Arial'} onChange={e=>change('caption_font',e.target.value)}>
            {['Arial','Helvetica','DejaVu Sans'].map(f=><option key={f}>{f}</option>)}</select></label>
          <label>Caption size<input type="number" min="40" max="64" value={prefs.caption_size || 58} onChange={e=>change('caption_size',+e.target.value)}/></label>
          <label className="checkbox"><input type="checkbox" checked={Boolean(prefs.caption_box)} onChange={e=>change('caption_box',e.target.checked)}/> Caption background box</label>
          <label className="checkbox"><input type="checkbox" checked={prefs.caption_highlight ?? true} onChange={e=>change('caption_highlight',e.target.checked)}/> Caption keyword emphasis</label>
          <label className="checkbox"><input type="checkbox" checked={prefs.hook_overlay ?? true} onChange={e=>change('hook_overlay',e.target.checked)}/> Opening hook overlay (0–2.4s)</label>
          <label className="checkbox"><input type="checkbox" checked={prefs.scene_transitions ?? true} onChange={e=>change('scene_transitions',e.target.checked)}/> Smooth scene transitions</label>
        </div>
        <label>Pronunciation overrides<textarea rows={3} placeholder="Term = spoken spelling" value={pronunciations} onChange={e=>setPronunciations(e.target.value)}/></label>
      </div></Section>
      <Section title="Limits & storage" icon={Gauge}><div className="padded stack">
        <div className="form-grid"><label>Minimum quality score<input type="number" min="0" max="100" value={prefs.quality} onChange={e=>change('quality',+e.target.value)}/></label>
          <label>Storage cap (GiB)<input type="number" min=".2" step=".1" value={prefs.storage_gb} onChange={e=>change('storage_gb',+e.target.value)}/></label>
          <label>Daily budget (USD)<input type="number" min="0" step=".01" value={prefs.daily_cost} onChange={e=>change('daily_cost',+e.target.value)}/></label>
          <label>Monthly budget (USD)<input type="number" min="0" step=".01" value={prefs.monthly_cost} onChange={e=>change('monthly_cost',+e.target.value)}/></label></div>
        <p className="muted">{(settings.storage_bytes/1024**2).toFixed(0)} MiB used · Estimated paid usage today ${(settings.usage['openai-usd']||0).toFixed(4)}</p>
        <div className="source-list">{Object.entries(settings.quota).map(([k,v])=><div key={k}><span>API {k}</span><b>{settings.usage['youtube-'+k]||0} / {v}</b></div>)}</div>
        <div><button type="button" className="button secondary" disabled={busy} onClick={()=>void run(()=>api('/tasks/backup','POST',{}),'Database backup queued.')}>Back up database</button></div>
      </div></Section>
    </div>
    <Section title="Scoring weights" icon={ListFilter}><div className="padded form-grid triple">{Object.entries(prefs.weights).map(([k,v])=>
      <label key={k}>{labelFor(k)} (%)<input type="number" min="0" max="100" value={v} onChange={e=>change('weights',{...prefs.weights,[k]:+e.target.value})}/></label>)}</div></Section>
    <div className="button-row"><button className="button primary" disabled={busy}><Check size={16}/> Save settings</button></div>
  </form>
}

createRoot(document.getElementById('root')!).render(<StrictMode><App/></StrictMode>)
