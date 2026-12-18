// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// The pipeline at a glance: each stage once, with how often it ran (loops show as ×n).
import { useTranslation } from 'react-i18next'
import type { Timeline } from '../timeline'

const SHOWN = ['planner', 'tools', 'scripted_plan', 'check_plan', 'plan_review', 'write', 'validate', 'critic', 'save_draft', 'output_review']

export default function PhaseStrip({ timeline }: { timeline: Timeline }) {
  const { t } = useTranslation()
  const runs = new Map<string, { n: number; state: string }>()
  for (const s of timeline.steps) {
    if (!SHOWN.includes(s.phase)) continue
    const r = runs.get(s.phase) ?? { n: 0, state: 'done' }
    r.n += s.runs ?? 1
    r.state = s.state
    runs.set(s.phase, r)
  }
  const phases = SHOWN.filter((p) => runs.has(p))
  if (!phases.length) return null
  return (
    <div className="strip">
      {phases.map((p, i) => {
        const r = runs.get(p)!
        return (
          <span key={p} className="strip-item">
            {i > 0 && <span className="strip-arrow">→</span>}
            <span className={`chip chip-${r.state}`}>{t(`phase.${p}`)}{r.n > 1 ? ` ×${r.n}` : ''}</span>
          </span>
        )
      })}
    </div>
  )
}
