const { app, BrowserWindow, dialog, ipcMain, Notification, shell } = require('electron')
const { spawn } = require('node:child_process')
const net = require('node:net')
const { join, resolve } = require('node:path')
const { existsSync, mkdirSync } = require('node:fs')
const { readFile, stat } = require('node:fs/promises')

const root = resolve(__dirname, '..')
const desktopData = join(app.getPath('appData'), 'AgentFlow Native')
mkdirSync(desktopData, { recursive: true })
app.setPath('userData', desktopData)
app.disableHardwareAcceleration()
let origin = ''
let appUrl = ''
const MAX_UPLOAD_BYTES = 50 * 1024 * 1024
let backend = null
let mainWindow = null
let quitting = false
let recovering = false

async function serverReady() {
  try {
    const response = await fetch(`${origin}/api/health`, { signal: AbortSignal.timeout(1000) })
    return response.ok
  } catch {
    return false
  }
}

async function freeLocalPort() {
  return new Promise((resolvePort, rejectPort) => {
    const server = net.createServer()
    server.once('error', rejectPort)
    server.listen(0, '127.0.0.1', () => {
      const port = server.address().port
      server.close(() => resolvePort(port))
    })
  })
}

function assertAgentFlowWindow(event) {
  const url = event.sender.getURL()
  if (!url.startsWith(appUrl)) throw new Error('Desktop API is limited to AgentFlow')
}

function registerDesktopApi() {
  ipcMain.handle('agentflow:pick-workspace', async event => {
    assertAgentFlowWindow(event)
    const choice = await dialog.showOpenDialog(mainWindow, {
      title: '选择本地工作区文件夹',
      properties: ['openDirectory'],
    })
    return { canceled: choice.canceled, path: choice.filePaths[0] || null }
  })
  ipcMain.handle('agentflow:upload-documents', async (event, options = {}) => {
    assertAgentFlowWindow(event)
    const accessLevel = options.accessLevel || 'public'
    if (!['public', 'internal', 'confidential', 'secret'].includes(accessLevel)) {
      throw new Error('Invalid access level')
    }
    const choice = await dialog.showOpenDialog(mainWindow, {
      title: '选择要加入 AgentFlow 的资料',
      properties: ['openFile', 'multiSelections'],
      filters: [{ name: '支持的资料', extensions: ['pdf', 'docx', 'txt'] }],
    })
    if (choice.canceled) return { canceled: true, uploaded: [] }
    const uploaded = []
    for (const path of choice.filePaths) {
      if ((await stat(path)).size > MAX_UPLOAD_BYTES) throw new Error(`文件超过 50 MB：${path}`)
      const name = path.split(/[\\/]/).pop()
      const form = new FormData()
      form.append('file', new Blob([await readFile(path)]), name)
      form.append('folder_id', typeof options.folderId === 'string' ? options.folderId : '')
      form.append('access_level', accessLevel)
      const response = await fetch(`${origin}/api/documents`, { method: 'POST', body: form })
      if (!response.ok) throw new Error(`${name} 上传失败：${(await response.text()).slice(0, 200)}`)
      uploaded.push({ name, ...(await response.json()) })
    }
    return { canceled: false, uploaded }
  })
  ipcMain.handle('agentflow:notify', (event, message) => {
    assertAgentFlowWindow(event)
    if (!Notification.isSupported() || typeof message !== 'string' || !message.trim()) return false
    new Notification({ title: 'AgentFlow', body: message.slice(0, 240) }).show()
    return true
  })
}

async function ensureBackend() {
  if (backend && backend.exitCode === null && await serverReady()) return
  const port = await freeLocalPort()
  origin = `http://127.0.0.1:${port}`
  appUrl = `${origin}/desktop/`
  const python = process.platform === 'win32'
    ? join(root, '.venv', 'Scripts', 'python.exe')
    : join(root, '.venv', 'bin', 'python')
  if (!existsSync(python)) throw new Error('Python environment missing. Run uv sync first.')
  const child = spawn(python, ['-m', 'agentflow'], {
    cwd: root,
    env: { ...process.env, PYTHONPATH: join(root, 'backend', 'src'), AGENTFLOW_PORT: String(port) },
    windowsHide: true,
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  backend = child
  child.stdout.on('data', chunk => process.stdout.write(`[agentflow] ${chunk}`))
  child.stderr.on('data', chunk => process.stderr.write(`[agentflow] ${chunk}`))
  child.on('exit', (code, signal) => {
    console.error(`AgentFlow backend exited: ${code ?? signal}`)
    if (!quitting && backend === child && mainWindow) void recoverBackend()
  })
  for (let attempt = 0; attempt < 80; attempt += 1) {
    if (await serverReady()) return
    if (backend.exitCode !== null) break
    await new Promise(resolveDelay => setTimeout(resolveDelay, 250))
  }
  throw new Error(`AgentFlow backend did not start on 127.0.0.1:${port}`)
}

async function recoverBackend() {
  if (recovering || quitting) return
  recovering = true
  try {
    await ensureBackend()
    if (mainWindow && !mainWindow.isDestroyed()) await mainWindow.loadURL(appUrl)
  } catch (error) {
    console.error('AgentFlow backend recovery failed:', error)
  } finally {
    recovering = false
  }
}

async function openWindow() {
  await ensureBackend()
  mainWindow = new BrowserWindow({
    width: 1440, height: 900, minWidth: 900, minHeight: 620,
    title: 'AgentFlow', backgroundColor: '#f6f6f4',
    titleBarStyle: 'hidden', titleBarOverlay: { color: '#f1f2ef', symbolColor: '#3d4853', height: 44 },
    webPreferences: {
      preload: join(__dirname, 'preload.cjs'),
      // sandbox must stay false: on Electron 44 the sandboxed renderer crashes
      // at startup (STATUS_BREAKPOINT / 0x80000003) leaving a white window.
      // contextIsolation + nodeIntegration:false keep the renderer untrusted.
      nodeIntegration: false, contextIsolation: true, sandbox: false,
    },
  })
  mainWindow.on('closed', () => { mainWindow = null })
  mainWindow.webContents.on('did-fail-load', (_event, code, description, url) => {
    console.error(`Desktop load failed (${code}): ${description} ${url}`)
  })
  mainWindow.webContents.on('render-process-gone', (_event, details) => {
    console.error(`Desktop renderer exited: ${details.reason}`)
  })
  mainWindow.webContents.on('console-message', details => {
    if (details.level === 'error' || details.level === 3) console.error(`Desktop renderer: ${details.message}`)
  })
  mainWindow.loadURL(appUrl)
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith('https://')) shell.openExternal(url)
    return { action: 'deny' }
  })
  mainWindow.webContents.on('will-navigate', (event, url) => {
    if (!url.startsWith(appUrl)) event.preventDefault()
  })
  mainWindow.webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
}

app.whenReady().then(() => { registerDesktopApi(); return openWindow() }).catch(error => {
  console.error(error)
  app.quit()
})
app.on('window-all-closed', () => { if (process.platform !== 'darwin') app.quit() })
app.on('activate', () => { if (BrowserWindow.getAllWindows().length === 0) openWindow() })
app.on('before-quit', () => { quitting = true; if (backend && backend.exitCode === null) backend.kill() })
