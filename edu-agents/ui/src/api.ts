// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// The Mission API and Material API (M0-contracts §2, §3.5), same origin as the pages.

export type Locale = 'zh-CN' | 'en-US'
export type Text = Partial<Record<Locale, string>>

export interface Agent {
  id: string
  version: string
  title: Text
  description: Text
  mode: string
  inputs: { name: string; type: string; required: boolean }[]
  params_schema: JsonSchema
  review: { plan_review: 'required' | 'optional' | 'off'; output_review: string }
  outputs: { type: string; exports: string[] }[]
  available: boolean
  unavailable_reason: string | null
  /** Set when the page can say what to do: SC is not running, or not ready yet. */
  unavailable_code: 'sc_unreachable' | 'sc_unhealthy' | null
}

export interface JsonSchema {
  type?: string
  properties?: Record<string, JsonSchema>
  items?: JsonSchema
  enum?: string[]
  default?: unknown
  minimum?: number
  maximum?: number
  maxLength?: number
  'x-labels'?: Text
  'x-enum-labels'?: Record<string, Text>
}

export interface Interrupt {
  id: string
  kind: 'plan_review' | 'output_review' | 'input_request'
  prompt: Text
  actions: string[]
  plan?: { slots?: PlanSlot[] }
  problems?: string[]
  artifact?: { artifact_id: string; version: number }
  warnings?: string[]
  edit_problems?: string[]
  options?: string[]
  why?: string
  round?: number
}

export interface PlanSlot {
  id: string
  type: string
  difficulty: string
  source: string
  evidence: string[]
  knowledge_point?: string
  intent?: string
}

export interface Mission {
  id: string
  agent: { id: string; version: string }
  status: 'queued' | 'running' | 'waiting' | 'succeeded' | 'failed' | 'cancelled'
  phase: string | null
  interrupt: Interrupt | null
  params: Record<string, unknown>
  inputs: Record<string, unknown>
  input_titles: string[]
  locale: Locale
  plan_source: string | null
  budget: { llm_calls: { used: number; limit: number }; wall_s: { used: number; limit: number } }
  outputs: { artifact_id: string; version: number }[]
  outcome: { code: string; message: string; retryable?: boolean } | null
  created_at: string
  updated_at: string
}

export interface Review {
  mission_id: string
  agent: { id: string; version: string }
  interrupt: Interrupt
  opened_at: string
  input_titles: string[]
}

export interface ScSession {
  session_id: string
  started_at: string | null
  state: string
  stages: string[]
  label: string | null
  imported: boolean
  importable: boolean
}

export interface EvidenceRef {
  material_id: string
  locator: { kind: string; seg_id?: string; start_s?: number; end_s?: number }
}

export interface Item {
  slot_id: string
  type: string
  stem: string
  options?: string[]
  answer: string
  explanation?: string
  knowledge_point?: string
  difficulty?: string
  evidence?: string[]
  bank_item_id?: string
  teacher_edited?: boolean
}

export interface Artifact {
  id: string
  version: number
  title: string
  fields: Record<string, unknown>
  evidence: EvidenceRef[]
  content: { items?: Item[]; plan?: unknown } | null
}

export interface MissionEvent {
  seq: number
  type: string
  data: Record<string, any> // eslint-disable-line @typescript-eslint/no-explicit-any
  ts?: string
}

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: unknown) {
    super(message)
  }
}

const BASE = '/api/v1'

async function call<T>(method: string, path: string, body?: unknown, accept = 'application/json'): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: { Accept: accept, ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    let err: { code?: string; message?: string; details?: unknown } = {}
    try {
      err = (await res.json()).error ?? {}
    } catch { /* not JSON */ }
    throw new ApiError(res.status, err.code ?? 'http_error', err.message ?? `${res.status} ${res.statusText}`, err.details)
  }
  return (res.status === 204 ? undefined : await res.json()) as T
}

export const api = {
  health: () => call<Record<string, any>>('GET', '/health'), // eslint-disable-line @typescript-eslint/no-explicit-any
  agents: () => call<Agent[]>('GET', '/agents'),
  reviews: () => call<Review[]>('GET', '/reviews'),
  missions: (limit = 20) => call<{ items: Mission[] }>('GET', `/missions?limit=${limit}`),
  mission: (id: string) => call<Mission>('GET', `/missions/${id}`),
  start: (body: { agent: string; inputs: Record<string, unknown>; params: Record<string, unknown>;
    goal?: string; locale: Locale; review_plan?: boolean }) => call<Mission>('POST', '/missions', body),
  resume: (id: string, body: { interrupt_id: string; action: string; payload?: unknown; comment?: string;
    artifact_version?: number }) => call<Mission>('POST', `/missions/${id}/resume`, body),
  cancel: (id: string) => call<Mission>('POST', `/missions/${id}/cancel`),
  retry: (id: string) => call<Mission>('POST', `/missions/${id}/retry`),
  events: (id: string, after = 0) =>
    call<{ events: MissionEvent[]; next_after: number }>('GET', `/missions/${id}/events?after=${after}`),
  artifact: (id: string, version?: number) =>
    call<Artifact>('GET', version ? `/artifacts/${id}/versions/${version}` : `/artifacts/${id}`),
  scSessions: (source?: string) =>
    call<{ source: string; sources: string[]; items: ScSession[] }>('GET', `/sc-sessions${source ? `?source=${encodeURIComponent(source)}` : ''}`),
  export: async (artifactId: string, format: string, version: number): Promise<{ name: string; bytes: Uint8Array }> => {
    const r = await call<{ export_id: string; status: string }>('POST', `/artifacts/${artifactId}/exports`, { format, version })
    if (r.status !== 'done') throw new ApiError(500, 'export_failed', 'the export failed')
    const res = await fetch(`${BASE}/exports/${r.export_id}/file`)
    const name = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(res.headers.get('content-disposition') ?? '')?.[1]
    return { name: name ? decodeURIComponent(name) : `export.${format}`, bytes: new Uint8Array(await res.arrayBuffer()) }
  },
  /** Live events after `after`, over SSE (contracts §2.5). Returns a function that stops the stream. */
  follow: (id: string, after: number, onEvent: (e: MissionEvent) => void, onEnd: () => void): (() => void) => {
    const src = new EventSource(`${BASE}/missions/${id}/events?after=${after}`)
    let last = after
    const handle = (type: string) => (msg: MessageEvent) => {
      const seq = Number(msg.lastEventId)
      if (seq <= last) return
      last = seq
      onEvent({ seq, type, data: JSON.parse(msg.data), ts: new Date().toISOString() })
    }
    for (const t of EVENT_TYPES) src.addEventListener(t, handle(t) as EventListener)
    src.onerror = () => { src.close(); onEnd() }   // the server ends the stream when the mission ends
    return () => src.close()
  },
}

export const EVENT_TYPES = ['mission.status', 'phase.started', 'phase.finished', 'tool.called', 'tool.result',
  'llm.call', 'interrupt.opened', 'interrupt.resolved', 'artifact.version', 'budget', 'log'] as const

export function pick(text: Text | undefined, locale: Locale, fallback = ''): string {
  return text?.[locale] ?? text?.['en-US'] ?? text?.['zh-CN'] ?? fallback
}
