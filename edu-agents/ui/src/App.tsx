// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, type Locale } from './api'
import { initialLocale, setLocale } from './i18n'
import Home from './pages/Home'
import Materials from './pages/Materials'
import MissionPage from './pages/MissionPage'
import NewMission from './pages/NewMission'
import Sidebar from './components/Sidebar'
import { go, useRoute } from './router'

export default function App() {
  const { t } = useTranslation()
  const [locale, setLoc] = useState<Locale>(initialLocale)
  const [online, setOnline] = useState<boolean | null>(null)
  const route = useRoute()
  useEffect(() => {
    const check = () => void api.health().then(() => setOnline(true)).catch(() => setOnline(false))
    check()
    const timer = setInterval(check, 10000)
    return () => clearInterval(timer)
  }, [])
  const switchTo = (l: Locale) => { setLocale(l); setLoc(l) }
  let page = <Home />
  if (route[0] === 'new' && route[1]) page = <NewMission key={route[1]} agentId={route[1]} locale={locale} />
  if (route[0] === 'missions' && route[1]) page = <MissionPage key={route[1]} id={route[1]} locale={locale} />
  if (route[0] === 'materials') page = <Materials />
  return (
    <div className="app">
      <header className="topbar">
        <button className="brand" onClick={() => go('/')}>
          <span className="logo">◆</span> {t('app.title')} <span className="muted">· {t('app.subtitle')}</span>
        </button>
        <span className="spacer" />
        <span className={`dot ${online === false ? 'off' : online ? 'on' : ''}`} title={t('app.backend')} />
        {online === false && <span className="warn">{t('app.offline')}</span>}
        <div className="lang">
          <button className={locale === 'zh-CN' ? 'on' : ''} onClick={() => switchTo('zh-CN')}>中文</button>
          <button className={locale === 'en-US' ? 'on' : ''} onClick={() => switchTo('en-US')}>EN</button>
        </div>
      </header>
      <div className="shell">
        <Sidebar locale={locale} mission={route[0] === 'missions' ? route[1] : undefined}
          agent={route[0] === 'new' ? route[1] : undefined} library={route[0] === 'materials'} />
        <main className="content">{page}</main>
      </div>
    </div>
  )
}
