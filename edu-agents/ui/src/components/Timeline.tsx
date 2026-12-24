// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// The step log: what the agent read, planned, checked and fixed, from the event stream alone.
import { useEffect, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import { duration } from '../format'
import { say } from '../steptext'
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
          {step.summary && <span className="step-summary">{say(t, step.summaryMsg, step.summary)}</span>}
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
              <li key={c.callId} className={c.ok === false ? 'call call-failed' : 'call'} title={c.tool}>
                <span className="call-tool">{t(`tool.${c.tool}`, { defaultValue: c.tool })}</span>
                {c.display && <span className="call-args">{say(t, c.displayMsg, c.display)}</span>}
                {c.summary !== undefined && (
                  <span className="call-result">→ {say(t, c.summaryMsg, c.summary)}
                    {c.error ? ` (${t(`log.error.${c.error}`, { defaultValue: c.error })})` : ''}</span>
                )}
              </li>
            ))}
          </ul>
        )}
        {step.models.length > 0 && (
          <ul className="models">
            {step.models.map((m, i) => (
              <li key={i} title={m.promptTokens !== null && m.completionTokens !== null
                ? t('mission.tokens', { prompt: m.promptTokens.toLocaleString(), completion: m.completionTokens.toLocaleString() })
                : undefined}>
                <span className="model-role">{t(`role.${m.role.split('/').pop()}`, { defaultValue: m.role.split('/').pop() })}</span>
                <span>{duration(m.latencyMs / 1000)}</span>
                {m.finishReason && m.finishReason !== 'stop' && m.finishReason !== 'tool_calls' && <span className="warn">{m.finishReason}</span>}
              </li>
            ))}
          </ul>
        )}
        {step.details.length > 0 && step.kind !== 'milestone' && (
          <ul className="details">{step.details.map((d, i) => <li key={i}>{say(t, step.detailMsgs?.[i], d)}</li>)}</ul>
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
