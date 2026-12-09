export {}

declare global {
  interface Window {
    agentflowDesktop?: {
      pickWorkspace(): Promise<{ canceled: boolean; path: string | null }>
      uploadDocuments(options: { folderId: string; accessLevel: string }): Promise<{
        canceled: boolean
        uploaded: { id: string; name: string }[]
      }>
      notify(message: string): Promise<boolean>
    }
  }
}
