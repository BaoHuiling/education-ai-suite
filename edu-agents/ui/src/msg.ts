// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
/** A step-log text as a message code and values (contracts §2.5); see steptext.ts for how it is shown. */
export interface Msg {
  code: string
  values?: Record<string, unknown>
  text?: string
}

export function asMsg(v: unknown): Msg | null {
  return v && typeof v === 'object' && typeof (v as Msg).code === 'string' ? (v as Msg) : null
}
