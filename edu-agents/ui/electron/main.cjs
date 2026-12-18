// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
const { app, BrowserWindow, dialog, ipcMain } = require('electron')
const fs = require('node:fs/promises')
const path = require('node:path')
const { backendUrl, ensureBackend } = require('./backend.cjs')

let backend = null
// The standalone edu-agents window, for development and for running without the SC app. In a release,
// Smart Classroom's desktop app starts the edu-agents service and shows these pages itself; this window
// never starts SC. The pages list the agents as unavailable until SC answers.
// The log (backend.log) and window state live in %APPDATA%\edu-agents, not Electron's default folder.
app.setPath('userData', path.join(app.getPath('appData'), 'edu-agents'))

function page(text) {
  const html = `<!doctype html><meta charset="utf-8"><body style="font-family:Segoe UI,sans-serif;display:flex;
    align-items:center;justify-content:center;height:100vh;margin:0;background:#f7f5fb;color:#4a4458">${text}</body>`
  return `data:text/html;charset=utf-8,${encodeURIComponent(html)}`
}

async function createWindow() {
  const win = new BrowserWindow({
    width: 1360, height: 880, minWidth: 980, minHeight: 640, title: 'edu-agents',
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true },
  })
  win.removeMenu()
  await win.loadURL(page('Starting edu-agents…'))
  try {
    backend = await ensureBackend(path.join(app.getPath('userData'), 'backend.log'))
  } catch (err) {
    await win.loadURL(page(String(err.message || err)))
    return
  }
  // In development the Vite server serves the pages and forwards /api; otherwise the backend serves them.
  await win.loadURL(process.env.ELECTRON_START_URL || `${backendUrl()}/`)
}

// Platform adapter: the pages ask for "save as" through the preload bridge (see src/platform.ts).
ipcMain.handle('save-file', async (event, name, bytes) => {
  const win = BrowserWindow.fromWebContents(event.sender)
  const { canceled, filePath } = await dialog.showSaveDialog(win, { defaultPath: name })
  if (canceled || !filePath) return null
  await fs.writeFile(filePath, Buffer.from(bytes))
  return filePath
})

app.whenReady().then(createWindow)
app.on('window-all-closed', () => app.quit())
app.on('quit', () => { if (backend) backend.kill() })
