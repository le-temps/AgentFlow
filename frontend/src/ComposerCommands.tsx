import { Bot, CircleDashed, ClipboardList, Download, MessageSquareText, Paperclip, Shield, Target } from 'lucide-react'

export type CommandId = 'file' | 'goal' | 'plan' | 'feedback' | 'compact' | 'permission' | 'model' | 'export'

export type ComposerCommand = {
  id: CommandId
  label: string
  description: string
  group: '添加' | '指令'
  needsConversation?: boolean
  icon: typeof Paperclip
}

export const COMPOSER_COMMANDS: ComposerCommand[] = [
  { id: 'file', label: '文件', description: '上传资料到知识库', group: '添加', icon: Paperclip },
  { id: 'goal', label: '目标', description: '设置或查看长期任务目标', group: '添加', icon: Target, needsConversation: true },
  { id: 'plan', label: '计划', description: '切换计划确认模式', group: '添加', icon: ClipboardList },
  { id: 'feedback', label: '反馈', description: '发送关于当前会话的反馈', group: '添加', icon: MessageSquareText, needsConversation: true },
  { id: 'compact', label: '压缩', description: '压缩较早的对话上下文', group: '指令', icon: CircleDashed, needsConversation: true },
  { id: 'permission', label: '权限', description: '设置资料级别和计划确认', group: '指令', icon: Shield },
  { id: 'model', label: '模型', description: '选择本会话使用的模型', group: '指令', icon: Bot },
  { id: 'export', label: '下载日志', description: '导出对话与轨迹 ZIP', group: '指令', icon: Download, needsConversation: true },
]

export function matchingCommands(query: string) {
  const term = query.trim().toLowerCase()
  return COMPOSER_COMMANDS.filter(command => !term || command.id.includes(term) || command.label.includes(term))
}

export function ComposerCommands({ query, hasConversation, activeIndex, onSelect }: {
  query: string
  hasConversation: boolean
  activeIndex: number
  onSelect: (id: CommandId) => void
}) {
  const matches = matchingCommands(query)
  let enabledIndex = -1
  return <div className="af-command-menu" role="menu" aria-label="输入指令">
    {(['添加', '指令'] as const).map(group => {
      const groupItems = matches.filter(command => command.group === group)
      if (!groupItems.length) return null
      return <div className="af-command-group" key={group}>
        <div className="af-command-heading">{group}</div>
        {groupItems.map(command => {
          const disabled = Boolean(command.needsConversation && !hasConversation)
          if (!disabled) enabledIndex += 1
          const highlighted = !disabled && enabledIndex === activeIndex
          const Icon = command.icon
          return <button key={command.id} type="button" role="menuitem" disabled={disabled}
            className={highlighted ? 'active' : ''} onMouseDown={event => event.preventDefault()}
            onClick={() => onSelect(command.id)}>
            <Icon size={17} /><span className="af-command-label">{command.label}</span><code>{command.id}</code>
            <span className="af-command-description">{disabled ? '请先创建对话' : command.description}</span>
          </button>
        })}
      </div>
    })}
    {matches.length === 0 && <div className="af-command-empty">没有匹配的指令</div>}
  </div>
}
