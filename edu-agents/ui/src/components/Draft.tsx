// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// The draft (questions with their class times) and the teacher's review actions.
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, type Artifact, type Interrupt, type Item } from '../api'
import { classTimes, clock } from '../format'
import { saveFile } from '../platform'
import { asMsg } from '../msg'
import { say } from '../steptext'
import LessonPoints from './LessonPoints'

const EDITABLE = ['slot_id', 'type', 'stem', 'options', 'answer', 'explanation', 'knowledge_point', 'difficulty'] as const

function ItemCard({ item, n, artifact, children }: { item: Item; n: number; artifact: Artifact; children?: React.ReactNode }) {
  const { t } = useTranslation()
  return (
    <article className="item">
      <div className="item-head">
        <span className="item-no">{n}</span>
        <span className="chip">{t(`qtype.${item.type}`, { defaultValue: item.type })}</span>
        {item.difficulty && <span className="chip soft">{t(`difficulty.${item.difficulty}`, { defaultValue: item.difficulty })}</span>}
        {item.bank_item_id && <span className="chip soft">{t('review.fromBank')}</span>}
        {item.teacher_edited && <span className="chip soft">{t('review.teacherEdited')}</span>}
      </div>
      <p className="stem">{item.stem}</p>
      {item.options?.length ? <ul className="options">{item.options.map((o, i) => <li key={i}>{o}</li>)}</ul> : null}
      <div className="key">
        {item.knowledge_point && <div><b>{t('review.knowledgePoint')}:</b> {item.knowledge_point}</div>}
        <div><b>{t('review.answerKey')}:</b> {item.answer}</div>
        {item.explanation && <div><b>{t('review.explanation')}:</b> {item.explanation}</div>}
        {item.evidence?.length ? <div className="muted"><b>{t('review.fromClass')}:</b> {classTimes(item.evidence, artifact.evidence)}</div> : null}
        {item.excerpts?.length ? (
          <details className="excerpts">
            <summary>{t('review.excerpts')}</summary>
            {item.excerpts.map((e) => <p key={e.seg_id}><span className="muted">{clock(e.start_s)}–{clock(e.end_s)}</span> {e.text}</p>)}
          </details>
        ) : null}
      </div>
      {children}
    </article>
  )
}

function ExportButtons({ artifact, formats }: { artifact: Artifact; formats: string[] }) {
  const { t } = useTranslation()
  const [note, setNote] = useState('')
  const run = async (fmt: string) => {
    try {
      const { name, bytes } = await api.export(artifact.id, fmt, artifact.version)
      const where = await saveFile(name, bytes)
      if (where) setNote(t('review.exported', { path: where }))
    } catch (e) {
      setNote(String((e as Error).message))
    }
  }
  return (
    <div className="actions">
      {formats.map((f) => <button key={f} onClick={() => void run(f)}>{t('review.export')} {f.toUpperCase()}</button>)}
      {note && <span className="muted">{note}</span>}
    </div>
  )
}

export function DraftView({ artifactId, version, formats }: { artifactId: string; version: number; formats: string[] }) {
  const { t } = useTranslation()
  const [art, setArt] = useState<Artifact | null>(null)
  useEffect(() => { void api.artifact(artifactId, version).then(setArt) }, [artifactId, version])
  if (!art) return null
  return (
    <section className="panel">
      <h3>{art.title} <span className="muted">· {t('mission.version')} {art.version}</span></h3>
      <LessonPoints points={art.content?.plan?.lesson_knowledge_points} chosen={(art.content?.items ?? []).map((i) => i.knowledge_point)} />
      {(art.content?.items ?? []).map((it, i) => <ItemCard key={it.slot_id} item={it} n={i + 1} artifact={art} />)}
      <ExportButtons artifact={art} formats={formats} />
    </section>
  )
}

interface ReviewProps {
  interrupt: Interrupt
  formats: string[]
  busy: boolean
  onAction: (action: string, payload?: unknown, extra?: { artifact_version?: number }) => void
}

export function DraftReview({ interrupt, formats, busy, onAction }: ReviewProps) {
  const { t } = useTranslation()
  const ref = interrupt.artifact!
  const [art, setArt] = useState<Artifact | null>(null)
  const [mode, setMode] = useState<'view' | 'revise' | 'edit'>('view')
  const [picked, setPicked] = useState<Record<string, string>>({})
  const [edits, setEdits] = useState<Item[]>([])
  const [comment, setComment] = useState('')
  useEffect(() => {
    setMode('view')
    void api.artifact(ref.artifact_id, ref.version).then((a) => { setArt(a); setEdits(a.content?.items ?? []) })
  }, [ref.artifact_id, ref.version])
  if (!art) return null
  const items = art.content?.items ?? []
  const can = (a: string) => interrupt.actions.includes(a)
  const change = (i: number, patch: Partial<Item>) => setEdits(edits.map((e, k) => (k === i ? { ...e, ...patch } : e)))
  const saveEdit = () => onAction('edit', { content: { ...art.content, items: edits.map((e) =>
    Object.fromEntries(EDITABLE.filter((k) => e[k] !== undefined).map((k) => [k, e[k]]))) } })

  return (
    <section className="panel">
      <h3>{t('interruptKind.output_review')} <span className="muted">· {t('mission.version')} {art.version}</span></h3>
      {[...(interrupt.edit_problems ?? [])].length ? (
        <div className="callout fail"><ul>{interrupt.edit_problems!.map((p, i) =>
          <li key={i}>{say(t, asMsg(interrupt.edit_problems_msgs?.[i]), p)}</li>)}</ul></div>
      ) : null}
      {interrupt.warnings?.length ? (
        <div className="callout fix"><b>{t('review.warnings')}</b><ul>{interrupt.warnings.map((w, i) =>
          <li key={i}>{say(t, asMsg(interrupt.warnings_msgs?.[i]), w)}</li>)}</ul></div>
      ) : null}
      <LessonPoints points={art.content?.plan?.lesson_knowledge_points} chosen={items.map((i) => i.knowledge_point)} />

      {mode === 'edit' ? edits.map((it, i) => (
        <article className="item editing" key={it.slot_id}>
          <div className="item-head"><span className="item-no">{i + 1}</span><span className="chip">{t(`qtype.${it.type}`)}</span></div>
          <label className="field wide"><span>{t('review.stem')}</span>
            <textarea rows={3} value={it.stem} onChange={(e) => change(i, { stem: e.target.value })} /></label>
          {it.options?.length ? (
            <label className="field wide"><span>{t('review.options')}</span>
              <textarea rows={4} value={it.options.join('\n')} onChange={(e) => change(i, { options: e.target.value.split('\n') })} /></label>
          ) : null}
          <label className="field wide"><span>{t('review.knowledgePoint')}</span>
            <input value={it.knowledge_point ?? ''} onChange={(e) => change(i, { knowledge_point: e.target.value })} /></label>
          <label className="field wide"><span>{t('review.answerKey')}</span>
            <input value={it.answer} onChange={(e) => change(i, { answer: e.target.value })} /></label>
          <label className="field wide"><span>{t('review.explanation')}</span>
            <textarea rows={2} value={it.explanation ?? ''} onChange={(e) => change(i, { explanation: e.target.value })} /></label>
        </article>
      )) : items.map((it, i) => (
        <ItemCard key={it.slot_id} item={it} n={i + 1} artifact={art}>
          {mode === 'revise' && (
            <div className="revise">
              <label className="check"><input type="checkbox" checked={it.slot_id in picked}
                onChange={(e) => {
                  const next = { ...picked }
                  if (e.target.checked) next[it.slot_id] = ''
                  else delete next[it.slot_id]
                  setPicked(next)
                }} /> {t('review.revise')}</label>
              {it.slot_id in picked && (
                <input placeholder={t('review.feedbackFor')} value={picked[it.slot_id]}
                  onChange={(e) => setPicked({ ...picked, [it.slot_id]: e.target.value })} />
              )}
            </div>
          )}
        </ItemCard>
      ))}

      <div className="actions sticky">
        {mode === 'view' && <>
          {can('approve') && <button className="primary" disabled={busy} onClick={() => onAction('approve', undefined, { artifact_version: art.version })}>{t('review.approve')}</button>}
          {can('revise') && <button disabled={busy} onClick={() => setMode('revise')}>{t('review.revise')}</button>}
          {can('edit') && <button disabled={busy} onClick={() => setMode('edit')}>{t('review.edit')}</button>}
          {can('regenerate') && <button disabled={busy} onClick={() => onAction('regenerate')}>{t('review.regenerate')}</button>}
          {can('reject') && <button className="danger" disabled={busy} onClick={() => onAction('reject')}>{t('review.reject')}</button>}
        </>}
        {mode === 'revise' && <>
          <span className="muted">{t('review.selectToRevise')}</span>
          <button className="primary" disabled={busy || !Object.keys(picked).length} onClick={() => onAction('revise', {
            targets: Object.keys(picked),
            feedback: Object.fromEntries(Object.entries(picked).filter(([, v]) => v.trim()).map(([k, v]) => [k, v.trim()])),
          })}>{t('review.send')}</button>
          <button onClick={() => setMode('view')}>{t('review.cancelEdit')}</button>
        </>}
        {mode === 'edit' && <>
          <button className="primary" disabled={busy} onClick={saveEdit}>{t('review.save')}</button>
          <button onClick={() => { setEdits(items); setMode('view') }}>{t('review.cancelEdit')}</button>
        </>}
      </div>
      {mode === 'view' && can('redirect') && (
        <div className="redirect">
          <textarea placeholder={t('review.comment')} value={comment} onChange={(e) => setComment(e.target.value)} rows={2} />
          <button disabled={busy || !comment.trim()} onClick={() => onAction('redirect', { comment: comment.trim() })}>{t('review.redirect')}</button>
        </div>
      )}
      {mode === 'view' && <ExportButtons artifact={art} formats={formats} />}
    </section>
  )
}
