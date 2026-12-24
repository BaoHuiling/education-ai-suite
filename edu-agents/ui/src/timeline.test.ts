// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from 'vitest'
import type { MissionEvent } from './api'
import { buildTimeline, seconds } from './timeline'

let seq = 0
const ev = (type: string, data: Record<string, unknown>, ts = '2026-12-18T08:00:00Z'): MissionEvent => ({ seq: ++seq, type, data, ts })

// A planner that reads, proposes a plan with a problem, fixes it; a write with one rewrite.
const events = [
  ev('mission.status', { status: 'running' }),
  ev('phase.started', { phase: 'planner' }, '2026-12-18T08:00:00Z'),
  ev('llm.call', { role: 'homework/planner', latency_ms: 6300, usage: { prompt_tokens: 2266, completion_tokens: 41 }, finish_reason: 'tool_calls' }),
  ev('phase.finished', { phase: 'planner', summary: 'session_get_segments' }, '2026-12-18T08:00:06Z'),
  ev('phase.started', { phase: 'tools' }),
  ev('tool.called', { tool: 'session_get_segments', call_id: 'c1', args_digest: 'x', display: 'topics t2, t3' }),
  ev('tool.result', { call_id: 'c1', ok: true, summary: '24 segments', refs: [{}, {}] }),
  ev('phase.finished', { phase: 'tools', summary: '' }),
  ev('phase.started', { phase: 'planner' }),
  ev('phase.finished', { phase: 'planner', summary: 'plan proposed', details: ['q1: single_choice, basic, t2 01:12'] }),
  ev('phase.started', { phase: 'check_plan' }),
  ev('phase.finished', { phase: 'check_plan', summary: '1 problems', details: ['q1 and q3 cite the same content', 'sent back to the planner to fix'] }),
  ev('phase.started', { phase: 'planner' }),
  ev('phase.finished', { phase: 'planner', summary: 'plan proposed' }),
  ev('phase.started', { phase: 'check_plan' }),
  ev('phase.finished', { phase: 'check_plan', summary: 'plan accepted' }),
  ev('phase.started', { phase: 'dispatch' }),
  ev('phase.finished', { phase: 'dispatch', summary: '2 work items (plan)' }),
  ev('phase.started', { phase: 'validate' }),
  ev('phase.finished', { phase: 'validate', summary: '1 items with problems', details: ['q2: nearly the same question as q1', 'rewrite q2'] }),
  ev('phase.started', { phase: 'dispatch' }),
  ev('phase.finished', { phase: 'dispatch', summary: '1 work items (rewrite)', details: ['w1-q2: q2'] }),
  ev('artifact.version', { artifact_id: 'art_1', version: 1, by: 'agent' }),
  ev('interrupt.opened', { interrupt: { id: 'itr_1', kind: 'output_review', warnings: [] }, phase: 'output_review' }),
  ev('interrupt.resolved', { interrupt_id: 'itr_1', kind: 'output_review', action: 'approve' }),
  ev('mission.status', { status: 'succeeded' }),
]

describe('buildTimeline', () => {
  const tl = buildTimeline(events)

  it('numbers the planner rounds and counts the loops', () => {
    expect(tl.steps.filter((s) => s.phase === 'planner').map((s) => s.round)).toEqual([1, 2, 3])
    expect(tl.rounds).toBe(3)
    expect(tl.replans).toBe(1)
    expect(tl.rewrites).toBe(1)
    expect(tl.status).toBe('succeeded')
    expect(tl.lastSeq).toBe(events[events.length - 1].seq)
  })

  it('attaches tool calls and model calls to their step', () => {
    const tools = tl.steps.find((s) => s.phase === 'tools')!
    expect(tools.tools).toEqual([{ callId: 'c1', tool: 'session_get_segments', display: 'topics t2, t3', displayMsg: null, ok: true, summary: '24 segments',
      summaryMsg: null, error: undefined, refs: 2 }])
    const first = tl.steps[0]
    expect(first.models[0]).toMatchObject({ latencyMs: 6300, promptTokens: 2266, completionTokens: 41 })
    expect(seconds(first.startedAt, first.finishedAt)).toBe(6)
  })

  it('leaves token counts empty when the model server reports no usage', () => {
    const t = buildTimeline([
      ev('phase.started', { phase: 'planner' }),
      ev('llm.call', { role: 'homework/planner', latency_ms: 900, usage: {}, finish_reason: 'stop' }),
    ])
    expect(t.steps[0].models[0]).toMatchObject({ promptTokens: null, completionTokens: null })
  })

  it('marks self-corrections and passes', () => {
    const checks = tl.steps.filter((s) => s.phase === 'check_plan')
    expect(checks.map((s) => s.tone)).toEqual(['fix', 'ok'])
    expect(tl.steps.find((s) => s.phase === 'validate')!.tone).toBe('fix')
    const review = tl.steps.find((s) => s.kind === 'interrupt')!
    expect([review.state, review.action]).toEqual(['done', 'approve'])
    expect(tl.steps[tl.steps.length - 1]).toMatchObject({ phase: 'succeeded', tone: 'ok' })
  })

  it('rebuilds the same timeline from the same events', () => {
    expect(buildTimeline(events)).toEqual(tl)
  })
})

describe('parallel writers', () => {
  it('show as one step that ends with the last writer', () => {
    const t = buildTimeline([
      ev('phase.started', { phase: 'write' }, '2026-12-18T08:00:00Z'),
      ev('phase.started', { phase: 'write' }, '2026-12-18T08:00:00Z'),
      ev('tool.called', { tool: 'item_generate', call_id: 'w1', display: 'write q1, q2 from 6 segments' }),
      ev('tool.called', { tool: 'item_generate', call_id: 'w2', display: 'write q3, q4 from 6 segments' }),
      ev('phase.finished', { phase: 'write', summary: '' }, '2026-12-18T08:00:37Z'),
      ev('phase.started', { phase: 'collect' }),
    ])
    const write = t.steps.filter((s) => s.phase === 'write')
    expect(write).toHaveLength(1)
    expect(write[0]).toMatchObject({ runs: 2, running: 1, state: 'active' })
    expect(write[0].tools.map((c) => c.callId)).toEqual(['w1', 'w2'])

    const done = buildTimeline([
      ev('phase.started', { phase: 'write' }, '2026-12-18T08:00:00Z'),
      ev('phase.started', { phase: 'write' }, '2026-12-18T08:00:00Z'),
      ev('phase.finished', { phase: 'write', summary: '' }, '2026-12-18T08:00:37Z'),
      ev('phase.finished', { phase: 'write', summary: '' }, '2026-12-18T08:01:14Z'),
    ])
    expect(done.steps).toHaveLength(1)
    expect(done.steps[0]).toMatchObject({ state: 'done', finishedAt: '2026-12-18T08:01:14Z' })
  })
})
