// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// The step log: what the agent read, planned, checked and fixed, from the event stream alone.
import { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { duration } from '../format'
import { seconds, type Step, type Timeline as TL } from '../timeline'

function StepCard({ step, live }: { step: Step; live: boolean }) {
  const { t } = useTranslation()
  const took = seconds(step.startedAt, step.finishedAt)
  const label = t(`phase.${step.phase}`, { defaultValue: step.phase })
  return (
    <li className={`step step-${step.kind} tone-${step.tone} state-${step.state}`}>
      <div className="step-rail"><span className="step-dot" /></div>
      <div className="step-body">
        <div className="step-head">
          {step.kind !== 'milestone' && <span className={`kind kind-${step.kind}`}>{t(`kind.${step.kind}`)}</span>}
          <span className="step-title">{label}{step.round ? ` · ${step.round}` : ''}{step.runs ? ` ×${step.runs}` : ''}</span>
          {step.kind === 'milestone' && step.summary && <span className="step-summary">{step.summary}</span>}
          {step.kind !== 'milestone' && step.summary && <span className="step-summary">{step.summary}</span>}
          <span className="step-time">
            {step.state === 'active' && live ? <span className="spinner" /> : duration(took)}
          </span>
        </div>
        {step.kind === 'interrupt' && (
          <div className="step-note">{step.state === 'waiting' ? t('mission.waitingFor')
            : t('mission.teacherDid', { action: t(`review.${step.action}`, { defaultValue: step.action }) })}</div>
        )}
        {step.tools.length > 0 && (
          <ul className="calls">
            {step.tools.map((c) => (
              <li key={c.callId} className={c.ok === false ? 'call call-failed' : 'call'}>
                <code>{c.tool}</code>
                {c.display && <span className="call-args">{c.display}</span>}
                {c.summary !== undefined && <span className="call-result">→ {c.summary}{c.error ? ` (${c.error})` : ''}</span>}
              </li>
            ))}
          </ul>
        )}
        {step.models.length > 0 && (
          <ul className="models">
            {step.models.map((m, i) => (
              <li key={i}>
                <span className="model-role">{m.role.split('/').pop()}</span>
                <span>{duration(m.latencyMs / 1000)}</span>
                {m.promptTokens !== null && m.completionTokens !== null && (
                  <span>{t('mission.tokens', { prompt: m.promptTokens.toLocaleString(), completion: m.completionTokens.toLocaleString() })}</span>
                )}
                {m.finishReason && m.finishReason !== 'stop' && m.finishReason !== 'tool_calls' && <span className="warn">{m.finishReason}</span>}
              </li>
            ))}
          </ul>
        )}
        {step.details.length > 0 && step.kind !== 'milestone' && (
          <ul className="details">{step.details.map((d, i) => <li key={i}>{d}</li>)}</ul>
        )}
      </div>
    </li>
  )
}

export default function Timeline({ timeline, live }: { timeline: TL; live: boolean }) {
  const { t } = useTranslation()
  const end = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (live) end.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }, [timeline.steps.length, live])
  if (!timeline.steps.length) return <p className="muted">{t('mission.noEvents')}</p>
  return (
    <>
      <ol className="timeline">
        {timeline.steps.map((s) => <StepCard key={s.key} step={s} live={live} />)}
      </ol>
      <div ref={end} />
    </>
  )
}
