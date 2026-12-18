// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('eduAgents', {
  saveFile: (name, bytes) => ipcRenderer.invoke('save-file', name, bytes),
})
