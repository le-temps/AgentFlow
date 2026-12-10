import { useMemo, useState } from 'react'
import { BrainCircuit, ChevronDown, Search, Terminal } from 'lucide-react'
import type { TraceEvent } from './api'

type EventData = TraceEvent & { data: Record<string, unknown> }

type TraceNode =
  | { type: 'turn'; index: number; time: string }
  | { type: 'route'; route: string; reason: string }
  | { type: 'worker'; worker: string; background: boolean; jobId: string }
  | { type: 'call'; agent: string; model: string; input: string; output: string; duration: number | null; error: string | null; sources: Record<string, unknown>[] }
  | { type: 'plan'; steps: string[] }
  | { type: 'marker'; label: string; tone: 'info' | 'warn' | 'ok' | 'error'; detail?: string }

const ROLE_LABELS: Record<string, string> = {
  router: '路由', assistant: '助手', planner: '规划', researcher: '检索', writer: '写作', reviewer: '审校',
}

const TOOL_LABELS: Record<string, string> = {
  run_command: '执行命令', write_document: '写入文件', save_note: '保存笔记',
  read_document: '读取文件', list_files: '查看文件', glob: '查找文件', grep: '搜索文件',
  web_search: '搜索网页', web_fetch: '读取网页', deliver_file: '交付文件',
}

function callLabel(agent: string) {
  if (!agent.startsWith('tool:')) return ROLE_LABELS[agent] || agent
  const name = agent.slice(5)
  return `${TOOL_LABELS[name] || '工具调用'} · ${name}`
}

function localTime(value?: string): string {
  return value ? new Date(`${value.replace(' ', 'T')}Z`).toLocaleTimeString('zh-CN', { hour12: false }) : ''
}

function tryJson(text: string): unknown {
  let t = text.trim()
  if (t.startsWith('```')) t = t.replace(/^```(?:json)?\s*/i, '').replace(/```\s*$/, '')
  try { return JSON.parse(t) } catch { return null }
}

function parseEvents(events: TraceEvent[]): EventData[] {
  return events.map(event => {
    try { return { ...event, data: JSON.parse(event.payload) as Record<string, unknown> } }
    catch { return { ...event, data: {} } }
  })
}

function summarize(node: Extract<TraceNode, { type: 'call' }>): string {
  if (node.error) return '调用失败'
  const out = node.output.trim()
  switch (node.agent) {
    case 'researcher': return node.sources.length ? `${node.sources.length} 条来源` : '未检索到来源'
    case 'writer': return `草稿 · ${out.length} 字`
    case 'planner': {
      const value = tryJson(out)
      return Array.isArray(value) ? `${value.length} 步计划` : '生成计划'
    }
    case 'reviewer': {
      const value = tryJson(out) as { approved?: boolean; follow_up_query?: string } | null
      if (value && typeof value.approved === 'boolean') {
        return value.approved ? '审核通过' : (value.follow_up_query ? '要求补查' : '审核未通过')
      }
      return '审核'
    }
    case 'router': return '判断路由'
    case 'assistant': return `回复 · ${out.length} 字`
    default: return out ? `输出 · ${out.length} 字` : '运行中…'
  }
}

function buildTraceNodes(events: EventData[]): TraceNode[] {
  const nodes: TraceNode[] = []
  const toolNodes = new Map<string, Extract<TraceNode, { type: 'call' }>>()
  let turn = 0
  let i = 0
  while (i < events.length) {
    const event = events[i]
    const d = event.data
    switch (event.kind) {
      case 'turn_started':
        turn += 1
        nodes.push({ type: 'turn', index: turn, time: localTime(event.created_at) })
        break
      case 'route_selected':
        nodes.push({ type: 'route', route: String(d.route || ''), reason: String(d.reason || '') })
        break
      case 'worker_dispatched':
        nodes.push({ type: 'worker', worker: String(d.worker || ''), background: Boolean(d.background), jobId: String(d.job_id || '') })
        break
      case 'harness_step_started':
        nodes.push({ type: 'marker', label: `模型步骤 ${Number(d.step || 0) + 1}`, tone: 'info' })
        break
      case 'tool_call': {
        const node: Extract<TraceNode, { type: 'call' }> = {
          type: 'call', agent: `tool:${String(d.tool || '')}`, model: '',
          input: String(d.arguments || ''), output: '', duration: null, error: null, sources: [],
        }
        toolNodes.set(String(d.call_id || ''), node)
        nodes.push(node)
        break
      }
      case 'tool_result': {
        const node = toolNodes.get(String(d.call_id || ''))
        if (node) {
          node.output = d.result === undefined ? '' : JSON.stringify(d.result, null, 2)
          node.error = d.error ? String(d.error) : null
        }
        break
      }
      case 'worker_completed':
        nodes.push({ type: 'marker', label: `${String(d.worker || 'Worker')} 已完成`, tone: 'ok', detail: String(d.job_id || '') })
        break
      case 'worker_failed':
        nodes.push({ type: 'marker', label: `${String(d.worker || 'Worker')} 失败`, tone: 'error', detail: String(d.error || '') })
        break
      case 'agent_call': {
        const agent = String(d.agent || '')
        let output = ''
        let duration: number | null = null
        let error: string | null = null
        let sources: Record<string, unknown>[] = []
        let j = i + 1
        while (j < events.length) {
          const next = events[j]
          if (next.kind === 'agent_result' && next.data.agent === agent) {
            output = String(next.data.output || '')
            duration = typeof next.data.duration_ms === 'number' ? next.data.duration_ms as number : null
            sources = Array.isArray(next.data.sources) ? next.data.sources as Record<string, unknown>[] : []
            i = j
            break
          }
          if (next.kind === 'agent_error' && next.data.agent === agent) {
            error = String(next.data.error || '')
            duration = typeof next.data.duration_ms === 'number' ? next.data.duration_ms as number : null
            i = j
            break
          }
          if (next.kind === 'agent_call' || next.kind === 'turn_started') break
          j += 1
        }
        nodes.push({
          type: 'call', agent, model: String(d.model || ''), input: String(d.input || ''),
          output, duration, error, sources,
        })
        break
      }
      case 'plan':
        nodes.push({ type: 'plan', steps: Array.isArray(d.steps) ? d.steps as string[] : [] })
        break
      case 'degraded':
        nodes.push({ type: 'marker', label: '降级', tone: 'warn', detail: `${d.agent || ''} ${d.reason || ''}`.trim() })
        break
      case 'citation_rejected':
        nodes.push({
          type: 'marker', label: '引用校验未通过', tone: 'error',
          detail: Array.isArray(d.invalid) && (d.invalid as unknown[]).length > 0
            ? `虚构引用 ${JSON.stringify(d.invalid)}` : '缺少引用',
        })
        break
      case 'step_completed':
        nodes.push({ type: 'marker', label: `步骤 ${d.index !== undefined ? Number(d.index) + 1 : ''} 完成`, tone: 'ok', detail: String(d.step || '') })
        break
      case 'approval_required':
        nodes.push({ type: 'marker', label: '等待计划确认', tone: 'info' })
        break
      case 'plan_approved':
        nodes.push({ type: 'marker', label: '计划已确认', tone: 'ok' })
        break
      case 'rerouted':
      case 'replanned':
        nodes.push({ type: 'marker', label: '重新规划', tone: 'info', detail: String(d.reason || '') })
        break
      case 'paused':
        nodes.push({ type: 'marker', label: '已暂停', tone: 'warn' })
        break
      case 'resumed':
        nodes.push({ type: 'marker', label: '已恢复', tone: 'info' })
        break
      case 'completed':
        nodes.push({ type: 'marker', label: '完成', tone: 'ok' })
        break
      case 'failed':
        nodes.push({ type: 'marker', label: '失败', tone: 'error', detail: String(d.error || '') })
        break
      default:
        break
    }
    i += 1
  }
  return nodes
}

function CallStep({ node }: { node: Extract<TraceNode, { type: 'call' }> }) {
  const [open, setOpen] = useState(false)
  const isTool = node.agent.startsWith('tool:')
  const label = callLabel(node.agent)
  const status = node.error ? 'err' : (node.output || node.duration !== null) ? 'ok' : 'run'
  const summary = summarize(node)
  const hasBody = Boolean(node.input || node.output || node.sources.length || node.error)
  return (
    <div className={`af-call ${isTool ? 'af-call-tool' : 'af-call-reasoning'}`}>
      <button className="af-call-head" onClick={() => setOpen(!open)} disabled={!hasBody}>
        {isTool ? <Terminal size={14} className="af-call-kind-icon" aria-label="工具调用" /> : <BrainCircuit size={14} className="af-call-kind-icon" aria-label="模型分析" />}
        <span className={`af-call-status ${status}`} />
        <span className="af-call-kind-label">{isTool ? '工具' : '思考'}</span>
        <span className="af-call-role">{label}</span>
        <span className="af-call-summary">{summary}</span>
        {node.model && <span className="af-call-model">{node.model}</span>}
        {node.duration !== null && <span className="af-call-dur">{node.duration}ms</span>}
        {hasBody && <ChevronDown size={13} className={`af-call-chev ${open ? 'open' : ''}`} />}
      </button>
      {open && hasBody && (
        <div className="af-call-body">
          {node.input && <div className="af-call-io"><div className="af-call-io-label">输入</div><pre>{node.input}</pre></div>}
          {node.output && <div className="af-call-io"><div className="af-call-io-label">输出</div><pre>{node.output}</pre></div>}
          {node.sources.length > 0 && (
            <div className="af-call-io">
              <div className="af-call-io-label">来源 {node.sources.length}</div>
              {node.sources.map((source, idx) => (
                <div className="af-call-source" key={idx}>
                  [{String(source.document)} · {String(source.location)}] {String(source.excerpt ?? source.body ?? '')}
                </div>
              ))}
            </div>
          )}
          {node.error && <div className="af-call-io"><div className="af-call-io-label">错误</div><pre className="err">{node.error}</pre></div>}
        </div>
      )}
    </div>
  )
}

function PlanStep({ steps }: { steps: string[] }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="af-trace-plan">
      <button className="af-trace-plan-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span>执行计划 · {steps.length} 步</span>
        <ChevronDown size={13} className={`af-call-chev ${open ? 'open' : ''}`} />
      </button>
      {open && <ol>{steps.map((step, j) => <li key={j}>{step}</li>)}</ol>}
    </div>
  )
}

function nodeText(node: TraceNode): string {
  switch (node.type) {
    case 'call': return `${callLabel(node.agent)} ${node.input} ${node.output} ${node.model}`
    case 'route': return `${node.route} ${node.reason}`
    case 'worker': return node.worker
    case 'plan': return node.steps.join(' ')
    case 'marker': return `${node.label} ${node.detail || ''}`
    case 'turn': return ''
  }
}

function TraceNodeItem({ node }: { node: TraceNode }) {
  switch (node.type) {
    case 'turn':
      return null
    case 'route':
      return <div className="af-trace-route"><strong>路由</strong>{node.route}{node.reason && <small>{node.reason}</small>}</div>
    case 'worker':
      return <div className="af-trace-worker"><strong>子调用</strong>{node.worker}{node.background && <small>后台</small>}</div>
    case 'call':
      return <CallStep node={node} />
    case 'plan':
      return <PlanStep steps={node.steps} />
    case 'marker':
      return <div className={`af-trace-marker ${node.tone}`}><span className="af-trace-marker-dot" /><strong>{node.label}</strong>{node.detail && <small>{node.detail}</small>}</div>
  }
}

export function TraceView({ events }: { events: TraceEvent[] }) {
  const [query, setQuery] = useState('')
  const nodes = useMemo(() => buildTraceNodes(parseEvents(events)), [events])
  const term = query.trim().toLowerCase()
  const visible = useMemo(() => nodes.filter(node => !term || nodeText(node).toLowerCase().includes(term)), [nodes, term])
  const callCount = nodes.filter(node => node.type === 'call').length
  return (
    <div className="af-trace-scroll">
      <div className="af-trace-toolbar">
        <div className="af-trace-search"><Search size={15} /><input value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索轨迹" aria-label="搜索轨迹" /></div>
        <span className="af-trace-count">{callCount} 次调用</span>
      </div>
      <div className="af-trace-tree">
        {visible.map((node, i) => <TraceNodeItem key={i} node={node} />)}
        {visible.length === 0 && <div className="af-trace-empty">没有匹配的执行记录</div>}
      </div>
    </div>
  )
}

export function TraceCompact({ events }: { events: TraceEvent[] }) {
  const nodes = buildTraceNodes(parseEvents(events))
  const calls = nodes.filter((n): n is Extract<TraceNode, { type: 'call' }> => n.type === 'call')
  return (
    <div className="af-trace-compact">
      {calls.map((node, i) => (
        <div className="af-trace-compact-row" key={i}>
          <span className={`af-call-status ${node.error ? 'err' : node.output ? 'ok' : 'run'}`} />
          <strong>{callLabel(node.agent)}</strong>
          <span className="af-trace-compact-summary">{summarize(node)}</span>
          {node.duration !== null && <small>{node.duration}ms</small>}
        </div>
      ))}
      {calls.length === 0 && <div className="af-trace-empty">无执行记录</div>}
    </div>
  )
}

export function splitTurns(events: TraceEvent[]): TraceEvent[][] {
  const turns: TraceEvent[][] = []
  let current: TraceEvent[] = []
  for (const event of events) {
    if (event.kind === 'turn_started') {
      if (current.length > 0) turns.push(current)
      current = [event]
    } else if (current.length > 0) {
      current.push(event)
    }
  }
  if (current.length > 0) turns.push(current)
  return turns
}

export function TurnTrace({ events }: { events: TraceEvent[] }) {
  const [open, setOpen] = useState(false)
  const nodes = buildTraceNodes(parseEvents(events))
  const calls = nodes.filter((n): n is Extract<TraceNode, { type: 'call' }> => n.type === 'call')
  if (calls.length === 0) return null
  const summary = calls.map(c => callLabel(c.agent)).join(' → ')
  const finished = events.some(e => e.kind === 'completed' || e.kind === 'failed' || e.kind === 'turn_completed')
  const seconds = events.length > 1 ? Math.max(0, Math.round((Date.parse(`${events[events.length - 1].created_at.replace(' ', 'T')}Z`) - Date.parse(`${events[0].created_at.replace(' ', 'T')}Z`)) / 1000)) : 0
  const elapsed = `${Math.floor(seconds / 60)}分${seconds % 60}秒`
  return (
    <div className="af-turn-trace">
      <button className="af-turn-trace-toggle" onClick={() => setOpen(!open)}>
        <span className="af-turn-trace-label">{finished ? `已完成，用时 ${elapsed}` : '正在执行'}</span>
        <ChevronDown size={13} className={open ? 'open' : ''} />
        <span className="af-turn-trace-summary">{summary}</span>
        <span className="af-turn-trace-count">{calls.length} 次调用</span>
      </button>
      {open && (
        <div className="af-turn-trace-body">
          <div className="af-trace-section-caption">{finished ? '已完成分析' : '执行记录'}</div>
          {nodes.map((node, i) => {
            if (node.type === 'call') return <CallStep key={i} node={node} />
            if (node.type === 'marker') return <div className={`af-trace-marker ${node.tone}`} key={i}><span className="af-trace-marker-dot" /><strong>{node.label}</strong>{node.detail && <small>{node.detail}</small>}</div>
            if (node.type === 'plan') return <div className="af-trace-plan" key={i}><div className="af-trace-plan-head">执行计划</div><ol>{node.steps.map((step, j) => <li key={j}>{step}</li>)}</ol></div>
            return null
          })}
        </div>
      )}
    </div>
  )
}
