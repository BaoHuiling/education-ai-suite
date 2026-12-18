// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import i18n from 'i18next'
import { initReactI18next } from 'react-i18next'
import enUS from './locales/en-US.json'
import zhCN from './locales/zh-CN.json'
import type { Locale } from './api'

const saved = localStorage.getItem('locale') as Locale | null
export const initialLocale: Locale = saved ?? (navigator.language.startsWith('zh') ? 'zh-CN' : 'en-US')

void i18n.use(initReactI18next).init({
  resources: { 'zh-CN': { translation: zhCN }, 'en-US': { translation: enUS } },
  lng: initialLocale,
  fallbackLng: 'en-US',
  interpolation: { escapeValue: false },
  showSupportNotice: false,
})

export function setLocale(locale: Locale): void {
  localStorage.setItem('locale', locale)
  document.documentElement.lang = locale
  void i18n.changeLanguage(locale)
}

export default i18n
