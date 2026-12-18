// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { useTranslation } from 'react-i18next'
import type { Mission } from '../api'
import type { Timeline } from '../timeline'

function Meter({ label, used, limit, unit = '' }: { label: string; used: number; limit: number; unit?: string }) {
  const pct = limit ? Math.min(100, (used / limit) * 100) : 0
  return (
    <div className="meter">
      <div className="meter-label"><span>{label}</span><span>{Math.round(used)}{unit} / {limit}{unit}</span></div>
      <div className="meter-bar"><div className={pct > 85 ? 'meter-fill hot' : 'meter-fill'} style={{ width: `${pct}%` }} /></div>
    </div>
  )
}

export default function BudgetBar({ mission, timeline }: { mission: Mission; timeline: Timeline }) {
  const { t } = useTranslation()
  const b = mission.budget
  return (
    <div className="budget">
      <Meter label={t('mission.llmCalls')} used={b.llm_calls.used} limit={b.llm_calls.limit} />
      <Meter label={t('mission.time')} used={b.wall_s.used} limit={b.wall_s.limit} unit=" s" />
      <div className="counters">
        <span>{t('mission.rounds')}: <b>{timeline.rounds}</b></span>
        <span>{t('mission.replans')}: <b>{timeline.replans}</b></span>
        <span>{t('mission.rewrites')}: <b>{timeline.rewrites}</b></span>
      </div>
    </div>
  )
}
