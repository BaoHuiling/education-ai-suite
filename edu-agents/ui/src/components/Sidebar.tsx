// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// Left column: the agents a teacher can start, and every mission, newest first. Reloads every 5 s.
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, pick, type Agent, type Locale, type Mission } from '../api'
import { when } from '../format'
import { go } from '../router'

export default function Sidebar({ locale, mission, agent, library }:
  { locale: Locale; mission?: string; agent?: string; library?: boolean }) {
  const { t } = useTranslation()
  const [agents, setAgents] = useState<Agent[]>([])
  const [missions, setMissions] = useState<Mission[]>([])
  useEffect(() => {
    const load = () => {
      void api.agents().then(setAgents).catch(() => {})
      void api.missions().then((r) => setMissions(r.items)).catch(() => {})
    }
    load()
    const timer = setInterval(load, 5000)
    return () => clearInterval(timer)
  }, [])
  const title = (id: string) => pick(agents.find((a) => a.id === id)?.title, locale, id)
  const waiting = missions.filter((m) => m.status === 'waiting').length
  return (
    <aside className="sidebar">
      <button className={`library-link${library ? ' on' : ''}`} onClick={() => go('/materials')}>{t('materials.title')}</button>
      <section>
        <h2>{t('home.agents')}</h2>
        {agents.map((a) => (
          <div key={a.id} className={`agent${a.available ? '' : ' disabled'}${a.id === agent ? ' on' : ''}`}>
            <div className="agent-title">{pick(a.title, locale, a.id)}</div>
            <div className="muted agent-desc">{pick(a.description, locale)}</div>
            {a.available
              ? <button className="primary" onClick={() => go(`/new/${a.id}`)}>{t('home.start')}</button>
              : <Unavailable agent={a} />}
          </div>
        ))}
      </section>
      <section>
        <h2>{t('home.missions')} {waiting > 0 && <span className="badge" title={t('home.reviews')}>{waiting}</span>}</h2>
        {missions.length === 0 ? <p className="muted">{t('home.noMissions')}</p> : (
          <ul className="mission-list">
            {missions.map((m) => (
              <li key={m.id} className={m.id === mission ? 'on' : ''} onClick={() => go(`/missions/${m.id}`)}>
                <div className="ml-top">
                  <span className={`chip status-${m.status}`}>{t(`status.${m.status}`)}</span>
                  <span className="muted ml-time">{when(m.created_at)}</span>
                </div>
                <div className="ml-title">{title(m.agent.id)}</div>
                <div className="muted ml-input">{m.input_titles.join(', ')}</div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </aside>
  )
}

// SC not running is the usual reason, and the teacher can fix it: say so in their language, and keep
// the backend's English reason underneath for support.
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
