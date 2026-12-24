// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { useTranslation } from 'react-i18next'

/** The right-hand side before a mission or an agent is picked in the sidebar. */
export default function Home() {
  const { t } = useTranslation()
  return <div className="empty"><p className="muted">{t('home.pickOne')}</p></div>
}
