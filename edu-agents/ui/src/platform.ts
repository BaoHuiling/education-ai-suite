// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// Platform adapter (PLAN.md): Electron gives a real "save as" dialog; a plain browser downloads.

interface Bridge {
  saveFile(name: string, bytes: Uint8Array): Promise<string | null>
}

declare global {
  interface Window { eduAgents?: Bridge }
}

export const inElectron = (): boolean => Boolean(window.eduAgents)

/** Save a file; returns the chosen path (Electron), the file name (browser download) or null if cancelled. */
export async function saveFile(name: string, bytes: Uint8Array): Promise<string | null> {
  if (window.eduAgents) return window.eduAgents.saveFile(name, bytes)
  const url = URL.createObjectURL(new Blob([bytes as BlobPart]))
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  return name
}
