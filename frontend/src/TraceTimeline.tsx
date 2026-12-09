import { useMemo, useState } from 'react'
import { Search } from 'lucide-react'
import type { TraceEvent } from './api'

type Row = { id: number; kind: 'turn' | 'user' | 'assistant' | 'tool' | 'context' | 'status'; label: string; text: string; time: string; turn: number; step: number }

function payload(event: TraceEvent): Record<string, unknown> {
  try { return JSON.parse(event.payload) as Record<string, unknown> } catch { return {} }
}

function preview(value: unknown): string {
  if (typeof value === 'string') return value
  if (value == null) return ''
  return JSON.stringify(value)
}

function rowsFor(events: TraceEvent[]): Row[] {
  let turn = 0
  let step = 0
  const results = new Map<string, string>()
  for (const event of events) if (event.kind === 'tool_result') {
    const d = payload(event)
    results.set(String(d.call_id || ''), preview(d.error || d.result))
  }
  const rows: Row[] = []
  for (const event of events) {
    const d = payload(event)
    const time = event.created_at.slice(11, 19)
    let kind: Row['kind'] | null = null
    let label = ''
    let text = ''
    if (event.kind === 'turn_started') { turn++; step = 0; kind = 'turn'; label = `第 ${turn} 轮`; text = `开始于 ${time}` }
    else if (event.kind === 'task_created') { kind = 'user'; label = '用户'; text = preview(d.goal) }
    else if (event.kind === 'harness_step_started') { step++; kind = 'context'; label = '上下文'; text = `模型步骤 ${step}` }
    else if (event.kind === 'tool_call') {
      kind = 'tool'; label = '工具'
      text = `${preview(d.tool)}  ${preview(d.arguments)}${results.has(String(d.call_id || '')) ? `  →  ${results.get(String(d.call_id || ''))}` : ''}`
    } else if (event.kind === 'agent_call') { kind = 'assistant'; label = '助手'; text = `${preview(d.agent)}  ${preview(d.input)}` }
    else if (event.kind === 'agent_result' || event.kind === 'agent_completed') { kind = 'assistant'; label = '助手'; text = preview(d.output) }
    else if (event.kind === 'route_selected') { kind = 'context'; label = '上下文'; text = `路由：${preview(d.route)}  ${preview(d.reason)}` }
    else if (event.kind === 'worker_dispatched') { kind = 'tool'; label = '子调用'; text = `${preview(d.worker)}  ${preview(d.input)}` }
    else if (event.kind === 'worker_completed') { kind = 'assistant'; label = '助手'; text = preview(d.output || d.worker) }
    else if (event.kind === 'completed' || event.kind === 'failed' || event.kind === 'paused') { kind = 'status'; label = event.kind === 'completed' ? '完成' : event.kind === 'failed' ? '失败' : '暂停'; text = preview(d.error || d.result || '') }
    if (kind) rows.push({ id: event.id, kind, label, text, time, turn, step })
  }
  return rows
}

export function TraceTimeline({ events }: { events: TraceEvent[] }) {
  const [query, setQuery] = useState('')
  const [showDuration, setShowDuration] = useState(true)
  const [showTurns, setShowTurns] = useState(true)
  const [showCalls, setShowCalls] = useState(true)
  const [showSubcalls, setShowSubcalls] = useState(true)
  const rows = useMemo(() => rowsFor(events), [events])
  const filtered = rows.filter(row => (!query || `${row.label} ${row.text}`.toLowerCase().includes(query.toLowerCase())) && (showTurns || row.kind !== 'turn') && (showCalls || row.kind !== 'tool') && (showSubcalls || row.label !== '子调用'))
  const first = events.length ? Date.parse(`${events[0].created_at.replace(' ', 'T')}Z`) : 0
  const last = events.length ? Date.parse(`${events[events.length - 1].created_at.replace(' ', 'T')}Z`) : first
  const span = Math.max(1, last - first)
  return <div className="af-timeline-view">
    <div className="af-timeline-toolbar"><label><input type="checkbox" checked={showDuration} onChange={e => setShowDuration(e.target.checked)} /> 时长</label><label><input type="checkbox" checked={showTurns} onChange={e => setShowTurns(e.target.checked)} /> 轮次</label><label><input type="checkbox" checked={showCalls} onChange={e => setShowCalls(e.target.checked)} /> 调用</label><label><input type="checkbox" checked={showSubcalls} onChange={e => setShowSubcalls(e.target.checked)} /> 子调用</label><div className="af-timeline-search"><Search size={15} /><input value={query} onChange={e => setQuery(e.target.value)} placeholder="搜索" aria-label="搜索轨迹" /></div></div>
    {showDuration && <div className="af-timeline-chart"><div className="af-timeline-labels"><span>输入</span><span>模型</span><span>工具</span></div><div className="af-timeline-bars">{rows.filter(row => row.kind !== 'turn').map(row => { const at = Date.parse(`${events.find(e => e.id === row.id)!.created_at.replace(' ', 'T')}Z`); const left = Math.min(97, Math.max(0, ((at - first) / span) * 97)); return <span key={row.id} className={`af-timeline-bar ${row.kind}`} style={{ left: `${left}%` }} title={`${row.time} ${row.label}`} /> })}</div></div>}
    <div className="af-timeline-rows">{filtered.map(row => row.kind === 'turn' ? <div className="af-timeline-turn" key={row.id}><span>{row.label}</span><small>{row.text}</small></div> : <div className="af-timeline-row" key={row.id}><time>{row.time}</time><span className={`af-timeline-badge ${row.kind}`}>{row.label}</span><span className="af-timeline-text" title={row.text}>{row.text}</span></div>)}{filtered.length === 0 && <div className="af-trace-empty">没有匹配的执行记录</div>}</div>
  </div>
}
