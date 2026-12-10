export type Folder = { id: string; name: string; parent_id: string | null; document_count?: number }
export type Document = { id: string; name: string; folder_id: string | null; access_level: string; created_at: string; original_ext?: string | null; version?: number; updated_at?: string | null }
export type DocumentPage = { documents: Document[]; total: number }
export type Workspace = { id: string; name: string; path: string | null; created_at: string }
export type TaskSummary = { id: string; goal: string; status: string; mode: string; route: string; workspace_id: string; created_at: string }
export type Task = TaskSummary & { plan: string[]; result: string; cursor: number; access_level: string; permission_mode: 'read_only' | 'ask' | 'full'; plan_approval_required: number; model_name: string | null; conversation_summary: string; messages: { id: string; role: string; body: string; origin?: string }[] }
export type TraceEvent = { id: number; kind: string; payload: string; created_at: string }
export type Approval = { id: string; task_id: string; tool: string; effect: string; arguments: string; decision: string | null; created_at: string }

export const ACCESS_LEVELS = ['public', 'internal', 'confidential', 'secret'] as const
export const ACCESS_LEVEL_LABELS: Record<string, string> = {
  public: '公开', internal: '内部', confidential: '机密', secret: '绝密',
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const attempts = !init?.method || init.method.toUpperCase() === 'GET' ? 3 : 1
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    let response: Response
    try {
      response = await fetch(`/api${path}`, init)
    } catch (error) {
      if (attempt + 1 < attempts) {
        await new Promise(resolve => setTimeout(resolve, 200 * (attempt + 1)))
        continue
      }
      if (error instanceof TypeError) throw new Error('无法连接本地服务，请稍后重试。')
      throw error
    }
    if (!response.ok && response.status === 503 && attempt + 1 < attempts) {
      await new Promise(resolve => setTimeout(resolve, 200 * (attempt + 1)))
      continue
    }
    if (!response.ok) {
      const body = await response.text()
      throw new Error(body.slice(0, 240) || `HTTP ${response.status}`)
    }
    return response.json() as Promise<T>
  }
  throw new Error('无法连接本地服务，请稍后重试。')
}

export const json = (method: string, body: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})

export const getFolders = () => api<Folder[]>('/folders')
export const getDocuments = (limit = 200, offset = 0, folderId = '') =>
  api<DocumentPage>(`/documents?limit=${limit}&offset=${offset}${folderId ? `&folder_id=${encodeURIComponent(folderId)}` : ''}`)
export const getTasks = () => api<TaskSummary[]>('/tasks')
export const getWorkspaces = () => api<Workspace[]>('/workspaces')
export const getTask = (id: string) => api<Task>(`/tasks/${id}`)
export const getEvents = (id: string) => api<TraceEvent[]>(`/tasks/${id}/events`)
export const getApprovals = (id: string) => api<Approval[]>(`/tasks/${id}/approvals`)
export const approveTool = (id: string, approvalId: string, decision: 'approved' | 'denied') =>
  api(`/tasks/${id}/approve-tool`, json('POST', { approval_id: approvalId, decision }))

export type AgentActivity = {
  agent: string; session_id: string; title: string; summary: string
  happened_at: string; source: string; project: string; status: string
}
export type AgentLocation = {
  agent: string; label: string; data_dir: string; found: boolean
  sources: string[]; override_env: string; binary: string | null
}
export const getAgentActivity = () =>
  api<{ brief: string; activities: AgentActivity[]; notes: Record<string, string>; locations: AgentLocation[]; overrides: Record<string, string> }>('/agent-activity')
export const syncAgentActivity = () => api<{ recorded: number }>('/agent-activity/sync', json('POST', {}))
export const getRecentAgentActivity = (agent?: string, limit = 50) =>
  api<AgentActivity[]>(`/agent-activity/recent?${agent ? `agent=${encodeURIComponent(agent)}&` : ''}limit=${limit}`)
export const setAgentLocations = (overrides: Record<string, string>) =>
  api<Record<string, string>>('/agent-locations', json('PUT', overrides))
