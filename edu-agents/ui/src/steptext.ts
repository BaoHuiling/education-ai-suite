// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// The step log as sentences: the backend sends a message code and values next to its English text, and the
// templates under `log.` in the locale files turn them into the teacher's language. Unknown codes keep the text.
import type { TFunction } from 'i18next'
import i18n from './i18n'
import { asMsg, type Msg } from './msg'

function list(items: string[]): string {
  try {
    return new Intl.ListFormat(i18n.language, { type: 'conjunction' }).format(items)
  } catch {
    return items.join(', ')
  }
}

function value(t: TFunction, key: string, v: unknown): unknown {
  if (Array.isArray(v)) {
    if (key === 'problems') return v.map((p) => say(t, asMsg(p), String((p as Msg)?.text ?? p))).join(t('log.sep'))
    if (key === 'tools') return list(v.map((x) => t(`tool.${x}`, { defaultValue: String(x) })))
    return list(v.map(String))
  }
  if (key === 'type' || key === 'planned') return t(`qtype.${v}`, { defaultValue: String(v) })
  if (key === 'difficulty') return t(`difficulty.${v}`, { defaultValue: String(v) })
  if (key === 'reason') return t(`log.reason.${v}`, { defaultValue: String(v) })
  return v
}

/** ``msg`` as a sentence in the current language, or ``fallback`` when there is no template for it. */
export function say(t: TFunction, msg: Msg | null | undefined, fallback: string): string {
  if (!msg || !i18n.exists(`log.${msg.code}`)) return fallback
  const values: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(msg.values ?? {})) values[k] = value(t, k, v)
  return String(t(`log.${msg.code}`, values))
}
