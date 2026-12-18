// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { CoursePrep } from '../../hooks/useCoursePrep';
import { describeError } from '../../hooks/useCoursePrep';
import { OUTPUT_KINDS } from '../../services/coursePrepApi';
import type { CoursePrepLanguage, CoursePrepOutput, MaterialInfo } from '../../services/coursePrepApi';
import MaterialPreview from './MaterialPreview';

export interface Prefs {
  outputs: CoursePrepOutput[];
  durationMin: number;
  instructions: string;
  rebuildOutline: boolean;
}

interface CourseInputsProps {
  cp: CoursePrep;
  prefs: Prefs;
  onPrefs: (next: Prefs) => void;
  onGenerate: () => void;
}

const KIND_ICON: Record<MaterialInfo['kind'], string> = { text: '📄', pdf: '📕', pptx: '📊', docx: '📘' };

const CourseInputs: React.FC<CourseInputsProps> = ({ cp, prefs, onPrefs, onGenerate }) => {
  const { t } = useTranslation();
  const { course, capabilities, running, uploading } = cp;
  const fileInput = useRef<HTMLInputElement | null>(null);
  const [dragging, setDragging] = useState(false);
  const [pasting, setPasting] = useState(false);
  const [pasted, setPasted] = useState('');
  const [title, setTitle] = useState('');
  const [audience, setAudience] = useState('');
  const [previewing, setPreviewing] = useState<MaterialInfo | null>(null);

  useEffect(() => {
    setTitle(course?.title ?? '');
    setAudience(course?.audience ?? '');
  }, [course?.course_id, course?.title, course?.audience]);

  // Reading a file in the background must not stop editing or adding more; only a running job locks the form.
  const locked = running;
  // Switching or deleting the course, and generating, wait for pending uploads.
  const courseLocked = running || uploading;
  const materials = course?.materials ?? [];
  const limits = capabilities?.limits;
  const extensions = (capabilities?.formats ?? []).map((f) => f.extension);
  const accept = extensions.join(',');

  const addFiles = (list: FileList | File[] | null) => {
    const files = list ? Array.from(list) : [];
    if (files.length) cp.addMaterials(files);
  };

  const addPasted = async () => {
    if (!pasted.trim()) return;
    const content = pasted;
    setPasted('');
    setPasting(false);
    await cp.addMaterials([], { text: content, name: t('coursePrep.pastedName', 'pasted-text.txt') });
  };

  const toggleOutput = (kind: CoursePrepOutput) => {
    const has = prefs.outputs.includes(kind);
    onPrefs({ ...prefs, outputs: has ? prefs.outputs.filter((k) => k !== kind) : [...prefs.outputs, kind] });
  };

  const blocker = uploading
    ? t('coursePrep.waitReading', 'Wait for the files to finish reading.')
    : !materials.length
    ? t('coursePrep.needMaterials', 'Add at least one material first.')
    : !prefs.outputs.length
      ? t('coursePrep.needOutputs', 'Choose at least one output.')
      : '';

  const showStaleNote = !!course?.outline.exists && course.outline.stale;
  // Nothing started yet: a drop or paste creates the course, so no controls besides the intake.
  const starting = !course;

  return (
    <div className={`cp-inputs${starting ? ' cp-start' : ''}`}>
      {(course || cp.courses.length > 0) && (
      <section className="cp-card">
        <div className="cp-card-head">
          <h3>{t('coursePrep.course', 'Course')}</h3>
          <div className="cp-course-actions">
            <select
              aria-label={t('coursePrep.chooseCourse', 'Choose a course')}
              value={course?.course_id ?? ''}
              disabled={courseLocked}
              onChange={(e) => cp.selectCourse(e.target.value || null)}
            >
              {!course && <option value="">{t('coursePrep.noCourse', 'No course yet')}</option>}
              {cp.courses.map((c) => (
                <option key={c.course_id} value={c.course_id}>
                  {c.title || t('coursePrep.untitled', 'Untitled course')}
                </option>
              ))}
            </select>
            <button type="button" className="cp-btn" disabled={courseLocked} onClick={() => cp.createNewCourse('')}>
              {t('coursePrep.newCourse', 'New')}
            </button>
            {course && (
              <button
                type="button"
                className="cp-btn cp-btn-danger"
                disabled={courseLocked}
                onClick={() => {
                  if (window.confirm(t('coursePrep.confirmDelete', 'Delete this course and everything generated for it?'))) {
                    cp.removeCourse(course.course_id);
                  }
                }}
              >
                {t('coursePrep.delete', 'Delete')}
              </button>
            )}
          </div>
        </div>
      </section>
      )}

      <section className="cp-card">
        {starting ? (
          <div className="cp-start-intro">
            <h2>{t('coursePrep.welcomeTitle', 'Prepare a lesson')}</h2>
            <p>{t('coursePrep.welcomeBody', 'Add your slides, notes or a story, then generate a summary and a lesson plan to review and edit.')}</p>
            <ol className="cp-start-steps">
              <li>{t('coursePrep.start.step1', 'Add your materials')}</li>
              <li>{t('coursePrep.start.step2', 'Choose what to create')}</li>
              <li>{t('coursePrep.start.step3', 'Generate, then review and edit')}</li>
            </ol>
          </div>
        ) : (
          <h3>{t('coursePrep.materials', '1. Materials')}</h3>
        )}
        <div
          className={`cp-drop${dragging ? ' dragging' : ''}${locked ? ' disabled' : ''}`}
          role="button"
          tabIndex={0}
          onClick={() => !locked && fileInput.current?.click()}
          onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && !locked && fileInput.current?.click()}
          onDragOver={(e) => { e.preventDefault(); if (!locked) setDragging(true); }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            if (!locked) addFiles(e.dataTransfer.files);
          }}
        >
          <input
            ref={fileInput}
            type="file"
            multiple
            hidden
            accept={accept}
            onChange={(e) => { addFiles(e.target.files); e.target.value = ''; }}
          />
          <div className="cp-drop-title">
            {t('coursePrep.dropHere', 'Drop files here or click to browse')}
          </div>
          <div className="cp-drop-hint">
            {extensions.join(' ')}
            {limits && ` · ${t('coursePrep.limits', 'up to {{files}} files, {{mb}} MB each', { files: limits.max_files, mb: limits.max_file_mb })}`}
          </div>
        </div>

        {pasting ? (
          <div className="cp-paste">
            <textarea
              rows={5}
              value={pasted}
              disabled={locked}
              placeholder={t('coursePrep.pastePlaceholder', 'Paste text or a story here')}
              onChange={(e) => setPasted(e.target.value)}
            />
            <div className="cp-row-end">
              <button type="button" className="cp-btn" onClick={() => { setPasting(false); setPasted(''); }}>
                {t('coursePrep.cancel', 'Cancel')}
              </button>
              <button type="button" className="cp-btn cp-btn-primary" disabled={locked || !pasted.trim()} onClick={addPasted}>
                {t('coursePrep.addText', 'Add text')}
              </button>
            </div>
          </div>
        ) : (
          <button type="button" className="cp-link" disabled={locked} onClick={() => setPasting(true)}>
            {t('coursePrep.pasteText', '+ Paste text')}
          </button>
        )}

        {cp.rejected.map((r, i) => (
          <div key={`${r.filename}-${i}`} className="cp-note cp-note-error" role="alert">
            <strong>{r.filename}</strong>: {t(`coursePrep.errors.${r.code}`, { defaultValue: r.message })}
          </div>
        ))}

        <ul className="cp-materials">
          {cp.pending.map((p) => (
            <li key={p.key} className="cp-material-pending" role="status" aria-live="polite">
              <span className="cp-spinner cp-spinner-small" aria-hidden="true" />
              <div className="cp-material-body">
                <div className="cp-material-name" title={p.name}>{p.name}</div>
                <div className="cp-material-meta">
                  {p.isPdf && capabilities?.ocr_enabled
                    ? t('coursePrep.readingOcr', 'Reading the file. Scanned or handwritten pages are being read with OCR, which can take a few minutes…')
                    : t('coursePrep.readingFile', 'Reading the file…')}
                </div>
              </div>
            </li>
          ))}
          {materials.map((m) => (
            <li key={m.material_id}>
              <span className="cp-material-icon" aria-hidden="true">{KIND_ICON[m.kind]}</span>
              <div className="cp-material-body">
                <button
                  type="button"
                  className="cp-material-name cp-material-open"
                  title={t('coursePrep.preview.open', 'Preview the text of {{name}}', { name: m.filename })}
                  onClick={() => setPreviewing(m)}
                >
                  {m.filename}
                </button>
                <div className="cp-material-meta">
                  {m.slides != null && t('coursePrep.slides', '{{count}} slides', { count: m.slides })}
                  {m.pages != null && t('coursePrep.pages', '{{count}} pages', { count: m.pages })}
                  {m.slides == null && m.pages == null && t('coursePrep.chars', '{{count}} characters', { count: m.chars })}
                  {' · ~'}{Math.max(1, Math.round(m.est_tokens / 100) / 10)}k {t('coursePrep.tokens', 'tokens')}
                </div>
                {m.warnings.map((w, i) => <div key={i} className="cp-material-warn">⚠ {w}</div>)}
              </div>
              <button
                type="button"
                className="cp-icon-btn"
                disabled={locked}
                aria-label={t('coursePrep.remove', 'Remove {{name}}', { name: m.filename })}
                title={t('coursePrep.removeShort', 'Remove')}
                onClick={() => cp.removeMaterial(m.material_id)}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
        {showStaleNote && (
          <div className="cp-note">{t('coursePrep.staleOutline', 'Materials changed since the topics were extracted. They are re-extracted when you generate.')}</div>
        )}
      </section>

      {course && (
        <section className="cp-card">
          <div className="cp-meta">
            <label>
              {t('coursePrep.fieldTitle', 'Title')}
              <input
                type="text"
                value={title}
                maxLength={200}
                disabled={locked}
                placeholder={t('coursePrep.titlePlaceholder', 'e.g. Photosynthesis')}
                onChange={(e) => setTitle(e.target.value)}
                onBlur={() => title !== course.title && cp.updateMeta({ title })}
              />
            </label>
            <label>
              {t('coursePrep.audience', 'Audience')}
              <input
                type="text"
                value={audience}
                maxLength={120}
                disabled={locked}
                placeholder={t('coursePrep.audiencePlaceholder', 'e.g. Grade 8')}
                onChange={(e) => setAudience(e.target.value)}
                onBlur={() => audience !== course.audience && cp.updateMeta({ audience })}
              />
            </label>
            <label>
              {t('coursePrep.language', 'Language')}
              <select
                value={course.language ?? capabilities?.defaults.language ?? 'en'}
                disabled={locked}
                onChange={(e) => cp.updateMeta({ language: e.target.value as CoursePrepLanguage })}
              >
                <option value="en">English</option>
                <option value="zh">中文</option>
              </select>
            </label>
          </div>
        </section>
      )}

      {course && (
      <section className="cp-card">
        <h3>{t('coursePrep.outputs', '2. What to create')}</h3>
        <div className="cp-outputs">
          {OUTPUT_KINDS.map((kind) => (
            <label key={kind} className="cp-check">
              <input type="checkbox" checked={prefs.outputs.includes(kind)} disabled={locked} onChange={() => toggleOutput(kind)} />
              <span>
                <strong>{t(`coursePrep.kind.${kind}`, kind === 'summary' ? 'Summary' : 'Lesson plan')}</strong>
                <small>{t(`coursePrep.kindHint.${kind}`, kind === 'summary'
                  ? 'Overview, key points and glossary for students'
                  : 'Timed sections with teacher and student activities')}</small>
              </span>
            </label>
          ))}
        </div>

        {prefs.outputs.includes('lesson_plan') && (
          <label className="cp-inline">
            {t('coursePrep.duration', 'Lesson length (minutes)')}
            <input
              type="number"
              min={10}
              max={240}
              value={prefs.durationMin}
              disabled={locked}
              onChange={(e) => onPrefs({ ...prefs, durationMin: Math.min(240, Math.max(10, Number(e.target.value) || 45)) })}
            />
          </label>
        )}

        <label className="cp-stack">
          {t('coursePrep.instructions', 'Extra instructions (optional)')}
          <textarea
            rows={2}
            maxLength={1000}
            value={prefs.instructions}
            disabled={locked}
            placeholder={t('coursePrep.instructionsPlaceholder', 'e.g. Keep it short and use simple words')}
            onChange={(e) => onPrefs({ ...prefs, instructions: e.target.value })}
          />
        </label>

        {!!course?.outline.exists && (
          <label className="cp-check cp-check-small">
            <input
              type="checkbox"
              checked={prefs.rebuildOutline}
              disabled={locked}
              onChange={(e) => onPrefs({ ...prefs, rebuildOutline: e.target.checked })}
            />
            <span>{t('coursePrep.rebuild', 'Extract the topics again')}</span>
          </label>
        )}
      </section>
      )}

      {course && (
      <div className="cp-generate">
        <button
          type="button"
          className="cp-btn cp-btn-primary cp-btn-wide"
          disabled={courseLocked || !!blocker || !course}
          title={blocker}
          onClick={onGenerate}
        >
          {running
            ? t('coursePrep.generating', 'Generating…')
            : t('coursePrep.generate', 'Generate ({{count}})', { count: prefs.outputs.length })}
        </button>
        {blocker && !running && <div className="cp-hint">{blocker}</div>}
        <div className="cp-hint">
          {t('coursePrep.localNote', 'Runs on this PC with {{model}}. Nothing is sent to the cloud.', {
            model: capabilities?.model.name ?? t('coursePrep.localModel', 'the local model'),
          })}
        </div>
      </div>
      )}

      {!!cp.error && <div className="cp-note cp-note-error" role="alert">{describeError(cp.error, t)}</div>}
      {previewing && course && (
        <MaterialPreview courseId={course.course_id} material={previewing} onClose={() => setPreviewing(null)} />
      )}
    </div>
  );
};

export default CourseInputs;
