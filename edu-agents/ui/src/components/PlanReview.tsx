// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import type { Interrupt } from '../api'
import LessonPoints from './LessonPoints'
import { asMsg } from '../msg'
import { say } from '../steptext'

interface Props {
  interrupt: Interrupt
  where: string[]            // the planner's description of each slot (from the step log)
  busy: boolean
  onAction: (action: string, payload?: unknown) => void
}

export default function PlanReview({ interrupt, where, busy, onAction }: Props) {
  const { t } = useTranslation()
  const [comment, setComment] = useState('')
  const slots = interrupt.plan?.slots ?? []
  const line = (id: string) => where.find((w) => w.startsWith(`${id}:`))?.split(', ').slice(2).join(', ')
  return (
    <section className="panel">
      <h3>{t('interruptKind.plan_review')}</h3>
      {interrupt.problems?.length ? (
        <div className="callout fix"><b>{t('review.problems')}</b><ul>{interrupt.problems.map((p, i) => <li key={i}>{say(t, asMsg(interrupt.problems_msgs?.[i]), p)}</li>)}</ul></div>
      ) : null}
      <LessonPoints points={interrupt.plan?.lesson_knowledge_points} chosen={slots.map((s) => s.knowledge_point)} />
      <h4>{t('review.planSlots')}</h4>
      <table className="slots">
        <tbody>
          {slots.map((s) => (
            <tr key={s.id}>
              <td className="slot-id">{s.id}</td>
              <td>{t(`qtype.${s.type}`, { defaultValue: s.type })}</td>
              <td>{t(`difficulty.${s.difficulty}`, { defaultValue: s.difficulty })}</td>
              <td>{s.knowledge_point}</td>
              <td className="muted">{s.source === 'bank' ? t('review.fromBank') : line(s.id) ?? `${s.evidence.length}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="actions">
        {interrupt.actions.includes('approve') && <button className="primary" disabled={busy} onClick={() => onAction('approve')}>{t('review.approve')}</button>}
        {interrupt.actions.includes('reject') && <button className="danger" disabled={busy} onClick={() => onAction('reject')}>{t('review.reject')}</button>}
      </div>
      {interrupt.actions.includes('redirect') && (
        <div className="redirect">
          <textarea placeholder={t('review.comment')} value={comment} onChange={(e) => setComment(e.target.value)} rows={2} />
          <button disabled={busy || !comment.trim()} onClick={() => onAction('redirect', { comment: comment.trim() })}>{t('review.redirect')}</button>
        </div>
      )}
    </section>
  )
}
