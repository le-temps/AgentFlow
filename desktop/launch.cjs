// Launcher for the AgentFlow desktop shell.
//
// The DeepSeek Harness desktop host runs with ELECTRON_RUN_AS_NODE=1 in its
// environment, and that variable leaks into processes started from inside it.
// Electron reads ELECTRON_RUN_AS_NODE at native startup: when it is set to 1
// the binary boots as plain Node.js, `require('electron')` no longer returns
// the Electron API, and main.cjs crashes with `app` undefined before any
// window appears. Clear it here, before the real Electron process starts.
const { spawn } = require('node:child_process')

const electron = require('electron') // resolves to the electron executable path

const env = { ...process.env }
delete env.ELECTRON_RUN_AS_NODE

const child = spawn(electron, ['.'], { cwd: __dirname, env, stdio: 'inherit' })
child.on('error', error => {
  console.error('Failed to launch Electron:', error)
  process.exit(1)
})
child.on('exit', (code, signal) => {
  process.exit(code ?? (signal ? 1 : 0))
})
