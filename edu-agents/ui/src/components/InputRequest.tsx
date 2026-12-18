// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// Two kinds of questions: missing inputs from `ensure` (answer = {need_id: value}) and the planner's
// question to the teacher (answer = {choice} or {text}).
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { pick, type Interrupt, type JsonSchema, type Locale, type Text } from '../api'

interface Need { id: string; prompt: Text }
type Full = Interrupt & { needs?: Need[]; origin?: string; payload_schema?: { answer?: JsonSchema } }

interface Props {
  interrupt: Interrupt
  locale: Locale
  busy: boolean
  onAction: (action: string, payload?: unknown) => void
}

export default function InputRequest({ interrupt, locale, busy, onAction }: Props) {
  const { t } = useTranslation()
  const itr = interrupt as Full
  const [values, setValues] = useState<Record<string, string>>({})
  const [text, setText] = useState('')
  const needs = itr.needs ?? []
  const props = itr.payload_schema?.answer?.properties ?? {}
  const numeric = (id: string) => ['integer', 'number'].includes(props[id]?.type ?? '')
  const complete = needs.every((n) => (values[n.id] ?? '').trim() !== '')
  return (
    <section className="panel">
      <h3>{t('interruptKind.input_request')}</h3>
      <p className="question">{pick(itr.prompt, locale)}</p>
      {needs.length > 0 ? (
        <>
          {needs.map((n) => (
            <label key={n.id} className="field">
              <span>{pick(n.prompt, locale, n.id)}</span>
              <input type={numeric(n.id) ? 'number' : 'text'} min={props[n.id]?.minimum} max={props[n.id]?.maximum}
                value={values[n.id] ?? ''} onChange={(e) => setValues({ ...values, [n.id]: e.target.value })} />
            </label>
          ))}
          <div className="actions">
            <button className="primary" disabled={busy || !complete} onClick={() => onAction('answer', Object.fromEntries(
              needs.map((n) => [n.id, numeric(n.id) ? Number(values[n.id]) : values[n.id].trim()])))}>{t('review.answer')}</button>
            {itr.actions.includes('cancel') && <button disabled={busy} onClick={() => onAction('cancel')}>{t('review.cancelEdit')}</button>}
          </div>
        </>
      ) : (
        <>
          {itr.why && <p className="muted">{itr.why}</p>}
          {itr.options?.length ? (
            <div className="chips">
              {itr.options.map((o) => (
                <button key={o} className="toggle" disabled={busy} onClick={() => onAction('answer', { choice: o })}>{o}</button>
              ))}
            </div>
          ) : null}
          <div className="redirect">
            <input type="text" value={text} onChange={(e) => setText(e.target.value)} />
            <button className="primary" disabled={busy || !text.trim()} onClick={() => onAction('answer', { text: text.trim() })}>
              {t('review.answer')}
            </button>
            {itr.actions.includes('cancel') && <button disabled={busy} onClick={() => onAction('cancel')}>{t('review.cancelEdit')}</button>}
          </div>
        </>
      )}
    </section>
  )
}
