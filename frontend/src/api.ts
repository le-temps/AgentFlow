export type Folder = { id: string; name: string; parent_id: string | null }
export type Document = { id: string; name: string; folder_id: string | null; created_at: string }
export type TaskSummary = { id: string; goal: string; status: string; created_at: string }
export type Task = TaskSummary & { plan: string[]; result: string; cursor: number; messages: { role: string; body: string }[] }
export type TraceEvent = { id: number; kind: string; payload: string; created_at: string }

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, init)
  if (!response.ok) {
    const body = await response.text()
    throw new Error(body.slice(0, 240) || `HTTP ${response.status}`)
  }
  return response.json() as Promise<T>
}

export const json = (method: string, body: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
})

export const getFolders = () => api<Folder[]>('/folders')
export const getDocuments = () => api<Document[]>('/documents')
export const getTasks = () => api<TaskSummary[]>('/tasks')
export const getTask = (id: string) => api<Task>(`/tasks/${id}`)
export const getEvents = (id: string) => api<TraceEvent[]>(`/tasks/${id}/events`)
