// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// Runs vitest from a working directory spelled with an uppercase drive letter. A terminal that
// starts in "c:\..." makes Node load vitest twice (c: and C:), and every suite then fails with
// "Cannot read properties of undefined (reading 'config')". Same fix as Smart Classroom's UI.
const { spawnSync } = require('node:child_process')
const path = require('node:path')

const ui = path.resolve(__dirname, '..').replace(/^[a-z]:/, (drive) => drive.toUpperCase())
const cli = path.join(ui, 'node_modules', 'vitest', 'vitest.mjs')
const result = spawnSync(process.execPath, [cli, 'run', ...process.argv.slice(2)], { cwd: ui, stdio: 'inherit' })
process.exit(result.status ?? 1)
