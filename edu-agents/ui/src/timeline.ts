// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// Turns the mission's event stream (contracts §2.5) into the steps of the step log. Pure: the same
// events always give the same steps, so a reload or a reconnect rebuilds the same timeline.
import type { MissionEvent } from './api'

export type StepKind = 'llm' | 'code' | 'interrupt' | 'milestone'
export type Tone = 'normal' | 'fix' | 'fail' | 'ok'

export interface ToolCall {
  callId: string
  tool: string
  display: string
  ok?: boolean
  summary?: string
  error?: string
  refs: number
}

export interface ModelCall {
  role: string
  latencyMs: number
  /** null when the model server reports no usage (OVMS behind Smart Classroom on Linux). */
  promptTokens: number | null
  completionTokens: number | null
  finishReason: string
}

export interface Step {
  key: string
  phase: string
  kind: StepKind
  state: 'active' | 'done' | 'waiting'
  startedAt?: string
  finishedAt?: string
  summary: string
  details: string[]
  tools: ToolCall[]
  models: ModelCall[]
  tone: Tone
  round?: number            // planner rounds: 1, 2, …
  runs?: number             // parallel runs of the same phase merged into this step (Send fan-out)
  running?: number          // of those, how many have not finished yet
  action?: string           // interrupts: what the teacher did
}

export interface Timeline {
  steps: Step[]
  status: string
  lastSeq: number
  rounds: number            // planner turns
  rewrites: number          // write rounds after the first
  replans: number           // plans sent back to the planner
}

export const LLM_PHASES = new Set(['planner', 'write', 'critic'])
const TERMINAL = new Set(['succeeded', 'failed', 'cancelled'])

function tone(phase: string, summary: string, details: string[]): Tone {
  const all = [summary, ...details].join('\n')
  if (phase === 'check_plan' && /problems/.test(summary)) return 'fix'
  if ((phase === 'validate' || phase === 'critic') && /(^|\n)rewrite |sent back/.test(all)) return 'fix'
  if (phase === 'validate' || phase === 'critic') return /no rewrite left/.test(all) ? 'fail' : 'ok'
  if (phase === 'check_plan') return 'ok'
  if (phase === 'planner' && /invalid|fallback/.test(summary)) return 'fix'
  if (phase === 'dispatch' && /rewrite|teacher/.test(summary)) return 'fix'
  return 'normal'
}

export function buildTimeline(events: MissionEvent[]): Timeline {
  const steps: Step[] = []
  const t: Timeline = { steps, status: 'queued', lastSeq: 0, rounds: 0, rewrites: 0, replans: 0 }
  const open = (): Step | undefined => [...steps].reverse().find((s) => s.state === 'active')
  const calls = new Map<string, ToolCall>()

  for (const e of events) {
    t.lastSeq = Math.max(t.lastSeq, e.seq)
    const d = e.data ?? {}
    switch (e.type) {
      case 'phase.started': {
        const phase = String(d.phase)
        // parallel branches (e.g. one writer per batch) share a phase and their events carry no
        // branch id, so they are one step that ends when the last branch ends
        const twin = open()
        if (twin && twin.phase === phase && twin.kind !== 'interrupt') {
          twin.runs = (twin.runs ?? 1) + 1
          twin.running = (twin.running ?? 1) + 1
          break
        }
        const step: Step = { key: `p${e.seq}`, phase, kind: LLM_PHASES.has(phase) ? 'llm' : 'code', state: 'active',
          startedAt: e.ts, summary: '', details: [], tools: [], models: [], tone: 'normal' }
        if (phase === 'planner') step.round = ++t.rounds
        if (phase === 'dispatch' && steps.some((s) => s.phase === 'dispatch')) t.rewrites++
        steps.push(step)
        break
      }
      case 'phase.finished': {
        const step = [...steps].reverse().find((s) => s.state === 'active' && s.phase === d.phase)
        if (!step) break
        const summary = String(d.summary ?? '')
        const details = Array.isArray(d.details) ? d.details.map(String) : []
        if (step.runs) {
          step.summary = [step.summary, summary].filter(Boolean).join('; ')
          step.details.push(...details)
          step.running = (step.running ?? 1) - 1
          if (step.running > 0) break
        } else {
          step.summary = summary
          step.details = details
        }
        step.state = 'done'
        step.finishedAt = e.ts
        step.tone = tone(step.phase, step.summary, step.details)
        if (step.phase === 'check_plan' && step.details.includes('sent back to the planner to fix')) t.replans++
        break
      }
      case 'tool.called': {
        const call: ToolCall = { callId: String(d.call_id), tool: String(d.tool), display: String(d.display ?? ''), refs: 0 }
        calls.set(call.callId, call)
        ;(open() ?? steps[steps.length - 1])?.tools.push(call)
        break
      }
      case 'tool.result': {
        const call = calls.get(String(d.call_id))
        if (!call) break
        call.ok = Boolean(d.ok)
        call.summary = String(d.summary ?? '')
        call.error = d.error?.code
        call.refs = Array.isArray(d.refs) ? d.refs.length : 0
        break
      }
      case 'llm.call': {
        const usage = d.usage ?? {}
        const tokens = (v: unknown) => (v === undefined || v === null ? null : Number(v))
        ;(open() ?? steps[steps.length - 1])?.models.push({ role: String(d.role ?? ''), latencyMs: Number(d.latency_ms ?? 0),
          promptTokens: tokens(usage.prompt_tokens), completionTokens: tokens(usage.completion_tokens),
          finishReason: String(d.finish_reason ?? '') })
        break
      }
      case 'interrupt.opened': {
        const itr = d.interrupt ?? {}
        steps.push({ key: `i${e.seq}`, phase: String(itr.kind ?? d.phase ?? 'interrupt'), kind: 'interrupt', state: 'waiting',
          startedAt: e.ts, summary: '', details: [...(itr.problems ?? []), ...(itr.warnings ?? [])].map(String),
          tools: [], models: [], tone: 'normal' })
        break
      }
      case 'interrupt.resolved': {
        const step = [...steps].reverse().find((s) => s.kind === 'interrupt' && s.state === 'waiting')
        if (step) {
          step.state = 'done'
          step.finishedAt = e.ts
          step.action = String(d.action ?? '')
        }
        break
      }
      case 'artifact.version':
        steps.push({ key: `a${e.seq}`, phase: 'artifact', kind: 'milestone', state: 'done', startedAt: e.ts, finishedAt: e.ts,
          summary: `v${d.version}`, details: [String(d.by ?? 'agent')], tools: [], models: [], tone: 'ok' })
        break
      case 'log':
        if (d.level === 'warning' || d.level === 'error') (open() ?? steps[steps.length - 1])?.details.push(String(d.message))
        break
      case 'mission.status':
        t.status = String(d.status)
        if (TERMINAL.has(t.status)) {
          for (const s of steps) if (s.state === 'active') s.state = 'done'
          steps.push({ key: `m${e.seq}`, phase: t.status, kind: 'milestone', state: 'done', startedAt: e.ts, finishedAt: e.ts,
            summary: '', details: [], tools: [], models: [], tone: t.status === 'succeeded' ? 'ok' : 'fail' })
        }
        break
    }
  }
  return t
}

/** Seconds between two ISO times, or undefined. */
export function seconds(from?: string, to?: string): number | undefined {
  if (!from || !to) return undefined
  const s = (Date.parse(to) - Date.parse(from)) / 1000
  return Number.isFinite(s) && s >= 0 ? s : undefined
}
