// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// One mission: the live step log on the left, the teacher's part (review, draft, outcome) on the right.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, pick, type Agent, type Locale, type Mission, type MissionEvent } from '../api'
import BudgetBar from '../components/BudgetBar'
import { DraftReview, DraftView } from '../components/Draft'
import InputRequest from '../components/InputRequest'
import PhaseStrip from '../components/PhaseStrip'
import PlanReview from '../components/PlanReview'
import Timeline from '../components/Timeline'
import { buildTimeline } from '../timeline'

const TERMINAL = ['succeeded', 'failed', 'cancelled']
const REFRESH_ON = new Set(['mission.status', 'interrupt.opened', 'interrupt.resolved', 'artifact.version', 'budget', 'phase.finished'])

export default function MissionPage({ id, locale }: { id: string; locale: Locale }) {
  const { t } = useTranslation()
  const [mission, setMission] = useState<Mission | null>(null)
  const [agent, setAgent] = useState<Agent | null>(null)
  const [events, setEvents] = useState<MissionEvent[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const lastSeq = useRef(0)

  const refresh = useCallback(() => api.mission(id).then((m) => { setMission(m); return m }), [id])

  useEffect(() => {
    let stop: (() => void) | null = null
    let cancelled = false
    const follow = () => {
      stop = api.follow(id, lastSeq.current, (e) => {
        lastSeq.current = e.seq
        setEvents((prev) => [...prev, e])
        if (REFRESH_ON.has(e.type)) void refresh()
      }, () => {
        void refresh().then((m) => { if (!cancelled && !TERMINAL.includes(m.status)) setTimeout(follow, 1000) })
      })
    }
    ;(async () => {
      setEvents([])
      lastSeq.current = 0
      const m = await refresh()
      void api.agents().then((all) => setAgent(all.find((a) => a.id === m.agent.id) ?? null))
      const all: MissionEvent[] = []
      for (;;) {                       // the history, with timestamps; then live events over SSE
        const page = await api.events(id, lastSeq.current)
        all.push(...page.events)
        lastSeq.current = page.next_after
        if (page.events.length < 500) break
      }
      if (cancelled) return
      setEvents(all)
      if (!TERMINAL.includes(m.status)) follow()
    })().catch((e) => setError(String(e.message ?? e)))
    return () => { cancelled = true; stop?.() }
  }, [id, refresh])

  const timeline = useMemo(() => buildTimeline(events), [events])
  if (!mission) return error ? <p className="warn">{error}</p> : null
  const live = !TERMINAL.includes(mission.status)
  const formats = agent?.outputs.flatMap((o) => o.exports) ?? []
  const itr = mission.interrupt
  const where = [...timeline.steps].reverse().find((s) => (s.phase === 'planner' || s.phase === 'scripted_plan')
    && s.details.some((d) => /^\S+: /.test(d)))?.details ?? []

  const act = async (action: string, payload?: unknown, extra: { artifact_version?: number } = {}) => {
    if (!itr) return
    setBusy(true)
    setError('')
    try {
      setMission(await api.resume(mission.id, { interrupt_id: itr.id, action, payload, ...extra }))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const last = mission.outputs[mission.outputs.length - 1]

  return (
    <div className="mission">
      <div className="mission-head">
        <div>
          <h2>{pick(agent?.title, locale, mission.agent.id)}</h2>
          <div className="muted">{mission.input_titles.join(", ")} · <span className="mono">{mission.id}</span></div>
        </div>
        <span className={`chip big status-${mission.status}`}>{t(`status.${mission.status}`)}</span>
        {mission.plan_source && <span className="muted">{t('mission.planFrom')}: {t(`mission.planSource.${mission.plan_source}`, { defaultValue: mission.plan_source })}</span>}
        <span className="spacer" />
        {live && <button className="danger" onClick={() => void api.cancel(mission.id).then(setMission)}>{t('mission.cancel')}</button>}
        {mission.status === 'failed' && mission.outcome?.retryable && <button onClick={() => void api.retry(mission.id).then(setMission)}>{t('mission.retry')}</button>}
      </div>
      <BudgetBar mission={mission} timeline={timeline} />
      <PhaseStrip timeline={timeline} />
      <div className="mission-body">
        <section className="log">
          <h3>{t('mission.steps')} {live && <span className="live">● {t('mission.live')}</span>}</h3>
          <Timeline timeline={timeline} live={live} />
        </section>
        <aside className="side">
          {error && <p className="warn">{error}</p>}
          {itr?.kind === 'plan_review' && <PlanReview interrupt={itr} where={where} busy={busy} onAction={act} />}
          {itr?.kind === 'input_request' && <InputRequest interrupt={itr} locale={locale} busy={busy} onAction={act} />}
          {itr?.kind === 'output_review' && <DraftReview interrupt={itr} formats={formats} busy={busy} onAction={act} />}
          {!itr && last && <DraftView artifactId={last.artifact_id} version={last.version} formats={formats} />}
          {mission.outcome && mission.status !== 'succeeded' && (
            <section className="panel">
              <h3>{t('mission.outcome')}</h3>
              <p>{t(`outcome.${mission.outcome.code}`, { defaultValue: mission.outcome.code })}</p>
              {mission.outcome.message && <p className="muted">{mission.outcome.message}</p>}
            </section>
          )}
        </aside>
      </div>
    </div>
  )
}
