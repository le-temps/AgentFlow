const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('agentflowDesktop', {
  pickWorkspace: () => ipcRenderer.invoke('agentflow:pick-workspace'),
  uploadDocuments: options => ipcRenderer.invoke('agentflow:upload-documents', options),
  notify: message => ipcRenderer.invoke('agentflow:notify', message),
})
