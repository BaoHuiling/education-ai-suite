// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// The built pages are served by the backend (same origin as the API). In development the Vite
// server forwards /api to the backend, so the pages never need CORS.
const backend = process.env.EDU_AGENTS_URL ?? 'http://127.0.0.1:8100'

export default defineConfig({
  plugins: [react()],
  base: './',
  server: { port: 5174, strictPort: true, proxy: { '/api': { target: backend, changeOrigin: true } } },
  test: { environment: 'node' },
})
