// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
// The material library: upload a class transcript, add a question to the item bank, and list or delete materials.
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError, type Material } from '../api'
import { when } from '../format'

const QTYPES = ['single_choice', 'multiple_choice', 'true_false', 'fill_blank', 'short_answer'] as const
const LEVELS = ['basic', 'medium', 'advanced'] as const
const KINDS = ['', 'sc.session', 'core.item', 'core.assessment'] as const

type Status = { kind: 'busy' | 'ok' | 'fail'; text: string } | null

/** Send an upload and wait for its import to finish; the message to show. */
async function uploadAndWait(form: FormData, t: (k: string, o?: Record<string, unknown>) => string): Promise<Status> {
  try {
    const { import_id } = await api.upload(form)
    for (let i = 0; i < 120; i++) {
      const rec = await api.importRecord(import_id)
      if (rec.status === 'done') return { kind: 'ok', text: t('materials.uploaded') }
      if (rec.status === 'failed') return { kind: 'fail', text: t('materials.uploadFailed', { reason: rec.error ?? '' }) }
      await new Promise((r) => setTimeout(r, 500))
    }
    return { kind: 'fail', text: t('materials.stillRunning') }
  } catch (e) {
    return { kind: 'fail', text: t('materials.uploadFailed', { reason: e instanceof ApiError ? e.message : String(e) }) }
  }
}

function StatusLine({ status }: { status: Status }) {
  if (!status) return null
  return <p className={status.kind === 'fail' ? 'warn' : 'muted'}>{status.text}</p>
}

function TranscriptForm({ onDone }: { onDone: () => void }) {
  const { t } = useTranslation()
  const [files, setFiles] = useState<Record<string, File | undefined>>({})
  const [f, setF] = useState({ sc_session_id: `upload-${new Date().toISOString().slice(0, 19).replace(/[-:T]/g, '')}`,
    subject: '', grade: '', date: '', language: 'zh' })
  const [status, setStatus] = useState<Status>(null)
  const ready = !!files.transcript_ts && !!f.sc_session_id.trim() && status?.kind !== 'busy'
  const submit = async () => {
    const form = new FormData()
    form.append('type', 'sc.session')
    for (const [role, file] of Object.entries(files)) if (file) form.append(role, file, file.name)
    const fields: Record<string, unknown> = { sc_session_id: f.sc_session_id.trim(), language: f.language }
    if (f.subject.trim()) fields.subject = f.subject.trim()
    if (f.grade) fields.grade = Number(f.grade)
    if (f.date) fields.date = f.date
    form.append('fields', JSON.stringify(fields))
    setStatus({ kind: 'busy', text: t('materials.uploading') })
    const result = await uploadAndWait(form, t)
    setStatus(result)
    if (result?.kind === 'ok') onDone()
  }
  const file = (role: string, accept: string, required = false) => (
    <label className="field">
      <span>{t(`materials.file.${role}`)}{required ? ' *' : ''}</span>
      <input type="file" accept={accept} onChange={(e) => setFiles({ ...files, [role]: e.target.files?.[0] })} />
    </label>
  )
  return (
    <section className="panel">
      <h3>{t('materials.transcriptTitle')}</h3>
      <p className="muted">{t('materials.transcriptHint')}</p>
      <div className="form-grid">
        {file('transcript_ts', '.txt,text/plain', true)}
        {file('summary', '.md,.txt,text/markdown,text/plain')}
        {file('topics', '.json,application/json')}
        <label className="field"><span>{t('materials.sessionId')} *</span>
          <input value={f.sc_session_id} onChange={(e) => setF({ ...f, sc_session_id: e.target.value })} /></label>
        <label className="field"><span>{t('materials.subject')}</span>
          <input value={f.subject} onChange={(e) => setF({ ...f, subject: e.target.value })} /></label>
        <label className="field"><span>{t('materials.grade')}</span>
          <input type="number" min={1} max={12} value={f.grade} onChange={(e) => setF({ ...f, grade: e.target.value })} /></label>
        <label className="field"><span>{t('materials.date')}</span>
          <input type="date" value={f.date} onChange={(e) => setF({ ...f, date: e.target.value })} /></label>
        <label className="field"><span>{t('materials.language')}</span>
          <select value={f.language} onChange={(e) => setF({ ...f, language: e.target.value })}>
            <option value="zh">中文</option><option value="en">English</option>
          </select></label>
      </div>
      <div className="actions"><button className="primary" disabled={!ready} onClick={() => void submit()}>{t('materials.upload')}</button></div>
      <StatusLine status={status} />
    </section>
  )
}

const EMPTY_ITEM = { stem: '', type: 'single_choice', options: '', answer: '', explanation: '', knowledge_points: '',
  difficulty: 'basic', subject: '', grade: '' }

function ItemForm({ onDone }: { onDone: () => void }) {
  const { t } = useTranslation()
  const [it, setIt] = useState(EMPTY_ITEM)
  const [status, setStatus] = useState<Status>(null)
  const choice = it.type === 'single_choice' || it.type === 'multiple_choice'
  const ready = !!it.stem.trim() && !!it.answer.trim() && status?.kind !== 'busy'
  const submit = async () => {
    const fields: Record<string, unknown> = { stem: it.stem.trim(), type: it.type, answer: it.answer.trim(),
      difficulty: it.difficulty, status: 'approved', source: 'teacher' }
    if (choice) fields.options = it.options.split('\n').map((o) => o.trim()).filter(Boolean)
    if (it.explanation.trim()) fields.explanation = it.explanation.trim()
    const points = it.knowledge_points.split(/[,，、;；\n]/).map((p) => p.trim()).filter(Boolean)
    if (points.length) fields.knowledge_points = points
    if (it.subject.trim()) fields.subject = it.subject.trim()
    if (it.grade) fields.grade = Number(it.grade)
    const form = new FormData()
    form.append('type', 'core.item')
    form.append('title', it.stem.trim().slice(0, 80))
    form.append('fields', JSON.stringify(fields))
    setStatus({ kind: 'busy', text: t('materials.uploading') })
    const result = await uploadAndWait(form, t)
    setStatus(result)
    if (result?.kind === 'ok') { setIt(EMPTY_ITEM); onDone() }
  }
  return (
    <section className="panel">
      <h3>{t('materials.itemTitle')}</h3>
      <p className="muted">{t('materials.itemHint')}</p>
      <div className="form-grid">
        <label className="field wide"><span>{t('review.stem')} *</span>
          <textarea rows={3} value={it.stem} onChange={(e) => setIt({ ...it, stem: e.target.value })} /></label>
        <label className="field"><span>{t('materials.qtype')}</span>
          <select value={it.type} onChange={(e) => setIt({ ...it, type: e.target.value })}>
            {QTYPES.map((q) => <option key={q} value={q}>{t(`qtype.${q}`)}</option>)}
          </select></label>
        <label className="field"><span>{t('materials.difficulty')}</span>
          <select value={it.difficulty} onChange={(e) => setIt({ ...it, difficulty: e.target.value })}>
            {LEVELS.map((l) => <option key={l} value={l}>{t(`difficulty.${l}`)}</option>)}
          </select></label>
        {choice && (
          <label className="field wide"><span>{t('review.options')}</span>
            <textarea rows={4} placeholder={'A. …\nB. …'} value={it.options}
              onChange={(e) => setIt({ ...it, options: e.target.value })} /></label>
        )}
        <label className="field wide"><span>{t('review.answerKey')} *</span>
          <input value={it.answer} onChange={(e) => setIt({ ...it, answer: e.target.value })} /></label>
        <label className="field wide"><span>{t('review.explanation')}</span>
          <textarea rows={2} value={it.explanation} onChange={(e) => setIt({ ...it, explanation: e.target.value })} /></label>
        <label className="field wide"><span>{t('materials.knowledgePoints')}</span>
          <input value={it.knowledge_points} onChange={(e) => setIt({ ...it, knowledge_points: e.target.value })} /></label>
        <label className="field"><span>{t('materials.subject')}</span>
          <input value={it.subject} onChange={(e) => setIt({ ...it, subject: e.target.value })} /></label>
        <label className="field"><span>{t('materials.grade')}</span>
          <input type="number" min={1} max={12} value={it.grade} onChange={(e) => setIt({ ...it, grade: e.target.value })} /></label>
      </div>
      <div className="actions"><button className="primary" disabled={!ready} onClick={() => void submit()}>{t('materials.addItem')}</button></div>
      <StatusLine status={status} />
    </section>
  )
}

function Library({ version }: { version: number }) {
  const { t } = useTranslation()
  const [kind, setKind] = useState('')
  const [q, setQ] = useState('')
  const [items, setItems] = useState<Material[]>([])
  const [error, setError] = useState('')
  const load = useCallback(() => {
    api.materials(kind || undefined, q.trim() || undefined)
      .then((r) => { setItems(r.items); setError('') })
      .catch((e) => setError(String(e instanceof ApiError ? e.message : e)))
  }, [kind, q])
  useEffect(() => { load() }, [load, version])
  const remove = async (m: Material) => {
    if (!window.confirm(t('materials.confirmDelete', { title: m.title }))) return
    try { await api.deleteMaterial(m.id); load() } catch (e) { setError(String(e instanceof ApiError ? e.message : e)) }
  }
  return (
    <section className="panel">
      <h3>{t('materials.library')}</h3>
      <div className="form-row">
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          {KINDS.map((k) => <option key={k} value={k}>{t(`materials.kind.${k || 'all'}`)}</option>)}
        </select>
        <input className="grow" placeholder={t('materials.search')} value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {error && <p className="warn">{error}</p>}
      {items.length === 0 ? <p className="muted">{t('materials.empty')}</p> : (
        <ul className="list">
          {items.map((m) => (
            <li key={m.id} className="material-row">
              <span className="chip soft">{t(`materials.kind.${m.type}`, { defaultValue: m.type })}</span>
              <span>{m.title} <span className="muted">· v{m.version}</span></span>
              <span className="muted">{when(m.created_at)}</span>
              <button className="danger" onClick={() => void remove(m)}>{t('materials.delete')}</button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

export default function Materials() {
  const { t } = useTranslation()
  const [version, setVersion] = useState(0)          // bumped after an upload so the list reloads
  const done = () => setVersion((v) => v + 1)
  return (
    <div className="materials">
      <h2>{t('materials.title')}</h2>
      <TranscriptForm onDone={done} />
      <ItemForm onDone={done} />
      <Library version={version} />
    </div>
  )
}
