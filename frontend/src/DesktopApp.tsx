import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ArrowUp, BookOpen, Bot, BrainCircuit, CalendarClock, Check, ChevronDown, ChevronRight, CirclePause, FileText, Folder, FolderPlus, LayoutPanelLeft, MoreHorizontal, PanelRightClose, PanelRightOpen, Play, Plus, Puzzle, Search, Settings2, Shield, Sparkles, Square, Trash2, Upload } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { ACCESS_LEVELS, ACCESS_LEVEL_LABELS, api, approveTool, getApprovals, getDocuments, getEvents, getFolders, getTask, getTasks, getWorkspaces, json, type Approval, type Document, type Folder as FolderType, type Task, type TaskSummary, type TraceEvent, type Workspace } from './api'
import { computeDesktopColumns } from './dsh-layout'
import { TraceCompact, TraceView, TurnTrace, splitTurns } from './TraceView'
import { AgentMemoryPanel, AgentsPanel, AutomationsPanel, NewWorkspaceDialog, PluginsPanel } from './WorkbenchPanels'
import { ComposerCommands, matchingCommands, type CommandId } from './ComposerCommands'
import { QuestionCard, type PendingQuestions } from './QuestionCard'
import { PdfViewer, pageNumberFromLocation } from './PdfViewer'
import './desktop.css'
import './conversation.css'
import './dsh-theme.css'
import './workbench.css'

type View = 'tasks' | 'knowledge' | 'automations' | 'plugins' | 'memory' | 'agents'
type Inspector = 'plan' | 'sources' | 'activity'
type CommandDialog = 'goal' | 'feedback' | 'permission' | 'model' | null
type EventData = TraceEvent & { data: Record<string, unknown> }

const statusText: Record<string, string> = {
  queued: '排队中', running: '执行中', waiting_approval: '等待确认',
  paused: '已暂停', failed: '失败', completed: '已完成',
}
const permissionText = { read_only: '只读模式', ask: '写入需确认', full: '完全权限' } as const
type PermissionMode = keyof typeof permissionText

function parseEvents(events: TraceEvent[]): EventData[] {
  return events.map(event => {
    try { return { ...event, data: JSON.parse(event.payload) as Record<string, unknown> } }
    catch { return { ...event, data: {} } }
  })
}

function errorMessage(error: unknown) {
  const message = error instanceof Error ? error.message : String(error)
  return /Failed to fetch|NetworkError/i.test(message) ? '无法连接本地服务，请稍后重试。' : message
}

function SectionTitle({ children, action }: { children: React.ReactNode; action?: React.ReactNode }) {
  return <div className="af-section-title"><strong>{children}</strong>{action}</div>
}

function highlightBody(body: string, excerpt: string) {
  const idx = excerpt ? body.indexOf(excerpt) : -1
  if (idx < 0) return <>{body}</>
  return <>{body.slice(0, idx)}<mark className="af-doc-highlight">{body.slice(idx, idx + excerpt.length)}</mark>{body.slice(idx + excerpt.length)}</>
}

function renderAnswer(text: string, onCitation: (name: string, location: string) => void) {
  const parts: React.ReactNode[] = []
  const re = /\[([^,\]\n]+),\s*([^\]\n]*(?:char|page|paragraph|text|markdown|第|页|行)[^\]\n]*)\]/g
  let last = 0
  let key = 0
  for (const match of text.matchAll(re)) {
    const index = match.index ?? 0
    if (index > last) parts.push(<ReactMarkdown key={key++} remarkPlugins={[remarkGfm]}>{text.slice(last, index)}</ReactMarkdown>)
    parts.push(<button type="button" key={key++} className="af-citation" title="点击定位到原文" onClick={() => onCitation(match[1].trim(), match[2].trim())}>[{match[1].trim()}, {match[2].trim()}]</button>)
    last = index + match[0].length
  }
  if (last < text.length) parts.push(<ReactMarkdown key={key++} remarkPlugins={[remarkGfm]}>{text.slice(last)}</ReactMarkdown>)
  return parts
}

export default function DesktopApp() {
  const [view, setView] = useState<View>('tasks')
  const [inspector, setInspector] = useState<Inspector>('plan')
  const [conversationTab, setConversationTab] = useState<'conversation' | 'trace'>('conversation')
  const [inspectorOpen, setInspectorOpen] = useState(false)
  const [planOpen, setPlanOpen] = useState(true)
  const [tocOpen, setTocOpen] = useState(false)
  const [activeTurnId, setActiveTurnId] = useState('')
  const [railCollapsed, setRailCollapsed] = useState(false)
  const [sidebarWidth, setSidebarWidth] = useState<number | null>(null)
  const [mode, setMode] = useState<'auto' | 'agent' | 'chat' | 'task' | 'delegate'>('auto')
  const [viewport, setViewport] = useState(() => window.innerWidth)
  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [workspaces, setWorkspaces] = useState<Workspace[]>([])
  const [collapsedWorkspaces, setCollapsedWorkspaces] = useState<Set<string>>(() => new Set())
  const [workspaceId, setWorkspaceId] = useState('agentflow')
  const [newWorkspaceOpen, setNewWorkspaceOpen] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)
  const selectedRef = useRef<string | null>(null)
  const taskRequest = useRef(0)
  const uploadInput = useRef<HTMLInputElement>(null)
  const composerInput = useRef<HTMLTextAreaElement>(null)
  const composerShell = useRef<HTMLDivElement>(null)
  const [commandOpen, setCommandOpen] = useState(false)
  const [commandIndex, setCommandIndex] = useState(0)
  const [commandDialog, setCommandDialog] = useState<CommandDialog>(null)
  const [commandDraft, setCommandDraft] = useState('')
  const [feedbackRating, setFeedbackRating] = useState('')
  const [permissionLevel, setPermissionLevel] = useState('public')
  const [permissionApproval, setPermissionApproval] = useState(false)
  const [permissionMode, setPermissionMode] = useState<PermissionMode>('ask')
  const [permissionPreset, setPermissionPreset] = useState<PermissionMode>('ask')
  const [modelName, setModelName] = useState('')
  const [modelChoices, setModelChoices] = useState<string[]>([])
  const [notice, setNotice] = useState('')
  const [task, setTask] = useState<Task | null>(null)
  const [events, setEvents] = useState<TraceEvent[]>([])
  const [approvals, setApprovals] = useState<Approval[]>([])
  const [pendingQuestions, setPendingQuestions] = useState<PendingQuestions | null>(null)
  const [pending, setPending] = useState<{ id: string; body: string; mode: string }[]>([])
  const [folders, setFolders] = useState<FolderType[]>([])
  const [documents, setDocuments] = useState<Document[]>([])
  const [docTotal, setDocTotal] = useState(0)
  const [allDocTotal, setAllDocTotal] = useState(0)
  const [folderId, setFolderId] = useState('')
  const [creatingFolder, setCreatingFolder] = useState(false)
  const [folderName, setFolderName] = useState('')
  const [viewingDoc, setViewingDoc] = useState<{ id: string; name: string; body: string; original_ext: string | null; originalText?: string; version?: number; updated_at?: string | null; sections: { id: string; level: number; title: string; path: string }[]; focus?: { location: string; excerpt: string } } | null>(null)
  const [ask, setAsk] = useState<{ title: string; value: string; multiline: boolean; confirm: boolean; onOk: (value: string) => void } | null>(null)
  const [goal, setGoal] = useState('')
  const [followUp, setFollowUp] = useState('')
  const [requireApproval, setRequireApproval] = useState(false)
  const [clearance, setClearance] = useState('public')
  const [uploadLevel, setUploadLevel] = useState('public')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [importProgress, setImportProgress] = useState<{ done: number; total: number; failed: number; stage: string } | null>(null)

  const refreshList = useCallback(async () => {
    const [nextTasks, nextFolders, nextDocuments, nextWorkspaces, allDocs] = await Promise.all([getTasks(), getFolders(), getDocuments(200, 0, folderId), getWorkspaces(), getDocuments(1, 0, '')])
    setTasks(nextTasks); setFolders(nextFolders); setDocuments(nextDocuments.documents); setDocTotal(nextDocuments.total); setWorkspaces(nextWorkspaces); setAllDocTotal(allDocs.total)
  }, [folderId])
  const loadMoreDocuments = useCallback(async () => {
    const next = await getDocuments(200, documents.length, folderId)
    setDocuments(previous => [...previous, ...next.documents])
    setDocTotal(next.total)
  }, [documents.length, folderId])
  const refreshTask = useCallback(async (id: string) => {
    if (selectedRef.current !== id) return
    const request = ++taskRequest.current
    const [item, trace, pendingApprovals, questions, queued] = await Promise.all([getTask(id), getEvents(id), getApprovals(id), api<PendingQuestions | null>(`/tasks/${id}/questions`), api<{ messages: { id: string; body: string; mode: string }[] }>(`/tasks/${id}/pending`)])
    if (selectedRef.current !== id || request !== taskRequest.current) return
    setTask(item); setEvents(trace); setApprovals(pendingApprovals); setPendingQuestions(questions); setPending(queued.messages)
    setTasks(previous => previous.map(entry => entry.id === id ? { ...entry, status: item.status, goal: item.goal, route: item.route, workspace_id: item.workspace_id } : entry))
  }, [])
  function selectConversation(id: string | null) {
    if (selectedRef.current === id) return
    selectedRef.current = id
    taskRequest.current += 1
    setSelected(id)
    setTask(null)
    setEvents([])
    setApprovals([])
    setPendingQuestions(null)
    setFollowUp('')
    setCommandOpen(false)
    setCommandDialog(null)
  }
  useEffect(() => { void refreshList().catch(e => setError(errorMessage(e))) }, [refreshList])
  useEffect(() => {
    if (viewingDoc?.focus) {
      const el = document.querySelector('.af-doc-highlight')
      if (el) el.scrollIntoView({ block: 'center' })
    }
  }, [viewingDoc])
  useEffect(() => { void api<{ current: string; choices: string[] }>('/models').then(result => {
    setModelName(result.current); setModelChoices(result.choices)
  }).catch(e => setError(errorMessage(e))) }, [])
  useEffect(() => {
    if (!commandOpen) return
    const closeOutside = (event: PointerEvent) => {
      if (!composerShell.current?.contains(event.target as Node)) setCommandOpen(false)
    }
    document.addEventListener('pointerdown', closeOutside)
    return () => document.removeEventListener('pointerdown', closeOutside)
  }, [commandOpen])
  useEffect(() => { const resize = () => setViewport(window.innerWidth); window.addEventListener('resize', resize); return () => window.removeEventListener('resize', resize) }, [])
  useEffect(() => {
    if (!selected) { setTask(null); setEvents([]); return }
    void refreshTask(selected).catch(e => { if (selectedRef.current === selected) setError(errorMessage(e)) })
    const stream = new EventSource(`/api/tasks/${selected}/stream`)
    let refreshTimer: ReturnType<typeof setTimeout> | undefined
    stream.addEventListener('update', () => {
      if (refreshTimer) clearTimeout(refreshTimer)
      refreshTimer = setTimeout(() => {
        void refreshTask(selected).catch(e => { if (selectedRef.current === selected) setError(errorMessage(e)) })
      }, 120)
    })
    return () => { if (refreshTimer) clearTimeout(refreshTimer); stream.close() }
  }, [selected, refreshTask])

  // 外部进程（飞书 bot / 定时任务）在默认工作区新建对话时，自动刷新列表并弹开该对话。
  // 飞书与桌面后端共用同一 SQLite，事件经 /api/events/stream 推送；Last-Event-ID 由
  // EventSource 在重连时自动携带，避免重复弹开。
  useEffect(() => {
    const stream = new EventSource('/api/events/stream')
    stream.addEventListener('update', (event) => {
      try {
        const row = JSON.parse((event as MessageEvent).data) as { task_id?: string; payload?: string }
        const payload = row.payload ? JSON.parse(row.payload) as { origin?: string } : {}
        if (payload.origin !== 'feishu' || !row.task_id) return
        void (async () => {
          await refreshList()
          setWorkspaceId('agentflow')
          setView('tasks')
          selectConversation(row.task_id!)
          setNotice('飞书新对话已打开')
        })().catch(e => setError(errorMessage(e)))
      } catch { /* 忽略格式异常的事件 */ }
    })
    return () => stream.close()
  }, [refreshList])

  async function run(action: () => Promise<unknown>) {
    setBusy(true); setError('')
    try { await action(); await refreshList(); if (selected) await refreshTask(selected) }
    catch (e) { setError(errorMessage(e)) }
    finally { setBusy(false) }
  }

  async function deleteConversation(entry: TaskSummary) {
    askConfirm(`删除会话「${entry.goal}」？此操作无法撤销。`, () => void (async () => {
      setError('')
      try {
        await api(`/tasks/${entry.id}`, { method: 'DELETE' })
        if (selectedRef.current === entry.id) selectConversation(null)
        await refreshList()
      } catch (error) { setError(errorMessage(error)) }
    })())
  }

  async function answerQuestions(answers: { id: string; selected: string[]; custom?: string }[]) {
    if (!selected || !pendingQuestions) return
    setBusy(true); setError('')
    try {
      await api(`/tasks/${selected}/answer-questions`, json('POST', { question_id: pendingQuestions.id, answers }))
      await refreshTask(selected)
    } catch (error) { setError(errorMessage(error)) }
    finally { setBusy(false) }
  }

  const trace = useMemo(() => parseEvents(events), [events])
  const turns = useMemo(() => splitTurns(events), [events])
  const messageRows = useMemo(() => {
    let turnIndex = 0
    return (task?.messages || []).filter(message => message.role === 'user' || message.role === 'assistant')
      .map(message => ({ ...message, turnIndex: message.role === 'user' ? turnIndex++ : null }))
  }, [task?.messages])
  const renderedTurns = messageRows.filter(message => message.role === 'user').length
  const userTurns = messageRows.filter(message => message.role === 'user')
  const latestTurn = trace.reduce((last, event, i) => event.kind === 'turn_started' ? i : last, -1)
  const liveDraft = (() => {
    const deltas = trace.slice(latestTurn + 1)
    const final = deltas.filter(e => e.kind === 'output_delta').map(e => String(e.data.text || '')).join('')
    if (final) return final
    return deltas.filter(e => e.kind === 'draft_delta').map(e => String(e.data.text || '')).join('')
  })()
  const sources = Array.from(new Map(trace.filter(e => e.kind === 'agent_completed' && e.data.agent === 'researcher')
    .flatMap(e => Array.isArray(e.data.sources) ? e.data.sources as Record<string, unknown>[] : [])
    .map(source => [`${source.document_id}:${source.location}`, source])).values())
  const visibleDocs = documents.filter(doc => !folderId || doc.folder_id === folderId)
  const openingConversation = Boolean(selected && !task)
  const visibleWorkspaces = workspaces.some(space => space.id === 'agentflow') ? workspaces : [{ id: 'agentflow', name: '默认工作区', path: null, created_at: '' }, ...workspaces]
  const knownWorkspaceIds = new Set(workspaces.map(space => space.id))
  const composerText = task ? followUp : goal
  const commandQuery = composerText.startsWith('/') ? composerText.slice(1) : ''
  const commandChoices = matchingCommands(commandQuery).filter(command => !command.needsConversation || Boolean(task))
  const columns = computeDesktopColumns(viewport, viewport < 900 ? 0 : Math.min(410, Math.round(viewport * 0.22)),
    view === 'tasks' && inspectorOpen ? 306 : 0)

  function newTask() { setView('tasks'); selectConversation(null); setGoal('') }
  async function submitTask() {
    if (!goal.trim()) return
    await run(async () => {
      const created = await api<{ id: string }>('/tasks', json('POST', {
        goal: goal.trim(), require_plan_approval: requireApproval, access_level: clearance, mode,
        workspace_id: workspaceId, model_name: modelName || null, permission_mode: permissionMode,
      }))
      setGoal(''); selectConversation(created.id)
    })
  }
  async function submitFollowUp() {
    if (!task || !followUp.trim()) return
    await run(async () => {
      await api(`/tasks/${task.id}/messages`, json('POST', { goal: followUp.trim(), mode }))
      setFollowUp('')
      if (selected) await refreshTask(selected)
    })
  }
  async function submitFolder() {
    if (!folderName.trim()) return
    await run(async () => {
      await api('/folders', json('POST', { name: folderName.trim() }))
      setFolderName('')
      setCreatingFolder(false)
    })
  }
  async function viewDocument(id: string, focus?: { location: string; excerpt: string }) {
    try {
      const res = await api<{ document: { id: string; name: string; body: string; original_ext?: string | null; version?: number; updated_at?: string | null }; sections: { id: string; level: number; title: string; path: string }[] }>(`/documents/${id}`)
      const ext = res.document.original_ext || null
      let originalText = ''
      if (ext && ['.txt', '.md', '.markdown'].includes(ext)) {
        try { originalText = await (await fetch(`/api/documents/${id}/original`)).text() } catch { /* keep empty */ }
      }
      setViewingDoc({ id: res.document.id, name: res.document.name, body: res.document.body, original_ext: ext, originalText, version: res.document.version, updated_at: res.document.updated_at || null, sections: res.sections, focus })
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  async function openCitation(name: string, location: string) {
    const doc = documents.find(d => d.name === name)
    if (!doc) return
    try {
      const res = await api<{ body: string; location: string }>(`/documents/${doc.id}/chunk?location=${encodeURIComponent(location)}`)
      await viewDocument(doc.id, { location: res.location || location, excerpt: res.body })
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
  }
  function handleConversationScroll(event: React.UIEvent<HTMLDivElement>) {
    const container = event.currentTarget
    const top = container.getBoundingClientRect().top + 90
    let current = ''
    for (const message of userTurns) {
      const el = document.getElementById(`af-msg-${message.id}`)
      if (el && el.getBoundingClientRect().top <= top) current = message.id
    }
    setActiveTurnId(current)
  }
  function scrollToTurn(id: string) {
    document.getElementById(`af-msg-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    setActiveTurnId(id)
  }
  function startRailResize(event: React.MouseEvent) {
    event.preventDefault()
    const startX = event.clientX
    const startWidth = sidebarWidth ?? columns.sidebar
    function onMove(ev: MouseEvent) {
      setSidebarWidth(Math.max(160, Math.min(520, startWidth + ev.clientX - startX)))
    }
    function onUp() {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }
  function askText(title: string, value = '', multiline = false, onOk: (value: string) => void) {
    setAsk({ title, value, multiline, confirm: false, onOk })
  }
  function askConfirm(message: string, onOk: () => void) {
    setAsk({ title: message, value: '', multiline: false, confirm: true, onOk: () => onOk() })
  }
  function editPendingMessage(message: { id: string; body: string }) {
    askText('编辑排队中的消息', message.body, true, value => {
      if (value.trim()) void run(async () => {
        await api(`/tasks/${task!.id}/pending/${message.id}`, json('PUT', { body: value.trim() }))
        if (selected) await refreshTask(selected)
      })
    })
  }
  async function deletePendingMessage(id: string) {
    await run(async () => {
      await api(`/tasks/${task!.id}/pending/${id}`, { method: 'DELETE' })
      if (selected) await refreshTask(selected)
    })
  }
  async function decideApproval(approvalId: string, decision: 'approved' | 'denied') {
    if (!task) return
    await run(async () => { await approveTool(task.id, approvalId, decision) })
  }
  async function pollImports(ids: Set<string>, total: number) {
    setImportProgress({ done: 0, total, failed: 0, stage: '' })
    for (let i = 0; i < 90; i++) {
      const res = await api<{ imports: { id: string; status: string; progress?: string }[] }>('/document-imports?limit=200')
      const mine = res.imports.filter(x => ids.has(x.id))
      if (mine.length) {
        const done = mine.filter(x => x.status === 'done').length
        const failed = mine.filter(x => x.status !== 'pending' && x.status !== 'done').length
        const pending = mine.find(x => x.status === 'pending')
        setImportProgress({ done, total, failed, stage: pending?.progress || '' })
        if (mine.every(x => x.status !== 'pending')) break
      }
      await new Promise(resolve => setTimeout(resolve, 1500))
    }
    setImportProgress(null)
  }

  async function uploadFiles(files: FileList | File[]) {
    const list = Array.from(files)
    if (!list.length) return
    const body = new FormData()
    for (const f of list) body.append('files', f)
    body.append('folder_id', folderId)
    body.append('access_level', uploadLevel)
    setNotice(`正在导入 ${list.length} 个文件…`)
    const result = await api<{ imports: { import_id: string }[] }>('/documents/batch', { method: 'POST', body })
    await pollImports(new Set(result.imports.map(imp => imp.import_id)), list.length)
    await refreshList()
    setNotice(`已导入 ${list.length} 个文件`)
  }

  async function uploadFromDesktop() {
    const desktop = window.agentflowDesktop
    if (!desktop) return
    setBusy(true); setError('')
    let res
    try {
      res = await desktop.uploadDocuments({ folderId, accessLevel: uploadLevel })
    } catch (e) {
      setError(errorMessage(e)); setBusy(false); return
    }
    setBusy(false)
    if (res.canceled) return
    const ids = new Set((res.imports || []).map(imp => imp.import_id))
    if (!ids.size) return
    setNotice(`正在导入 ${ids.size} 个文件…`)
    await pollImports(ids, ids.size)
    await refreshList()
    setNotice(`已导入 ${ids.size} 个文件`)
  }

  async function chooseCommand(id: CommandId) {
    setCommandOpen(false)
    setCommandIndex(0)
    if (composerText.startsWith('/')) task ? setFollowUp('') : setGoal('')
    try {
      if (id === 'file') {
        if (window.agentflowDesktop) void uploadFromDesktop()
        else uploadInput.current?.click()
      } else if (id === 'goal' && task) {
        const current = await api<{ objective: string } | null>(`/tasks/${task.id}/goal`)
        setCommandDraft(current?.objective || '')
        setCommandDialog('goal')
      } else if (id === 'plan') {
        if (task) {
          const next = !Boolean(task.plan_approval_required)
          await run(async () => {
            await api(`/tasks/${task.id}/permissions`, json('PATCH', { require_plan_approval: next }))
            setMode('task')
            setNotice(next ? '下轮任务将先确认计划' : '已退出计划确认模式')
          })
        } else {
          setRequireApproval(!requireApproval)
          setMode('task')
          setNotice(!requireApproval ? '新任务将先确认计划' : '已退出计划确认模式')
        }
      } else if (id === 'feedback' && task) {
        setFeedbackRating('')
        setCommandDraft('')
        setCommandDialog('feedback')
      } else if (id === 'compact' && task) {
        await run(async () => {
          const result = await api<{ compacted: boolean }>(`/tasks/${task.id}/compact`, { method: 'POST' })
          setNotice(result.compacted ? '较早的对话已压缩为上下文摘要' : '当前对话还不需要压缩')
        })
      } else if (id === 'permission') {
        setPermissionLevel(task?.access_level || clearance)
        setPermissionApproval(task ? Boolean(task.plan_approval_required) : requireApproval)
        setPermissionPreset(task?.permission_mode || permissionMode)
        setCommandDialog('permission')
      } else if (id === 'model') {
        setCommandDraft(task?.model_name || modelName)
        setCommandDialog('model')
      } else if (id === 'export' && task) {
        const link = document.createElement('a')
        link.href = `/api/tasks/${task.id}/export`
        link.download = `agentflow-${task.id}.zip`
        document.body.appendChild(link)
        link.click()
        link.remove()
        setNotice('已开始下载会话日志')
      }
    } catch (error) {
      setError(errorMessage(error))
    }
  }

  async function saveCommandDialog() {
    if (commandDialog === 'goal' && task) {
      if (!commandDraft.trim()) return
      await run(async () => {
        await api(`/tasks/${task.id}/goal`, json('PUT', { objective: commandDraft.trim() }))
        setNotice('长期目标已保存')
        setCommandDialog(null)
      })
    } else if (commandDialog === 'feedback' && task) {
      if (!feedbackRating && !commandDraft.trim()) return
      await run(async () => {
        await api(`/tasks/${task.id}/feedback`, json('POST', { rating: feedbackRating || null, comment: commandDraft.trim() || null }))
        setNotice('反馈已保存')
        setCommandDialog(null)
      })
    } else if (commandDialog === 'permission') {
      if (task) {
        await run(async () => {
          await api(`/tasks/${task.id}/permissions`, json('PATCH', { access_level: permissionLevel, require_plan_approval: permissionApproval, permission_mode: permissionPreset }))
          setNotice('会话权限已更新')
          setCommandDialog(null)
        })
      } else {
        setClearance(permissionLevel)
        setRequireApproval(permissionApproval)
        setPermissionMode(permissionPreset)
        setNotice('新任务权限已更新')
        setCommandDialog(null)
      }
    } else if (commandDialog === 'model') {
      if (!commandDraft.trim()) return
      if (task) {
        await run(async () => {
          await api(`/tasks/${task.id}/model`, json('PUT', { model_name: commandDraft.trim() }))
          setNotice('本会话模型已更新')
          setCommandDialog(null)
        })
      } else {
        setModelName(commandDraft.trim())
        setNotice('新会话模型已更新')
        setCommandDialog(null)
      }
    }
  }

  function handleComposerKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (commandOpen) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault()
        setCommandIndex(index => Math.max(0, Math.min(commandChoices.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1))))
        return
      }
      if (event.key === 'Escape') { event.preventDefault(); setCommandOpen(false); return }
      if (event.key === 'Enter') {
        event.preventDefault()
        if (commandChoices[commandIndex]) void chooseCommand(commandChoices[commandIndex].id)
        return
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void (task ? submitFollowUp() : submitTask())
    }
  }

  return <div className="af-app">
    <div className="af-windowbar"><button className="af-rail-toggle" title={railCollapsed ? '展开侧栏' : '收起侧栏'} onClick={() => setRailCollapsed(!railCollapsed)}><LayoutPanelLeft size={18} /></button><span>AgentFlow</span></div>
    <div className="af-frame" style={{ '--af-sidebar-width': `${railCollapsed ? 0 : (sidebarWidth ?? columns.sidebar)}px`, '--af-inspector-width': `${columns.rightbar}px` } as React.CSSProperties}>
      <aside className={`af-rail ${railCollapsed ? 'collapsed' : ''}`}>
        <div className="af-brand"><span className="af-brand-mark"><Sparkles size={20} /></span><strong>AgentFlow</strong></div>
        <div className="af-rail-top"><button className="af-new" onClick={newTask}><Plus size={17} /> 新对话</button></div>
        <nav className="af-nav">
          <button className={view === 'plugins' ? 'active' : ''} onClick={() => setView('plugins')}><Puzzle size={17} /> 插件</button>
          <button className={view === 'automations' ? 'active' : ''} onClick={() => setView('automations')}><CalendarClock size={17} /> 自动化任务</button>
          <button className={view === 'knowledge' ? 'active' : ''} onClick={() => setView('knowledge')}><BookOpen size={17} /> 知识库</button>
          <button className={view === 'memory' ? 'active' : ''} onClick={() => setView('memory')}><BrainCircuit size={17} /> 跨 Agent 记忆</button>
          <button className={view === 'agents' ? 'active' : ''} onClick={() => setView('agents')}><Bot size={17} /> 智能体</button>
        </nav>
        <div className="af-rail-heading"><span>工作区</span><button title="新建工作区" aria-label="新建工作区" onClick={() => setNewWorkspaceOpen(true)}><FolderPlus size={17} /></button></div>
        <div className="af-workspace-list">{visibleWorkspaces.map(space => <div key={space.id}>
          <button className={`af-workspace-name ${workspaceId === space.id && view === 'tasks' ? 'active' : ''}`} title={space.path || ''} aria-expanded={!collapsedWorkspaces.has(space.id)} onClick={() => { setWorkspaceId(space.id); setView('tasks'); setCollapsedWorkspaces(previous => { const next = new Set(previous); next.has(space.id) ? next.delete(space.id) : next.add(space.id); return next }) }}>
            {collapsedWorkspaces.has(space.id) ? <ChevronRight size={15} /> : <ChevronDown size={15} />}<Folder size={17} /><span>{space.id === 'agentflow' ? '默认工作区' : space.name}</span>
          </button>
          {!collapsedWorkspaces.has(space.id) && tasks.filter(entry => entry.workspace_id === space.id || (space.id === 'agentflow' && !knownWorkspaceIds.has(entry.workspace_id))).map(entry => <div className={`af-task-item ${selected === entry.id && view === 'tasks' ? 'selected' : ''}`} key={entry.id}>
            <button className="af-task-row" title={entry.goal} onClick={() => { setWorkspaceId(space.id); setView('tasks'); selectConversation(entry.id) }}><span>{entry.goal}</span></button>
            <button className="af-task-delete" title={['queued', 'running', 'waiting_approval'].includes(entry.status) ? '运行中无法删除' : '删除会话'} aria-label={`删除会话：${entry.goal}`} disabled={['queued', 'running', 'waiting_approval'].includes(entry.status)} onClick={() => void deleteConversation(entry)}><Trash2 size={14} /></button>
          </div>)}
        </div>)}{tasks.length === 0 && <p className="af-rail-empty">你的对话和任务会显示在这里</p>}</div>
        <div className="af-rail-bottom"><div className="af-avatar">AF</div><div><strong>个人 Agent</strong><small>对话、任务与本机资料</small></div><Settings2 size={16} /></div>
        <div className="af-rail-resize" title="拖拽调整宽度" onMouseDown={startRailResize} />
      </aside>
      <main className="af-main">
        {error && <div className="af-error" role="alert">{error}<button onClick={() => setError('')}>关闭</button></div>}
        {notice && <div className="af-notice" role="status">{notice}<button onClick={() => setNotice('')}>关闭</button></div>}
        {view === 'automations' ? <AutomationsPanel openTask={id => { setWorkspaceId(tasks.find(entry => entry.id === id)?.workspace_id || 'agentflow'); selectConversation(id); setView('tasks') }} /> : view === 'plugins' ? <PluginsPanel /> : view === 'memory' ? <AgentMemoryPanel /> : view === 'agents' ? <AgentsPanel /> : view === 'knowledge' ? <>
          <div className="af-toolbar af-knowledge-toolbar"><div><small>工作空间 / 知识库</small><h1>知识库</h1></div><div className="af-toolbar-actions">{window.agentflowDesktop
            ? <button className="af-primary af-upload" onClick={() => void uploadFromDesktop()}><Upload size={16} /> 批量导入</button>
            : <label className="af-primary af-upload"><Upload size={16} /> 批量导入<input type="file" multiple accept=".pdf,.docx,.txt" onChange={e => { if (e.target.files?.length) void uploadFiles(e.target.files); e.target.value = '' }} /></label>}</div></div>
          {importProgress && <div className="af-import-progress"><div className="af-import-progress-bar"><div className={`af-import-progress-fill${importProgress.done < importProgress.total ? ' is-active' : ''}`} style={{ width: `${Math.round(importProgress.done / importProgress.total * 100)}%` }} /></div><span>{importProgress.stage ? `${importProgress.stage} · ` : ''}{importProgress.done}/{importProgress.total}{importProgress.failed > 0 ? `（${importProgress.failed} 失败）` : ''}</span></div>}
          <div className="af-knowledge"><div className="af-knowledge-nav"><SectionTitle action={<button title="新建目录" onClick={() => { setFolderName(''); setCreatingFolder(true) }}><FolderPlus size={16} /></button>}>文件夹</SectionTitle>{creatingFolder && <div className="af-new-folder"><input autoFocus value={folderName} onChange={e => setFolderName(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') void submitFolder(); if (e.key === 'Escape') setCreatingFolder(false) }} placeholder="目录名称" aria-label="目录名称" /><button onClick={() => void submitFolder()}>创建</button><button onClick={() => setCreatingFolder(false)}>取消</button></div>}<button className={!folderId ? 'active' : ''} onClick={() => setFolderId('')}><BookOpen size={16} /> 全部资料 <span>{allDocTotal}</span></button>{folders.map(folder => <div key={folder.id} className={`af-folder-row ${folderId === folder.id ? 'active' : ''}`}><button className="af-folder-name" onClick={() => setFolderId(folder.id)}><Folder size={16} /> {folder.name}<span>{folder.document_count || 0}</span></button><button className="af-folder-del" title="删除目录" onClick={() => askConfirm(`删除目录「${folder.name}」？目录下的资料会移到默认知识库。`, () => void run(() => api(`/folders/${folder.id}`, { method: 'DELETE' })))}><Trash2 size={13} /></button></div>)}</div>
            <div className="af-documents"><div className="af-documents-head"><div><strong>{folderId ? folders.find(f => f.id === folderId)?.name : '全部资料'}</strong><small>支持 PDF、DOCX 和 TXT；扫描版 PDF 可选 OCR</small></div><label>资料级别 <select value={uploadLevel} onChange={e => setUploadLevel(e.target.value)}>{ACCESS_LEVELS.map(level => <option key={level} value={level}>{ACCESS_LEVEL_LABELS[level]}</option>)}</select></label></div><div className="af-document-list">{visibleDocs.map(doc => <div className="af-document" key={doc.id}><div className="af-file-icon"><FileText size={19} /></div><div className="af-document-info"><strong className="af-doc-name" title="点击查看内容" onClick={() => void viewDocument(doc.id)}>{doc.name}</strong><small>{ACCESS_LEVEL_LABELS[doc.access_level] || doc.access_level}{doc.version && doc.version > 1 ? ` · v${doc.version}` : ''} · {(doc.updated_at || doc.created_at)?.slice(0, 16).replace('T', ' ')}</small></div><select aria-label="移动文件" value={doc.folder_id || ''} onChange={e => void run(() => api(`/documents/${doc.id}`, json('PATCH', { folder_id: e.target.value || null })))}><option value="">默认知识库</option>{folders.map(folder => <option value={folder.id} key={folder.id}>{folder.name}</option>)}</select><button title="重命名" onClick={() => askText('新文件名', doc.name, false, name => { if (name.trim()) void run(() => api(`/documents/${doc.id}`, json('PATCH', { name: name.trim() }))) })}><MoreHorizontal size={17} /></button><button title="删除" onClick={() => askConfirm(`删除 ${doc.name}？`, () => void run(() => api(`/documents/${doc.id}`, { method: 'DELETE' })))}><Trash2 size={17} /></button></div>)}{visibleDocs.length === 0 && <div className="af-empty-docs"><Upload size={24} /><strong>这里还没有资料</strong><span>上传文件后，Agent 就可以从中查找证据。</span></div>}</div>{documents.length < docTotal && <div className="af-load-more"><button onClick={() => void loadMoreDocuments()}>加载更多（已显示 {documents.length} / {docTotal}）</button></div>}</div></div>
        </> : <>
          <div className="af-conversation-head"><div><h1>{task ? task.goal : selected ? tasks.find(entry => entry.id === selected)?.goal || '正在打开对话…' : '新对话'}</h1></div><div className="af-conversation-actions">{task && <span className={`af-status ${task.status}`}><span className="af-state-dot" />{statusText[task.status] || task.status}</span>}<button title={inspectorOpen ? '隐藏详情' : '显示详情'} onClick={() => setInspectorOpen(!inspectorOpen)}>{inspectorOpen ? <PanelRightClose size={18} /> : <PanelRightOpen size={18} />}</button></div></div>
          <div className="af-main-tabs"><button className={conversationTab === 'conversation' ? 'active' : ''} onClick={() => setConversationTab('conversation')}>对话</button><button className={conversationTab === 'trace' ? 'active' : ''} onClick={() => setConversationTab('trace')}>轨迹</button><button className={tocOpen ? 'active' : ''} onClick={() => setTocOpen(!tocOpen)}>目录</button></div>
          {openingConversation ? <div className="af-conversation-loading" role="status">正在打开对话…</div> : conversationTab === 'trace' ? <TraceView events={events} /> : !task ? <div className="af-welcome"><div className="af-welcome-mark"><Sparkles size={28} /></div><h2>你的个人 Agent</h2></div> : <div className="af-conversation-scroll" onScroll={handleConversationScroll}>
            {messageRows.map(message => message.role === 'user'
              ? <div className="af-turn-block" id={`af-msg-${message.id}`} key={message.id}>
                  <div className="af-message user"><div className="af-bubble">{message.body}</div></div>
                  {message.turnIndex !== null && turns[message.turnIndex] && <TurnTrace events={turns[message.turnIndex]} />}
                </div>
              : <div className={`af-message assistant ${message.origin === 'proactive' ? 'proactive' : ''}`} key={message.id}>
                  {message.origin === 'proactive' && <div className="af-proactive-label"><Sparkles size={14} /> 主动更新</div>}
                  <div className="af-bubble af-markdown">{renderAnswer(message.body, openCitation)}</div>
                </div>)}
            {turns.slice(renderedTurns).map((turn, index) => <TurnTrace key={`extra-turn-${index}`} events={turn} />)}
            {!task.result && liveDraft && <div className="af-message assistant"><div className="af-bubble af-markdown">{renderAnswer(liveDraft, openCitation)}</div><button className="af-stop" title="停止生成" onClick={() => void run(() => api(`/tasks/${task.id}/pause`, { method: 'POST' }))}><Square size={14} /> 停止</button></div>}
            {!task.result && !liveDraft && ['queued', 'running', 'waiting_approval'].includes(task.status) && <div className="af-working"><span className="af-pulse" />{task.status === 'waiting_approval' ? '等待你确认执行计划' : '正在思考…'}{task.status === 'running' && <button className="af-stop" title="停止" onClick={() => void run(() => api(`/tasks/${task.id}/pause`, { method: 'POST' }))}><Square size={14} /> 停止</button>}</div>}
          </div>}
          {task && pendingQuestions && <QuestionCard key={pendingQuestions.id} pending={pendingQuestions} busy={busy} onAnswer={answerQuestions} />}
          {task && approvals.length > 0 && <div className="af-approval-banner">{approvals.map(a => <div className="af-approval-item" key={a.id}><div className="af-approval-info"><strong>请求授权 · {a.tool}</strong><small>{a.effect} 操作</small><pre>{a.arguments}</pre></div><div className="af-approval-actions"><button className="af-approve" onClick={() => void decideApproval(a.id, 'approved')}>批准</button><button className="af-deny" onClick={() => void decideApproval(a.id, 'denied')}>拒绝</button></div></div>)}</div>}
          {pending.length > 0 && <div className="af-pending-queue">{pending.map(message => <div className="af-pending-item" key={message.id}><span className="af-pending-body">{message.body}</span><button className="af-pending-edit" onClick={() => void editPendingMessage(message)}>编辑</button><button className="af-pending-del" onClick={() => void deletePendingMessage(message.id)}>删除</button></div>)}</div>}
          {task && task.plan.length > 0 && <div className="af-plan-banner"><button className="af-plan-banner-toggle" onClick={() => setPlanOpen(!planOpen)} aria-expanded={planOpen}><span className="af-plan-banner-label">执行计划 · {task.plan.length} 步</span><span className="af-plan-banner-progress">{Math.min(task.cursor + 1, task.plan.length)}/{task.plan.length}</span><ChevronDown size={13} className={planOpen ? 'open' : ''} /></button>{planOpen && <ol className="af-plan-banner-steps">{task.plan.map((step, i) => <li key={i} className={i < task.cursor ? 'done' : i === task.cursor ? 'current' : ''}><span>{i < task.cursor ? '✓' : i + 1}</span><p>{step}</p></li>)}</ol>}</div>}
          <div className="af-composer-shell" ref={composerShell}>
            {commandOpen && <ComposerCommands query={commandQuery} hasConversation={Boolean(task)} activeIndex={commandIndex} onSelect={id => void chooseCommand(id)} />}
            <div className="af-composer">
              <textarea
                ref={composerInput}
                aria-label="消息内容"
                value={task ? followUp : goal}
                onChange={e => { const value = e.target.value; task ? setFollowUp(value) : setGoal(value); setCommandOpen(value.startsWith('/')); setCommandIndex(0) }}
                placeholder={openingConversation ? '正在打开对话…' : task ? '继续聊，或补充要求…' : '发消息或创建任务，上传资料到知识库…'}
                onKeyDown={handleComposerKeyDown}
                disabled={busy || openingConversation || (task ? ['queued', 'waiting_approval'].includes(task.status) : false)}
              />
              <div className="af-composer-bottom">
                <div className="af-composer-leading">
                  <button type="button" className="af-composer-add" title="添加内容或打开指令" aria-label="添加内容或打开指令" aria-expanded={commandOpen} onClick={() => { setCommandOpen(!commandOpen); setCommandIndex(0); composerInput.current?.focus() }}><Plus size={20} /></button>
                  <input ref={uploadInput} className="af-composer-file" type="file" multiple accept=".pdf,.docx,.txt" onChange={e => { if (e.target.files?.length) void uploadFiles(e.target.files); e.target.value = '' }} />
                  <button type="button" className="af-composer-permission" onClick={() => void chooseCommand('permission')}><Shield size={16} />{permissionText[task?.permission_mode || permissionMode]}<ChevronDown size={14} /></button>
                </div>
                <div className="af-composer-trailing">
                  <label className="af-composer-select af-composer-mode"><select aria-label="对话模式" value={mode} onChange={e => setMode(e.target.value as 'auto' | 'agent' | 'chat' | 'task' | 'delegate')}><option value="auto">自动判断</option><option value="agent">个人 Agent</option><option value="chat">直接对话</option><option value="task">资料任务</option><option value="delegate">委派智能体</option></select><ChevronDown size={14} /></label>
                  <button className="af-send" title="发送" aria-label="发送" disabled={busy || openingConversation || commandOpen || !(task ? followUp.trim() : goal.trim()) || (task ? ['queued', 'waiting_approval'].includes(task.status) : false)} onClick={() => void (task ? submitFollowUp() : submitTask())}><ArrowUp size={22} /></button>
                </div>
              </div>
            </div>
            <div className="af-composer-meta"><span>回车发送 · Shift + 回车换行</span>{task && <span>{statusText[task.status] || task.status} · {events.length} 条轨迹</span>}</div>
          </div>
        </>}
      </main>
      {tocOpen && task && <aside className="af-toc"><div className="af-toc-head"><strong>目录</strong><span>{userTurns.length} 段</span><button title="关闭目录" onClick={() => setTocOpen(false)}>×</button></div><div className="af-toc-list">{userTurns.map((message, i) => <button key={message.id} className={activeTurnId === message.id ? 'active' : ''} onClick={() => scrollToTurn(message.id)}><span className="af-toc-index">{i + 1}</span><p>{message.body.slice(0, 42) || '(空)'}</p></button>)}{userTurns.length === 0 && <p className="af-toc-empty">暂无对话</p>}</div></aside>}
      {view === 'tasks' && inspectorOpen && <aside className="af-inspector"><div className="af-inspector-header"><strong>任务详情</strong><button onClick={() => setInspectorOpen(false)}><PanelRightClose size={17} /></button></div><div className="af-inspector-tabs"><button className={inspector === 'plan' ? 'active' : ''} onClick={() => setInspector('plan')}>计划</button><button className={inspector === 'sources' ? 'active' : ''} onClick={() => setInspector('sources')}>证据</button><button className={inspector === 'activity' ? 'active' : ''} onClick={() => setInspector('activity')}>轨迹</button></div>{task ? <div className="af-inspector-body">{inspector === 'plan' && (['chat', 'agent'].includes(task.route) ? <div className="af-inspector-empty">个人 Agent 的工具调用与任务委派可在轨迹中查看。</div> : <><SectionTitle>执行进度 <span>{task.cursor}/{task.plan.length}</span></SectionTitle><ol className="af-inspector-steps">{task.plan.map((step, i) => <li key={i} className={i < task.cursor ? 'done' : ''}><span>{i < task.cursor ? <Check size={13} /> : i + 1}</span><p>{step}</p></li>)}</ol><div className="af-inspector-actions">{task.status === 'running' && <button onClick={() => void run(() => api(`/tasks/${task.id}/pause`, { method: 'POST' }))}><CirclePause size={15} /> 暂停任务</button>}{['paused', 'failed'].includes(task.status) && <button onClick={() => void run(() => api(`/tasks/${task.id}/resume`, { method: 'POST' }))}><Play size={15} /> 恢复任务</button>}{task.status === 'waiting_approval' && <button className="primary" onClick={() => void run(() => api(`/tasks/${task.id}/approve-plan`, json('POST', {})))}><Check size={15} /> 确认计划</button>}{['waiting_approval', 'paused', 'failed'].includes(task.status) && <button onClick={() => askText('每行一个步骤', task.plan.join('\n'), true, value => { if (value.trim()) void run(() => api(`/tasks/${task.id}/reroute`, json('POST', { plan: value.split('\n').map(s => s.trim()).filter(Boolean), reason: '用户修改计划' }))) })}><LayoutPanelLeft size={15} /> 修改计划</button>}</div></>)}{inspector === 'sources' && <><SectionTitle>引用资料 <span>{sources.length}</span></SectionTitle>{sources.map((source, i) => <div className="af-source" key={i} title="点击定位到原文" onClick={() => void viewDocument(String(source.document_id || ''), { location: String(source.location), excerpt: String(source.excerpt || '') })}><FileText size={15} /><div><strong>{String(source.document)}</strong><small>{String(source.location)}</small><p>{String(source.excerpt || '')}</p></div></div>)}{sources.length === 0 && <p className="af-muted">检索结果会显示在这里。</p>}</>}{inspector === 'activity' && <><SectionTitle>执行轨迹 <span>{trace.filter(e => e.kind === 'agent_call' || e.kind === 'harness_step_started').length}</span></SectionTitle><TraceCompact events={events} /></>}</div> : <div className="af-inspector-empty"><Search size={22} /><span>选择任务后查看计划、证据和执行轨迹。</span></div>}</aside>}
    </div>
    {viewingDoc && <div className="af-doc-viewer-overlay" onMouseDown={event => { if (event.target === event.currentTarget) setViewingDoc(null) }}><div className="af-doc-viewer" role="dialog" aria-modal="true" aria-label={viewingDoc.name}><div className="af-doc-viewer-head"><div className="af-doc-viewer-title"><h2>{viewingDoc.name}</h2>{(viewingDoc.version !== undefined && viewingDoc.version > 1) && <span className="af-doc-version">v{viewingDoc.version}{viewingDoc.updated_at ? ` · 更新于 ${viewingDoc.updated_at.slice(0, 16).replace('T', ' ')}` : ''}</span>}<span className={`af-doc-version ${viewingDoc.original_ext ? '' : 'af-doc-parsed'}`}>{viewingDoc.original_ext ? '原件' : '解析文本'}</span></div><button onClick={() => setViewingDoc(null)}>关闭</button></div>{!viewingDoc.original_ext && <div className="af-doc-focus-bar af-doc-no-original"><FileText size={13} /> 该文档上传于早期版本、原件未保存，当前为解析文本（非原文件）。</div>}{viewingDoc.focus && <div className="af-doc-focus-bar"><FileText size={13} /> 证据定位：{viewingDoc.focus.location}{viewingDoc.focus.excerpt ? <span className="af-doc-focus-excerpt">「{viewingDoc.focus.excerpt.slice(0, 80)}」</span> : null}</div>}{viewingDoc.original_ext === '.pdf' ? <PdfViewer url={`/api/documents/${viewingDoc.id}/original`} initialPage={viewingDoc.focus ? pageNumberFromLocation(viewingDoc.focus.location) : null} fallbackText={viewingDoc.body} /> : viewingDoc.original_ext && ['.txt', '.md', '.markdown'].includes(viewingDoc.original_ext) ? (viewingDoc.focus ? <pre className="af-doc-viewer-body">{highlightBody(viewingDoc.originalText || viewingDoc.body, viewingDoc.focus.excerpt)}</pre> : <div className="af-doc-viewer-body af-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{viewingDoc.originalText || viewingDoc.body}</ReactMarkdown></div>) : (viewingDoc.focus ? <pre className="af-doc-viewer-body">{highlightBody(viewingDoc.body, viewingDoc.focus.excerpt)}</pre> : <div className="af-doc-viewer-body af-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{viewingDoc.body}</ReactMarkdown></div>)}</div></div>}
    {ask && <div className="af-ask-overlay" onMouseDown={event => { if (event.target === event.currentTarget) setAsk(null) }}><div className="af-ask-dialog" role="dialog" aria-modal="true"><h2>{ask.title}</h2>{!ask.confirm && (ask.multiline ? <textarea autoFocus value={ask.value} onChange={event => setAsk(previous => previous ? { ...previous, value: event.target.value } : previous)} onKeyDown={event => { if (event.key === 'Escape') setAsk(null) }} /> : <input autoFocus value={ask.value} onChange={event => setAsk(previous => previous ? { ...previous, value: event.target.value } : previous)} onKeyDown={event => { if (event.key === 'Enter') { ask.onOk(ask.value); setAsk(null) }; if (event.key === 'Escape') setAsk(null) }} />)}<div className="af-ask-actions"><button onClick={() => setAsk(null)}>取消</button><button className="primary" onClick={() => { ask.onOk(ask.value); setAsk(null) }}>{ask.confirm ? '确认' : '确定'}</button></div></div></div>}
    {newWorkspaceOpen && <NewWorkspaceDialog close={() => setNewWorkspaceOpen(false)} created={space => { setWorkspaces(previous => [...previous, space]); setWorkspaceId(space.id); selectConversation(null); setView('tasks'); setNewWorkspaceOpen(false) }} />}
    {commandDialog && <div className="af-command-overlay" onMouseDown={event => { if (event.target === event.currentTarget) setCommandDialog(null) }}>
      <form className="af-command-dialog" role="dialog" aria-modal="true" aria-label={{ goal: '长期目标', feedback: '会话反馈', permission: '权限设置', model: '模型选择' }[commandDialog]}
        onSubmit={event => { event.preventDefault(); void saveCommandDialog() }} onKeyDown={event => { if (event.key === 'Escape') setCommandDialog(null) }}>
        <div className="af-command-dialog-head"><h2>{{ goal: '长期目标', feedback: '会话反馈', permission: '权限设置', model: '模型选择' }[commandDialog]}</h2><button type="button" onClick={() => setCommandDialog(null)}>关闭</button></div>
        {commandDialog === 'goal' && <label>任务目标<textarea autoFocus value={commandDraft} onChange={event => setCommandDraft(event.target.value)} placeholder="写下这段会话需要长期推进的目标" /></label>}
        {commandDialog === 'feedback' && <><label>评价<select value={feedbackRating} onChange={event => setFeedbackRating(event.target.value)}><option value="">不选择</option><option value="positive">有帮助</option><option value="negative">需要改进</option></select></label><label>反馈内容<textarea autoFocus value={commandDraft} onChange={event => setCommandDraft(event.target.value)} placeholder="告诉 Agent 哪些地方做得好，或需要改进" /></label></>}
        {commandDialog === 'permission' && <><label>执行权限<select value={permissionPreset} onChange={event => setPermissionPreset(event.target.value as PermissionMode)}><option value="read_only">只读模式</option><option value="ask">写入需确认</option><option value="full">完全权限（写入无需逐次确认）</option></select></label><label>可使用的资料级别<select value={permissionLevel} onChange={event => setPermissionLevel(event.target.value)}>{ACCESS_LEVELS.map(level => <option key={level} value={level}>{ACCESS_LEVEL_LABELS[level]}</option>)}</select></label><label className="af-command-check"><input type="checkbox" checked={permissionApproval} onChange={event => setPermissionApproval(event.target.checked)} />执行计划前先确认</label></>}
        {commandDialog === 'model' && <label>模型 ID<input autoFocus list="af-model-choices" value={commandDraft} onChange={event => setCommandDraft(event.target.value)} placeholder="输入模型 ID" /><datalist id="af-model-choices">{modelChoices.map(name => <option value={name} key={name} />)}</datalist><small>使用当前模型服务中可用的模型 ID。</small></label>}
        <div className="af-command-dialog-actions"><button type="button" onClick={() => setCommandDialog(null)}>取消</button><button type="submit" className="primary" disabled={busy || ((commandDialog === 'goal' || commandDialog === 'model') && !commandDraft.trim()) || (commandDialog === 'feedback' && !feedbackRating && !commandDraft.trim())}>保存</button></div>
      </form>
    </div>}
  </div>
}
