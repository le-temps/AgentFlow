import { useCallback, useEffect, useMemo, useState } from 'react'
import { Activity, ArrowRight, BookOpen, CheckCircle2, ChevronRight, CirclePause, FileText, Folder, LayoutDashboard, LoaderCircle, MessageSquareText, Play, Plus, Send, Trash2, UploadCloud, XCircle } from 'lucide-react'
import { api, getDocuments, getEvents, getFolders, getTask, getTasks, json, type Document, type Folder as FolderType, type Task, type TaskSummary, type TraceEvent } from './api'

type View = 'tasks' | 'knowledge'
type ParsedEvent = TraceEvent & { data: Record<string, unknown> }
const statusLabel: Record<string, string> = { queued: '等待中', running: '执行中', waiting_approval: '等待计划确认', paused: '已暂停', failed: '失败', completed: '已完成' }

function formatTime(value: string) { return value?.replace('T', ' ').slice(0, 16) || '' }
function parseEvents(events: TraceEvent[]): ParsedEvent[] { return events.map(e => { try { return { ...e, data: JSON.parse(e.payload) as Record<string, unknown> } } catch { return { ...e, data: {} } } }) }

export default function App() {
  const [view, setView] = useState<View>('tasks')
  const [tasks, setTasks] = useState<TaskSummary[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [task, setTask] = useState<Task | null>(null)
  const [events, setEvents] = useState<TraceEvent[]>([])
  const [folders, setFolders] = useState<FolderType[]>([])
  const [documents, setDocuments] = useState<Document[]>([])
  const [goal, setGoal] = useState('')
  const [requireApproval, setRequireApproval] = useState(false)
  const [followUp, setFollowUp] = useState('')
  const [newFolder, setNewFolder] = useState('')
  const [folderId, setFolderId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const refreshLists = useCallback(async () => {
    const [newTasks, newFolders, newDocuments] = await Promise.all([getTasks(), getFolders(), getDocuments()])
    setTasks(newTasks); setFolders(newFolders); setDocuments(newDocuments)
  }, [])
  const refreshTask = useCallback(async (id: string) => {
    const [newTask, newEvents] = await Promise.all([getTask(id), getEvents(id)])
    setTask(newTask); setEvents(newEvents)
  }, [])
  useEffect(() => { refreshLists().catch(e => setError(String(e))) }, [refreshLists])
  useEffect(() => {
    if (!selected) return
    refreshTask(selected).catch(e => setError(String(e)))
    const stream = new EventSource(`/api/tasks/${selected}/stream`)
    let timer: number | undefined
    stream.addEventListener('update', () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => { refreshTask(selected).catch(e => setError(String(e))); getTasks().then(setTasks).catch(() => {}) }, 150)
    })
    return () => { window.clearTimeout(timer); stream.close() }
  }, [selected, refreshTask])

  const trace = useMemo(() => parseEvents(events), [events])
  const liveDraft = useMemo(() => {
    const currentTurn = trace.reduce((last, e, i) => e.kind === 'task_created' || e.kind === 'resumed' ? i : last, -1)
    return trace.slice(currentTurn + 1).filter(e => e.kind === 'draft_delta').map(e => String(e.data.text || '')).join('')
  }, [trace])
  const citations = useMemo(() => trace.filter(e => e.kind === 'agent_completed' && e.data.agent === 'researcher').flatMap(e => Array.isArray(e.data.sources) ? e.data.sources as Record<string, unknown>[] : []), [trace])
  const uniqueCitations = useMemo(() => Array.from(new Map(citations.map(c => [`${c.document_id}:${c.location}`, c])).values()), [citations])

  async function run(action: () => Promise<unknown>) { setBusy(true); setError(''); try { await action(); await refreshLists(); if (selected) await refreshTask(selected) } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) } }
  function openTask(id: string) { setView('tasks'); setSelected(id) }

  return <div className="shell">
    <aside className="sidebar">
      <div className="brand"><div className="brand-mark"><Activity size={21} /></div><div><strong>AgentFlow</strong><small>个人智能体工作台</small></div></div>
      <nav><button className={view === 'tasks' ? 'nav active' : 'nav'} onClick={() => setView('tasks')}><LayoutDashboard size={18} /> 任务工作台</button><button className={view === 'knowledge' ? 'nav active' : 'nav'} onClick={() => setView('knowledge')}><BookOpen size={18} /> 知识库</button></nav>
      <div className="sidebar-label">最近任务 <span>{tasks.length}</span></div>
      <div className="task-list">{tasks.map(t => <button key={t.id} className={selected === t.id && view === 'tasks' ? 'task-link selected' : 'task-link'} onClick={() => openTask(t.id)}><span className={`status-dot ${t.status}`} /><span className="truncate">{t.goal}</span></button>)}{!tasks.length && <p className="muted side-empty">还没有任务</p>}</div>
      <div className="sidebar-footer">本地工作区 · 数据自动保存</div>
    </aside>
    <div className="workspace">
      <header className="topbar"><div className="breadcrumb">工作区 <ChevronRight size={14} /> {view === 'knowledge' ? '知识库' : task ? '任务详情' : '任务总览'}</div><span className="top-tag">P0 工作台</span></header>
      <main className="main">
        {error && <div className="error"><XCircle size={18} /><span>{error}</span><button onClick={() => setError('')}>关闭</button></div>}
        {view === 'knowledge' ? <>
          <div className="page-title"><div><span className="eyebrow">KNOWLEDGE BASE</span><h1>知识库</h1><p>为智能体提供可追溯的资料与上下文。</p></div><span className="count-pill">{documents.length} 份文件</span></div>
          <div className="knowledge-grid"><section className="card"><h2><Folder size={19} /> 知识库目录</h2><form className="inline-form" onSubmit={e => { e.preventDefault(); if (!newFolder.trim()) return; run(async () => { await api('/folders', json('POST', { name: newFolder.trim() })); setNewFolder('') }) }}><input value={newFolder} onChange={e => setNewFolder(e.target.value)} placeholder="新建知识库" /><button disabled={busy}><Plus size={17} /></button></form><div className="folder-list"><button className={!folderId ? 'folder-item active' : 'folder-item'} onClick={() => setFolderId('')}><Folder size={16} /> 全部文件 <span>{documents.length}</span></button>{folders.map(f => <button key={f.id} className={folderId === f.id ? 'folder-item active' : 'folder-item'} onClick={() => setFolderId(f.id)}><Folder size={16} /> {f.name}<span>{documents.filter(d => d.folder_id === f.id).length}</span></button>)}</div></section>
          <section className="card"><h2><UploadCloud size={19} /> 上传文件</h2><p className="muted">支持 PDF、Word DOCX 和 TXT；上传后可用于任务检索。</p><label className="upload-zone"><UploadCloud size={28} /><strong>选择要上传的文件</strong><span>PDF · DOCX · TXT</span><input type="file" accept=".pdf,.docx,.txt" disabled={busy} onChange={e => { const file = e.target.files?.[0]; if (!file) return; run(async () => { const form = new FormData(); form.append('file', file); form.append('folder_id', folderId); await api('/documents', { method: 'POST', body: form }) }); e.target.value = '' }} /></label></section></div>
          {folderId && <section className="folder-actions"><span>当前目录：{folders.find(f => f.id === folderId)?.name}</span><button className="secondary" onClick={() => { const name = prompt('目录新名称', folders.find(f => f.id === folderId)?.name); if (name) run(() => api(`/folders/${folderId}`, json('PATCH', { name }))) }}>重命名目录</button><button className="secondary" onClick={() => { if (confirm('删除目录？文件会移到默认知识库。')) run(async () => { await api(`/folders/${folderId}`, { method: 'DELETE' }); setFolderId('') }) }}>删除目录</button></section>}
          <section className="card document-card"><div className="section-head"><h2><FileText size={19} /> 文件列表</h2><span>{folderId ? folders.find(f => f.id === folderId)?.name : '全部知识库'}</span></div>{documents.filter(d => !folderId || d.folder_id === folderId).map(d => <div className="document-row" key={d.id}><div className="file-icon"><FileText size={18} /></div><div className="file-info"><strong>{d.name}</strong><small>{folders.find(f => f.id === d.folder_id)?.name || '默认知识库'} · {formatTime(d.created_at)}</small></div><select aria-label="移动文件" value={d.folder_id || ''} onChange={e => run(() => api(`/documents/${d.id}`, json('PATCH', { folder_id: e.target.value || null })))}><option value="">默认知识库</option>{folders.map(f => <option value={f.id} key={f.id}>{f.name}</option>)}</select><button className="icon-button" title="重命名" onClick={() => { const name = prompt('新文件名', d.name); if (name) run(() => api(`/documents/${d.id}`, json('PATCH', { name }))) }}><FileText size={17} /></button><button className="icon-button danger" title="删除文件" onClick={() => { if (confirm(`删除 ${d.name} 及检索索引？`)) run(() => api(`/documents/${d.id}`, { method: 'DELETE' })) }}><Trash2 size={17} /></button></div>)}{!documents.length && <div className="empty-inline">尚未上传文件</div>}</section>
        </> : <>
          <div className="page-title"><div><span className="eyebrow">AGENT WORKSPACE</span><h1>{task ? '任务详情' : '让目标持续向前'}</h1><p>{task ? '查看计划、执行轨迹与证据，随时介入。' : '交代一个目标，工作台会规划、委派、核查并交付结果。'}</p></div>{task && <button className="secondary" onClick={() => setSelected(null)}><Plus size={17} /> 新任务</button>}</div>
          {!task && <section className="card composer"><div className="composer-label"><MessageSquareText size={18} /> 创建任务</div><form onSubmit={e => { e.preventDefault(); if (!goal.trim()) return; run(async () => { const created = await api<{id:string}>('/tasks', json('POST', { goal: goal.trim(), require_plan_approval: requireApproval })); setGoal(''); setSelected(created.id) }) }}><textarea value={goal} onChange={e => setGoal(e.target.value)} placeholder="例如：根据知识库中的资料，梳理项目风险，给出有出处的建议，并指出信息缺口…" /><label className="approval-toggle"><input type="checkbox" checked={requireApproval} onChange={e => setRequireApproval(e.target.checked)} /> 执行前先确认计划</label><div className="composer-footer"><span>Planner → Researcher → Writer → Reviewer</span><button disabled={busy || !goal.trim()}>开始任务 <ArrowRight size={17} /></button></div></form></section>}
          {task && <><section className="card task-header"><div className="task-header-top"><span className={`badge ${task.status}`}>{task.status === 'running' && <LoaderCircle size={14} className="spin" />}{statusLabel[task.status] || task.status}</span><span className="muted">创建于 {formatTime(task.created_at)}</span></div><h2>{task.goal}</h2><div className="task-actions"><button className="secondary" disabled={busy || task.status !== 'running'} onClick={() => run(() => api(`/tasks/${task.id}/pause`, { method: 'POST' }))}><CirclePause size={16} /> 暂停</button><button className="secondary" disabled={busy || !['paused','failed'].includes(task.status)} onClick={() => run(() => api(`/tasks/${task.id}/resume`, { method: 'POST' }))}><Play size={16} /> 恢复</button>{task.status === 'waiting_approval' && <button className="secondary" disabled={busy} onClick={() => run(() => api(`/tasks/${task.id}/approve-plan`, json('POST', {})))}><CheckCircle2 size={16} /> 确认计划</button>}{['waiting_approval','paused','failed'].includes(task.status) && <button className="secondary" disabled={busy} onClick={() => { const revised = prompt('每行一个步骤', task.plan.join('\n')); if (revised?.trim()) run(() => api(`/tasks/${task.id}/reroute`, json('POST', { plan: revised.split('\n').map(x => x.trim()).filter(Boolean), reason: '用户修改计划' }))) }}>修改计划</button>}</div></section>
            <div className="detail-grid"><div className="detail-main"><section className="card"><div className="section-head"><h2>执行计划</h2><span>{task.cursor}/{task.plan.length} 步完成</span></div>{task.plan.length ? <ol className="steps">{task.plan.map((step, i) => <li key={i}><span className={i < task.cursor ? 'step-icon done' : 'step-icon'}>{i < task.cursor ? <CheckCircle2 size={18} /> : i + 1}</span><span>{step}</span></li>)}</ol> : <p className="muted">等待 Planner 生成计划…</p>}</section>
              <section className="card"><div className="section-head"><h2>交付结果</h2><span>{task.result ? '已生成' : liveDraft ? '草稿流式输出中' : '执行中'}</span></div><div className="result">{task.result || liveDraft || <span className="muted">智能体正在处理任务，结果将在审核后显示。</span>}</div></section>
              <section className="card"><h2>继续任务</h2><form className="follow-form" onSubmit={e => { e.preventDefault(); if (!followUp.trim()) return; run(async () => { await api(`/tasks/${task.id}/messages`, json('POST', { goal: followUp.trim() })); setFollowUp('') }) }}><input value={followUp} onChange={e => setFollowUp(e.target.value)} placeholder="补充要求或继续追问…" disabled={busy || ['running','queued','waiting_approval'].includes(task.status)} /><button disabled={busy || !followUp.trim() || ['running','queued','waiting_approval'].includes(task.status)}><Send size={17} /></button></form></section></div>
            <div className="detail-side"><section className="card"><div className="section-head"><h2>证据与引用</h2><span>{uniqueCitations.length} 条</span></div>{uniqueCitations.length ? uniqueCitations.map((c, i) => <div className="citation" key={i}><div><FileText size={16} /><strong>{String(c.document)}</strong></div><small>{String(c.location)}</small><p>{String(c.excerpt)}</p></div>) : <p className="muted">检索到的来源会显示在这里。</p>}</section><section className="card"><div className="section-head"><h2>执行轨迹</h2><span>{trace.length} 条事件</span></div><div className="timeline">{trace.slice().reverse().map(e => <div className="trace-item" key={e.id}><span className="trace-point" /><strong>{e.kind.replaceAll('_',' ')}</strong><small>{String(e.data.agent || '')} · {formatTime(e.created_at)}</small>{e.kind === 'failed' && <p className="trace-error">{String(e.data.error || '')}</p>}{e.kind === 'replanned' && <p>{String(e.data.reason || '')}</p>}</div>)}</div></section></div></div>
          </>}
        </>}
      </main>
    </div>
  </div>
}
