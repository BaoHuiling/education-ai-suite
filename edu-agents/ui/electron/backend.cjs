// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// Starts the edu-agents backend for the standalone window when it is not already running (Windows: the
// app owns its backend, like Smart Classroom). With EDU_AGENTS_URL pointing elsewhere (Linux docker,
// a school server) the app only connects.
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const path = require('node:path')

const EDU_AGENTS_DIR = path.resolve(__dirname, '..', '..')

function backendUrl() {
  return (process.env.EDU_AGENTS_URL || 'http://127.0.0.1:8100').replace(/\/+$/, '')
}

function isLocal(url) {
  return /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/i.test(url)
}

async function healthy(url) {
  try {
    const res = await fetch(`${url}/api/v1/health`, { signal: AbortSignal.timeout(5000) })
    return res.ok
  } catch {
    return false
  }
}

function pythonPath() {
  const venv = path.join(EDU_AGENTS_DIR, '.venv')
  return process.platform === 'win32' ? path.join(venv, 'Scripts', 'python.exe') : path.join(venv, 'bin', 'python')
}

/**
 * Make sure a backend answers at backendUrl(). Returns the child process if this app started it
 * (so it is stopped on quit), or null if one was already running.
 */
async function ensureBackend(logFile) {
  const url = backendUrl()
  if (await healthy(url)) return null
  if (!isLocal(url)) throw new Error(`edu-agents backend is not reachable at ${url}`)
  const python = pythonPath()
  if (!fs.existsSync(python)) throw new Error(`Python not found: ${python}. Install edu-agents first (README, Install).`)
  const port = new URL(url).port || '8100'
  const out = fs.openSync(logFile, 'a')
  // no --config: the backend's default, config/dev.yaml. For other settings, start the backend yourself
  // first (python -m edu_agents --config ...); the window then uses it.
  const child = spawn(python, ['-m', 'edu_agents', '--port', port], {
    cwd: EDU_AGENTS_DIR, env: { ...process.env, PYTHONUNBUFFERED: '1' }, stdio: ['ignore', out, out], windowsHide: true,
  })
  const deadline = Date.now() + 90_000
  while (Date.now() < deadline) {
    if (child.exitCode !== null) throw new Error(`the backend exited with code ${child.exitCode}; see ${logFile}`)
    if (await healthy(url)) return child
    await new Promise((r) => setTimeout(r, 500))
  }
  child.kill()
  throw new Error(`the backend did not start within 90 s; see ${logFile}`)
}

module.exports = { backendUrl, ensureBackend }
