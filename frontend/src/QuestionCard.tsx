import { useState } from 'react'
import { ChevronDown, HelpCircle, X } from 'lucide-react'

export type PendingQuestions = {
  id: string
  questions: { id: string; header?: string; question: string; multi_select?: boolean; options?: { label: string; description?: string }[] }[]
}

export function QuestionCard({ pending, busy, onAnswer }: {
  pending: PendingQuestions
  busy: boolean
  onAnswer: (answers: { id: string; selected: string[]; custom?: string }[]) => Promise<void>
}) {
  const [selected, setSelected] = useState<Record<string, string[]>>({})
  const [custom, setCustom] = useState<Record<string, string>>({})
  const [collapsed, setCollapsed] = useState(false)
  const ready = pending.questions.every(question => (selected[question.id]?.length || 0) > 0 || Boolean(custom[question.id]?.trim()))
  function choose(questionId: string, label: string, multiple: boolean) {
    setSelected(previous => {
      const values = previous[questionId] || []
      return { ...previous, [questionId]: multiple
        ? values.includes(label) ? values.filter(item => item !== label) : [...values, label]
        : [label] }
    })
  }
  return <section className="af-question-card" aria-label="需要你的判断">
    <div className="af-question-top"><span><HelpCircle size={15} /> 需要你的判断</span><div><button type="button" title={collapsed ? '展开问题' : '收起问题'} onClick={() => setCollapsed(!collapsed)}><ChevronDown size={16} className={collapsed ? 'collapsed' : ''} /></button><button type="button" title="跳过问题" disabled={busy} onClick={() => void onAnswer([])}><X size={17} /></button></div></div>
    {!collapsed && <>
      {pending.questions.map((question, index) => <div className="af-question-item" key={question.id}>
        <strong>{question.question}</strong>
        <div className="af-question-options">{(question.options || []).map((option, optionIndex) => <button type="button" key={`${option.label}-${optionIndex}`} className={(selected[question.id] || []).includes(option.label) ? 'selected' : ''} onClick={() => choose(question.id, option.label, Boolean(question.multi_select))}><span className="af-question-number">{optionIndex + 1}</span><span><b>{option.label}</b>{option.description && <small>{option.description}</small>}</span></button>)}</div>
        <label className="af-question-custom"><span>{question.options?.length ? '其他想法' : `回答 ${index + 1}`}</span><textarea value={custom[question.id] || ''} onChange={event => setCustom(previous => ({ ...previous, [question.id]: event.target.value }))} placeholder="也可以直接输入你的想法…" rows={2} /></label>
      </div>)}
      <div className="af-question-actions"><button type="button" disabled={busy} onClick={() => void onAnswer([])}>跳过</button><button type="button" disabled={busy || !ready} onClick={() => void onAnswer(pending.questions.map(question => ({ id: question.id, selected: selected[question.id] || [], custom: custom[question.id]?.trim() || undefined })))}>提交</button></div>
    </>}
  </section>
}
