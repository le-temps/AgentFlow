import { useEffect, useState } from 'react'
import { Bot, BrainCircuit, CalendarClock, FolderOpen, Keyboard, Pause, Play, Plus, Puzzle, RefreshCw, Trash2 } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { api, getAgentActivity, getRecentAgentActivity, getTasks, getWorkspaces, json, setAgentLocations, syncAgentActivity, type AgentActivity, type AgentLocation, type TaskSummary, type Workspace as WorkspaceItem } from './api'

type Schedule = { id: string; title: string; prompt: string; rrule: string; active: boolean; next_run_at: string | null; last_run_at: string | null; last_task_id: string | null }
type ProjectMonitor = { id: string; title: string; workspace_id: string; workspace_name: string; conversation_id: string; conversation_title: string; interval_minutes: number; active: boolean; next_check_at: string; last_checked_at: string | null; last_message_id: string | null; last_error: string | null }
type Tool = { name: string; description: string; effect: string }

export function NewWorkspaceDialog({ close, created }: { close: () => void; created: (workspace: WorkspaceItem) => void }) {
  const [name, setName] = useState('')
  const [path, setPath] = useState('')
  const [source, setSource] = useState<'local' | 'manual'>(window.agentflowDesktop ? 'local' : 'manual')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (!name.trim() || !path.trim()) return
    setBusy(true); setError('')
    try {
      const workspace = await api<WorkspaceItem>('/workspaces', json('POST', { name: name.trim(), path: path.trim() }))
      created(workspace)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }
  async function pickLocal() {
    if (!window.agentflowDesktop) return
    setError('')
    try {
      const choice = await window.agentflowDesktop.pickWorkspace()
      if (choice.canceled || !choice.path) return
      setPath(choice.path)
      if (!name.trim()) setName(choice.path.split(/[\\/]/).filter(Boolean).at(-1) || '新工作区')
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  return <div className="af-modal-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) close() }}>
    <form className="af-workspace-dialog" role="dialog" aria-modal="true" aria-labelledby="af-new-workspace-title" onSubmit={event => void submit(event)} onKeyDown={event => { if (event.key === 'Escape') close() }}>
      <h2 id="af-new-workspace-title">新建工作区</h2>
      <p>选择一个本机目录，Agent 将在这个目录中读取和执行文件任务。</p>
      <div className="af-workspace-source" role="group" aria-label="工作区来源"><button type="button" className={source === 'local' ? 'active' : ''} onClick={() => setSource('local')}><FolderOpen size={18} /> 本地文件夹</button><button type="button" className={source === 'manual' ? 'active' : ''} onClick={() => setSource('manual')}><Keyboard size={18} /> 手动输入路径</button></div>
      {source === 'local' && window.agentflowDesktop && <button className="af-pick-folder" type="button" onClick={() => void pickLocal()}><FolderOpen size={16} /> 选择文件夹…</button>}
      {source === 'local' && !window.agentflowDesktop && <p className="af-dialog-hint">浏览器无法读取本机文件夹的完整路径，请使用“手动输入路径”。</p>}
      <label htmlFor="af-workspace-path">本机目录路径</label>
      <input id="af-workspace-path" value={path} readOnly={source === 'local' && Boolean(window.agentflowDesktop)} onChange={event => setPath(event.target.value)} placeholder="例如 D:\\Projects\\MyApp" />
      <label htmlFor="af-workspace-name">工作区名称</label>
      <input id="af-workspace-name" maxLength={80} value={name} onChange={event => setName(event.target.value)} placeholder="输入名称" />
      {error && <div className="af-panel-error" role="alert">{error}</div>}
      <div className="af-workspace-dialog-actions"><button type="button" onClick={close}>取消</button><button type="submit" disabled={busy || !name.trim() || !path.trim()}>添加工作区</button></div>
    </form>
  </div>
}

function localDate(value: string | null) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'
}

export function AutomationsPanel({ openTask }: { openTask: (id: string) => void }) {
  const [items, setItems] = useState<Schedule[]>([])
  const [monitors, setMonitors] = useState<ProjectMonitor[]>([])
  const [workspaces, setWorkspaces] = useState<WorkspaceItem[]>([])
  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [title, setTitle] = useState('')
  const [prompt, setPrompt] = useState('')
  const [runAt, setRunAt] = useState('')
  const [repeat, setRepeat] = useState('once')
  const [monitorTitle, setMonitorTitle] = useState('项目进展')
  const [monitorWorkspace, setMonitorWorkspace] = useState('')
  const [monitorConversation, setMonitorConversation] = useState('')
  const [monitorInterval, setMonitorInterval] = useState(60)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const refresh = () => Promise.all([
    api<Schedule[]>('/schedules'), api<ProjectMonitor[]>('/project-monitors'),
    getWorkspaces(), getTasks(),
  ]).then(([nextItems, nextMonitors, nextWorkspaces, nextTasks]) => {
    setItems(nextItems); setMonitors(nextMonitors); setWorkspaces(nextWorkspaces); setTasks(nextTasks)
    setMonitorWorkspace(current => current || nextWorkspaces[0]?.id || '')
  }).catch(e => setError(String(e)))
  useEffect(() => {
    void refresh()
    const timer = window.setInterval(() => { void refresh() }, 15000)
    return () => window.clearInterval(timer)
  }, [])
  async function create() {
    if (!title.trim() || !prompt.trim() || !runAt) return
    setBusy(true); setError('')
    try {
      await api('/schedules', json('POST', { title, prompt, run_at: new Date(runAt).toISOString(), repeat }))
      setTitle(''); setPrompt(''); setRunAt(''); await refresh()
    } catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  async function action(id: string, value: string) {
    setBusy(true); setError('')
    try { await api(`/schedules/${id}/action`, json('POST', { action: value })); await refresh() }
    catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  async function createMonitor() {
    if (!monitorTitle.trim() || !monitorWorkspace || !monitorConversation) return
    setBusy(true); setError('')
    try {
      await api('/project-monitors', json('POST', {
        title: monitorTitle.trim(), workspace_id: monitorWorkspace,
        conversation_id: monitorConversation, interval_minutes: monitorInterval,
      }))
      await refresh()
    } catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  async function monitorAction(id: string, value: string) {
    setBusy(true); setError('')
    try { await api(`/project-monitors/${id}/action`, json('POST', { action: value })); await refresh() }
    catch (e) { setError(String(e)) } finally { setBusy(false) }
  }
  const eligibleTasks = tasks.filter(task => task.workspace_id === monitorWorkspace)
  return <div className="af-panel-page"><header><CalendarClock size={22} /><div><h1>自动化任务</h1><p>应用运行期间按设定时间创建 AgentFlow 任务。</p></div></header>
    <div className="af-panel-card"><h2>新建自动化任务</h2><div className="af-form-grid"><label>名称<input value={title} onChange={e => setTitle(e.target.value)} placeholder="例如：每日项目进度" /></label><label>首次运行时间<input type="datetime-local" value={runAt} onChange={e => setRunAt(e.target.value)} /></label><label>重复<select value={repeat} onChange={e => setRepeat(e.target.value)}><option value="once">仅一次</option><option value="daily">每天</option><option value="weekly">每周</option></select></label></div><label>执行指令<textarea value={prompt} onChange={e => setPrompt(e.target.value)} placeholder="届时让 AgentFlow 完成什么？" /></label><button className="af-panel-primary" disabled={busy || !title.trim() || !prompt.trim() || !runAt} onClick={() => void create()}><Plus size={16} /> 创建任务</button></div>
    {error && <p className="af-panel-error" role="alert">{error}</p>}
    <h2 className="af-panel-list-title">已保存任务 · {items.length}</h2><div className="af-panel-list">{items.map(item => <article className="af-panel-card af-schedule" key={item.id}><div><strong>{item.title}</strong><p>{item.prompt}</p><small>{item.rrule === 'once' ? '仅一次' : item.rrule === 'daily' ? '每天' : '每周'} · 下次 {localDate(item.next_run_at)} · 上次 {localDate(item.last_run_at)}</small></div><div className="af-panel-actions">{item.last_task_id && <button onClick={() => openTask(item.last_task_id!)}>查看结果</button>}<button disabled={busy} onClick={() => void action(item.id, item.active ? 'pause' : 'resume')}>{item.active ? <Pause size={15} /> : <Play size={15} />}{item.active ? '暂停' : '启用'}</button><button disabled={busy} title="删除任务" onClick={() => void action(item.id, 'delete')}><Trash2 size={15} /></button></div></article>)}{items.length === 0 && <p className="af-panel-empty">还没有自动化任务。</p>}</div>
    <h2 className="af-panel-list-title">项目进展监测 · {monitors.length}</h2>
    <div className="af-panel-card af-monitor-form">
      <p>订阅后只在出现新 Git 提交或该工作区的任务型 AgentFlow 工作完成时，向指定对话发送进展。普通聊天不会触发。创建时以当前进度为基线。</p>
      <div className="af-monitor-grid">
        <label>名称<input maxLength={80} value={monitorTitle} onChange={e => setMonitorTitle(e.target.value)} /></label>
        <label>工作区<select value={monitorWorkspace} onChange={e => { setMonitorWorkspace(e.target.value); setMonitorConversation('') }}><option value="">选择工作区</option>{workspaces.map(space => <option key={space.id} value={space.id}>{space.name}</option>)}</select></label>
        <label>发送到对话<select value={monitorConversation} onChange={e => setMonitorConversation(e.target.value)}><option value="">选择已有对话</option>{eligibleTasks.map(task => <option key={task.id} value={task.id}>{task.goal.slice(0, 60)}</option>)}</select></label>
        <label>检查间隔<select value={monitorInterval} onChange={e => setMonitorInterval(Number(e.target.value))}><option value={15}>15 分钟</option><option value={30}>30 分钟</option><option value={60}>1 小时</option><option value={180}>3 小时</option><option value={1440}>24 小时</option></select></label>
      </div>
      <button className="af-panel-primary" disabled={busy || !monitorTitle.trim() || !monitorWorkspace || !monitorConversation} onClick={() => void createMonitor()}><Plus size={16} /> 开始监测</button>
    </div>
    <div className="af-panel-list af-monitor-list">{monitors.map(item => <article className="af-panel-card af-schedule" key={item.id}><div><strong>{item.title}</strong><p>{item.workspace_name} · 发送到「{item.conversation_title.slice(0, 50)}」</p><small>{item.active ? `每 ${item.interval_minutes} 分钟检查 · 下次 ${localDate(item.next_check_at)}` : '已暂停'} · 上次 {localDate(item.last_checked_at)}</small>{item.last_error && <small className="af-panel-error">{item.last_error}</small>}</div><div className="af-panel-actions"><button onClick={() => openTask(item.conversation_id)}>打开对话</button><button disabled={busy || !item.active} onClick={() => void monitorAction(item.id, 'check')}>立即检查</button><button disabled={busy} onClick={() => void monitorAction(item.id, item.active ? 'pause' : 'resume')}>{item.active ? <Pause size={15} /> : <Play size={15} />}{item.active ? '暂停' : '启用'}</button><button disabled={busy} title="删除监测" onClick={() => void monitorAction(item.id, 'delete')}><Trash2 size={15} /></button></div></article>)}{monitors.length === 0 && <p className="af-panel-empty">尚未订阅项目进展。</p>}</div>
  </div>
}

export function PluginsPanel() {
  const [tools, setTools] = useState<Tool[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  async function refresh() {
    setLoading(true); setError('')
    try { setTools(await api<Tool[]>('/plugins')) }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }
  useEffect(() => { void refresh() }, [])
  const coreNames = new Set(['delegate_agent', 'start_agent', 'list_agents', 'get_agent', 'web_search', 'web_fetch', 'run_command', 'read_document', 'write_document'])
  const core = tools.filter(tool => coreNames.has(tool.name))
  const others = tools.filter(tool => !coreNames.has(tool.name))
  function section(title: string, items: Tool[]) {
    return <section className="af-plugin-section"><h2>{title}</h2><div className="af-plugin-list">{items.map(tool => <div className="af-plugin-row" key={tool.name}><div className="af-plugin-icon"><Puzzle size={22} /></div><div className="af-plugin-copy"><strong>{tool.name}</strong><p title={tool.description}>{tool.description}</p></div>{tool.effect !== 'read' && <span className="af-plugin-tag">需批准</span>}</div>)}</div></section>
  }
  return <div className="af-panel-page af-plugin-page"><header><div><h1>插件</h1><p>查看个人 Agent 当前可用的工具与权限。</p></div><button className="af-plugin-refresh" disabled={loading} onClick={() => void refresh()}><RefreshCw size={17} /> 刷新</button></header>{error && <p className="af-panel-error" role="alert">{error}</p>}{section('内置工具', core)}{section('其他工具', others)}</div>
}

export function AgentMemoryPanel() {
  const [brief, setBrief] = useState('')
  const [notes, setNotes] = useState<Record<string, string>>({})
  const [recent, setRecent] = useState<AgentActivity[]>([])
  const [locations, setLocations] = useState<AgentLocation[]>([])
  const [overrides, setOverrides] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')

  async function refresh() {
    setError('')
    try {
      const [live, imported] = await Promise.all([getAgentActivity(), getRecentAgentActivity()])
      setBrief(live.brief)
      setNotes(live.notes)
      setRecent(imported)
      setLocations(live.locations)
      setOverrides(live.overrides)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  useEffect(() => { void refresh() }, [])

  async function importMemory() {
    setBusy(true); setNotice(''); setError('')
    try {
      const result = await syncAgentActivity()
      await refresh()
      setNotice(`已导入 ${result.recorded} 条跨 Agent 活动`)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  async function saveLocations() {
    setBusy(true); setNotice(''); setError('')
    try {
      await setAgentLocations(overrides)
      await refresh()
      setNotice('位置已保存，下次刷新生效')
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }

  const byAgent = recent.reduce<Record<string, AgentActivity[]>>((acc, a) => {
    ;(acc[a.agent] ||= []).push(a)
    return acc
  }, {})

  return (
    <div className="af-panel-page af-plugin-page">
      <header>
        <div><h1>跨 Agent 记忆</h1><p>读取本机 Codex / Claude / AgentFlow / WorkBuddy 的本地记忆，并导入到本地活动表。</p></div>
        <div className="af-panel-actions">
          <button className="af-plugin-refresh" disabled={busy} onClick={() => void refresh()}><RefreshCw size={17} /> 刷新</button>
          <button className="af-panel-primary" disabled={busy} onClick={() => void importMemory()}><Plus size={16} /> 导入记忆</button>
        </div>
      </header>
      {error && <p className="af-panel-error" role="alert">{error}</p>}
      {notice && <p className="af-panel-error" role="status" style={{ color: 'var(--af-ok, #16a34a)' }}>{notice}</p>}
      <div className="af-panel-card">
        <h2>发现的 Agent 位置</h2>
        {locations.map(loc => (
          <div className="af-plugin-row" key={loc.agent}>
            <div className="af-plugin-icon"><BrainCircuit size={18} /></div>
            <div className="af-plugin-copy">
              <strong>{loc.label} <span>{loc.found ? '✓ 已发现' : '✗ 未发现'}</span></strong>
              <p title={loc.data_dir}>{loc.data_dir}</p>
              <small>{loc.binary ? `CLI：${loc.binary} · ` : ''}环境变量：{loc.override_env}</small>
              <input
                value={overrides[loc.agent] || ''}
                placeholder="留空用默认路径"
                onChange={e => setOverrides(prev => ({ ...prev, [loc.agent]: e.target.value }))}
                aria-label={`${loc.label} 位置`}
                style={{ width: '100%', marginTop: 6 }}
              />
            </div>
          </div>
        ))}
        <div className="af-panel-actions"><button className="af-panel-primary" disabled={busy} onClick={() => void saveLocations()}>保存位置</button></div>
      </div>
      <div className="af-panel-card af-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{brief}</ReactMarkdown></div>
      {Object.keys(notes).length > 0 && (
        <div className="af-panel-card">
          <h2>跳过 / 受限的来源</h2>
          {Object.entries(notes).map(([name, note]) => <p key={name}><strong>{name}</strong> — {note}</p>)}
        </div>
      )}
      <h2 className="af-panel-list-title">已导入活动 · {recent.length}</h2>
      <div className="af-panel-list">
        {Object.entries(byAgent).map(([agent, items]) => (
          <section className="af-plugin-section" key={agent}>
            <h2>{agent}</h2>
            <div className="af-plugin-list">
              {items.slice(0, 20).map((a, i) => (
                <div className="af-plugin-row" key={i}>
                  <div className="af-plugin-icon"><BrainCircuit size={18} /></div>
                  <div className="af-plugin-copy">
                    <strong>{a.title || '(无标题)'}</strong>
                    <p title={a.summary}>{a.summary || a.title}</p>
                    <small>{a.happened_at ? new Date(a.happened_at).toLocaleString('zh-CN', { hour12: false }) : '时间未知'}</small>
                  </div>
                </div>
              ))}
            </div>
          </section>
        ))}
        {recent.length === 0 && <p className="af-panel-empty">还没有导入任何跨 Agent 活动。</p>}
      </div>
    </div>
  )
}


type ExternalAgent = { name: string; label: string; kind: string; description: string;
  data_dir: string; found: boolean; reachable: boolean; enabled: boolean; window_title: string | null }

type Delegation = { agent: string; title: string; summary: string; status: string; happened_at: string }


export function AgentsPanel() {
  const [agents, setAgents] = useState<ExternalAgent[]>([])
  const [delegations, setDelegations] = useState<Delegation[]>([])
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)

  async function refresh() {
    setError('')
    try {
      const [live, recent] = await Promise.all([
        api<{ agents: ExternalAgent[] }>('/agents'),
        api<{ delegations: Delegation[] }>('/delegations'),
      ])
      setAgents(live.agents)
      setDelegations(recent.delegations)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  useEffect(() => { void refresh() }, [])

  async function toggle(name: string, enabled: boolean) {
    const next = agents.map(a => a.name === name ? { ...a, enabled } : a)
    setAgents(next)
    setSaved(false)
    try {
      await api('/agents/enabled', json('PUT', { agents: next.filter(a => a.enabled).map(a => a.name) }))
      setSaved(true)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }

  return (
    <div className="af-panel-page af-plugin-page">
      <header>
        <div><h1>智能体</h1><p>勾选启用可委派的外部智能体；「委派智能体」模式会按启用数量拆分任务、逐一分发并记录到本地记忆。</p></div>
        <div className="af-panel-actions">
          <button className="af-plugin-refresh" onClick={() => void refresh()}><RefreshCw size={17} /> 刷新</button>
        </div>
      </header>
      {error && <p className="af-panel-error" role="alert">{error}</p>}
      {saved && <p className="af-panel-error" role="status" style={{ color: 'var(--af-ok, #16a34a)' }}>已保存</p>}
      <div className="af-panel-card">
        {agents.map(agent => (
          <div className="af-plugin-row" key={agent.name}>
            <div className="af-plugin-icon"><Bot size={18} /></div>
            <div className="af-plugin-copy">
              <strong>{agent.label} <span>{agent.reachable ? '✓ 可委派' : (agent.found ? '· 已发现（未运行）' : '✗ 未发现')}</span></strong>
              <p>{agent.description}</p>
              <small>{agent.kind === 'cli' ? 'CLI 调用' : 'computer-use 调用'}{agent.window_title ? ` · 窗口：${agent.window_title}` : ''}</small>
            </div>
            <label className="af-agent-toggle">
              <input type="checkbox" checked={agent.enabled} onChange={e => void toggle(agent.name, e.target.checked)} />
              <span>启用委派</span>
            </label>
          </div>
        ))}
        {agents.length === 0 && !error && <p className="af-panel-empty">正在加载智能体…</p>}
      </div>
      <div className="af-panel-card">
        <h2>最近委派</h2>
        {delegations.map((d, i) => (
          <div className="af-plugin-row" key={i}>
            <div className="af-plugin-icon"><Bot size={16} /></div>
            <div className="af-plugin-copy">
              <strong>{d.agent} <span>{d.status === 'completed' ? '✓ 完成' : '✗ 失败'}</span></strong>
              <p title={d.title}>{d.title}</p>
              <small>{d.happened_at ? new Date(d.happened_at).toLocaleString('zh-CN', { hour12: false }) : ''}</small>
            </div>
          </div>
        ))}
        {delegations.length === 0 && <p className="af-panel-empty">还没有委派记录。</p>}
      </div>
    </div>
  )
}

