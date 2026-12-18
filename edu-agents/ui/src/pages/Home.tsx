// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, pick, type Agent, type Locale, type Mission, type Review } from '../api'
import { when } from '../format'
import { go } from '../router'

export default function Home({ locale }: { locale: Locale }) {
  const { t } = useTranslation()
  const [agents, setAgents] = useState<Agent[]>([])
  const [reviews, setReviews] = useState<Review[]>([])
  const [missions, setMissions] = useState<Mission[]>([])
  useEffect(() => {
    const load = () => {
      void api.agents().then(setAgents).catch(() => {})
      void api.reviews().then(setReviews).catch(() => {})
      void api.missions().then((r) => setMissions(r.items)).catch(() => {})
    }
    load()
    const timer = setInterval(load, 5000)
    return () => clearInterval(timer)
  }, [])
  const title = (id: string) => pick(agents.find((a) => a.id === id)?.title, locale, id)
  return (
    <div className="home">
      <section>
        <h2>{t('home.agents')}</h2>
        <div className="cards">
          {agents.map((a) => (
            <div key={a.id} className={a.available ? 'card' : 'card disabled'}>
              <h3>{pick(a.title, locale, a.id)}</h3>
              <p className="muted">{pick(a.description, locale)}</p>
              {a.available
                ? <button className="primary" onClick={() => go(`/new/${a.id}`)}>{t('home.start')}</button>
                : <Unavailable agent={a} />}
            </div>
          ))}
        </div>
      </section>
      <section>
        <h2>{t('home.reviews')} {reviews.length > 0 && <span className="badge">{reviews.length}</span>}</h2>
        {reviews.length === 0 ? <p className="muted">{t('home.noReviews')}</p> : (
          <ul className="list">
            {reviews.map((r) => (
              <li key={r.interrupt.id} onClick={() => go(`/missions/${r.mission_id}`)}>
                <span className="chip chip-waiting">{t(`interruptKind.${r.interrupt.kind}`)}</span>
                <span>{title(r.agent.id)} <span className="muted">· {r.input_titles.join(', ')}</span></span>
                <span className="muted">{when(r.opened_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h2>{t('home.recent')}</h2>
        {missions.length === 0 ? <p className="muted">{t('home.noMissions')}</p> : (
          <ul className="list">
            {missions.map((m) => (
              <li key={m.id} onClick={() => go(`/missions/${m.id}`)}>
                <span className={`chip status-${m.status}`}>{t(`status.${m.status}`)}</span>
                <span>{title(m.agent.id)} <span className="muted">· {m.input_titles.join(', ')}</span></span>
                <span className="muted">{when(m.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}

// SC not running is the usual reason, and the teacher can fix it: say so in their language, and keep
// the backend's English reason underneath for support. The page reloads the agents every 5 s.
function Unavailable({ agent }: { agent: Agent }) {
  const { t } = useTranslation()
  const hint = agent.unavailable_code === 'sc_unreachable' ? t('home.scDown')
    : agent.unavailable_code === 'sc_unhealthy' ? t('home.scNotReady') : null
  if (!hint) return <p className="warn">{t('home.unavailable')}: {agent.unavailable_reason}</p>
  return (
    <>
      <p className="warn">{hint}</p>
      <p className="muted reason">{agent.unavailable_reason}</p>
    </>
  )
}
