// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError, pick, type Agent, type Locale, type ScSession } from '../api'
import ParamsForm, { defaults } from '../components/ParamsForm'
import { when } from '../format'
import { go } from '../router'

export default function NewMission({ agentId, locale }: { agentId: string; locale: Locale }) {
  const { t } = useTranslation()
  const [agent, setAgent] = useState<Agent | null>(null)
  const [sources, setSources] = useState<string[]>([])
  const [source, setSource] = useState<string | undefined>()
  const [sessions, setSessions] = useState<ScSession[]>([])
  const [sessionError, setSessionError] = useState('')
  const [session, setSession] = useState('')
  const [params, setParams] = useState<Record<string, unknown>>({})
  const [goal, setGoal] = useState('')
  const [outLocale, setOutLocale] = useState<Locale>(locale)
  const [reviewPlan, setReviewPlan] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    void api.agents().then((all) => {
      const a = all.find((x) => x.id === agentId) ?? null
      setAgent(a)
      if (a) setParams(defaults(a.params_schema))
    })
  }, [agentId])
  useEffect(() => {
    setSessionError('')
    api.scSessions(source).then((r) => { setSources(r.sources); setSessions([...r.items].sort((a, b) => Number(b.importable) - Number(a.importable))) })
      .catch((e: ApiError) => { setSessions([]); setSessionError(e.message) })
  }, [source])

  if (!agent) return null
  const needsSession = agent.inputs.some((i) => i.type === 'sc.session' && i.required)
  const start = async () => {
    setBusy(true)
    setError('')
    try {
      const inputs = needsSession ? { session: { sc_session_id: session, ...(source ? { source } : {}) } } : {}
      const m = await api.start({ agent: agent.id, inputs, params, goal: goal.trim() || undefined, locale: outLocale,
        ...(agent.review.plan_review === 'optional' ? { review_plan: reviewPlan } : {}) })
      go(`/missions/${m.id}`)
    } catch (e) {
      setError((e as Error).message)
      setBusy(false)
    }
  }
  return (
    <div className="new">
      <h2>{t('new.title')} · {pick(agent.title, locale, agent.id)}</h2>
      {needsSession && (
        <section className="panel">
          <div className="panel-head">
            <h3>{t('new.session')}</h3>
            {sources.length > 1 && (
              <label className="inline">{t('new.source')}
                <select value={source ?? sources[0]} onChange={(e) => setSource(e.target.value)}>
                  {sources.map((s) => <option key={s} value={s}>{s}</option>)}
                </select>
              </label>
            )}
          </div>
          {sessionError && <p className="warn">{sessionError}</p>}
          {!sessionError && sessions.length === 0 && <p className="muted">{t('new.noSessions')}</p>}
          <ul className="sessions">
            {sessions.map((s) => (
              <li key={s.session_id} className={[s.session_id === session ? 'picked' : '', s.importable ? '' : 'disabled'].join(' ')}
                onClick={() => s.importable && setSession(s.session_id)}>
                <span className="mono">{s.session_id}</span>
                <span>{s.label ?? ''}</span>
                <span className="muted">{when(s.started_at)}</span>
                <span>{s.imported && <span className="chip soft">{t('new.imported')}</span>}
                  {!s.importable && <span className="chip soft">{t('new.notReady')}</span>}</span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section className="panel">
        <h3>{t('new.params')}</h3>
        <ParamsForm schema={agent.params_schema} value={params} locale={locale} onChange={setParams} />
        <label className="field wide">
          <span>{t('new.goal')}</span>
          <textarea rows={2} placeholder={t('new.goalHint')} value={goal} onChange={(e) => setGoal(e.target.value)} />
        </label>
        <div className="form-row">
          <label className="inline">{t('new.outputLanguage')}
            <select value={outLocale} onChange={(e) => setOutLocale(e.target.value as Locale)}>
              <option value="zh-CN">中文</option>
              <option value="en-US">English</option>
            </select>
          </label>
          {agent.review.plan_review === 'optional' && (
            <label className="check"><input type="checkbox" checked={reviewPlan} onChange={(e) => setReviewPlan(e.target.checked)} /> {t('new.reviewPlan')}</label>
          )}
        </div>
      </section>
      {error && <p className="warn">{error}</p>}
      <div className="actions">
        <button className="primary big" disabled={busy || (needsSession && !session)} onClick={() => void start()}>
          {busy ? t('new.starting') : needsSession && !session ? t('new.pickSession') : t('new.start')}
        </button>
      </div>
    </div>
  )
}
