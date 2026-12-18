// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import type { EvidenceRef } from './api'

export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const mmss = `${String(m).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
  return h ? `${h}:${mmss}` : mmss
}

export function duration(seconds?: number): string {
  if (seconds === undefined) return ''
  return seconds < 60 ? `${seconds.toFixed(seconds < 10 ? 1 : 0)} s` : `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`
}

/** Cited segments as class time ranges (segments within 5 s merge), like the Markdown export. */
export function classTimes(segIds: string[], evidence: EvidenceRef[]): string {
  const spans = new Map<string, [number, number]>()
  for (const ref of evidence) {
    const l = ref.locator
    if (l.kind === 'segment' && l.seg_id && l.start_s !== undefined && l.end_s !== undefined) spans.set(l.seg_id, [l.start_s, l.end_s])
  }
  const known = segIds.filter((i) => spans.has(i)).map((i) => spans.get(i)!).sort((a, b) => a[0] - b[0])
  const ranges: [number, number][] = []
  for (const [a, b] of known) {
    const last = ranges[ranges.length - 1]
    if (last && a - last[1] <= 5) last[1] = Math.max(last[1], b)
    else ranges.push([a, b])
  }
  return [...ranges.map(([a, b]) => `${clock(a)}–${clock(b)}`), ...segIds.filter((i) => !spans.has(i))].join(', ')
}

export function when(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString()
}
