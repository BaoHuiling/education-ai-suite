// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import * as api from '../../services/coursePrepApi';
import type {
  CoursePrepOutput,
  ExportFormat,
  JobOptions,
  LessonPlanContent,
  OutputView,
  SummaryContent,
} from '../../services/coursePrepApi';
import { describeError } from '../../hooks/useCoursePrep';
import { LessonPlanEditor, SummaryEditor } from './editors';

type Content = SummaryContent | LessonPlanContent;

interface OutputPaneProps {
  courseId: string;
  kind: CoursePrepOutput;
  /** Bumped when a job ends, so the saved version is read again. */
  generation: number;
  /** This output's step in the running job; a change means its draft may have just been saved. */
  stepStatus?: string;
  disabled: boolean;
  sources: Record<string, string>;
  jobOptions: () => JobOptions;
  instructions: string;
  onRegenerate: (kind: CoursePrepOutput, options: JobOptions, instructions?: string) => void;
  onDirtyChange: (dirty: boolean) => void;
  onSaved: () => void;
}

const FORMATS: { id: ExportFormat; label: string }[] = [
  { id: 'docx', label: 'Word (.docx)' },
  { id: 'md', label: 'Markdown (.md)' },
  { id: 'pdf', label: 'PDF (.pdf)' },
];

const OutputPane: React.FC<OutputPaneProps> = ({
  courseId, kind, generation, stepStatus, disabled, sources, jobOptions, instructions, onRegenerate, onDirtyChange, onSaved,
}) => {
  const { t } = useTranslation();
  const [view, setView] = useState<OutputView<Content> | null>(null);
  const [draft, setDraft] = useState<Content | null>(null);
  const [status, setStatus] = useState<'loading' | 'none' | 'ready'>('loading');
  const [error, setError] = useState<unknown>(null);
  const [conflict, setConflict] = useState(false);
  const [saving, setSaving] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const [exporting, setExporting] = useState<ExportFormat | null>(null);

  const load = useCallback(async () => {
    setError(null);
    setConflict(false);
    try {
      const result = await api.getOutput<Content>(courseId, kind);
      setView(result);
      setDraft(result.content);
      setStatus('ready');
    } catch (err) {
      if (err instanceof api.CoursePrepError && err.status === 404) {
        setView(null);
        setDraft(null);
        setStatus('none');
      } else {
        setError(err);
        setStatus('none');
      }
    }
  }, [courseId, kind]);

  useEffect(() => {
    load();
  }, [load, generation, stepStatus]);

  const dirty = !!view && !!draft && JSON.stringify(draft) !== JSON.stringify(view.content);
  useEffect(() => {
    onDirtyChange(dirty);
    return () => onDirtyChange(false);
  }, [dirty, onDirtyChange]);

  const run = async (action: () => Promise<void>) => {
    setError(null);
    setSaving(true);
    try {
      await action();
    } catch (err) {
      if (err instanceof api.CoursePrepError && err.code === 'stale_revision') setConflict(true);
      setError(err);
    } finally {
      setSaving(false);
    }
  };

  const save = () => run(async () => {
    if (!view || !draft) return;
    const saved = await api.saveOutput<Content>(courseId, kind, draft, view.revision);
    setView(saved);
    setDraft(saved.content);
    onSaved();
  });

  const revert = () => {
    if (!window.confirm(t('coursePrep.confirmRevert', 'Discard your edits and go back to the AI version?'))) return;
    run(async () => {
      const reverted = await api.revertOutput<Content>(courseId, kind);
      setView(reverted);
      setDraft(reverted.content);
      onSaved();
    });
  };

  const regenerate = () => {
    if (dirty && !window.confirm(t('coursePrep.confirmRegenerate', 'You have unsaved edits. Regenerating replaces them. Continue?'))) return;
    onRegenerate(kind, jobOptions(), instructions);
  };

  const download = (format: ExportFormat) => {
    setExportOpen(false);
    setExporting(format);
    run(() => api.downloadExport(courseId, kind, format)).finally(() => setExporting(null));
  };

  if (status === 'loading') return <div className="cp-empty">{t('coursePrep.loading', 'Loading…')}</div>;

  if (!view && disabled) {
    return (
      <div className="cp-empty cp-processing" role="status" aria-live="polite">
        <span className="cp-spinner" aria-hidden="true" />
        <p>{t(`coursePrep.processing.${kind}`, 'Processing…')}</p>
      </div>
    );
  }

  if (!view) {
    return (
      <div className="cp-empty">
        <p>{t(`coursePrep.empty.${kind}`, 'Nothing here yet. Add materials and press Generate.')}</p>
        {!!error && <div className="cp-note cp-note-error" role="alert">{describeError(error, t)}</div>}
      </div>
    );
  }

  const statusKey = view.status;

  return (
    <div className="cp-output">
      <div className="cp-output-bar">
        <span className="cp-draft-label">{view.label}</span>
        <span className={`cp-chip cp-chip-${statusKey}`}>{t(`coursePrep.status.${statusKey}`, statusKey)}</span>
        <div className="cp-spacer" />
        <button type="button" className="cp-btn" disabled={disabled || saving} onClick={regenerate}>
          {t('coursePrep.regenerate', 'Regenerate')}
        </button>
        <button type="button" className="cp-btn" disabled={disabled || saving || view.status !== 'edited'} onClick={revert}>
          {t('coursePrep.revert', 'Revert')}
        </button>
        <div className="cp-menu">
          <button
            type="button"
            className="cp-btn"
            aria-haspopup="menu"
            aria-expanded={exportOpen}
            disabled={saving || dirty || !view.content}
            title={dirty ? t('coursePrep.saveFirst', 'Save your edits first; the export uses the saved version.') : ''}
            onClick={() => setExportOpen((open) => !open)}
          >
            {exporting
              ? (exporting === 'pdf' ? t('coursePrep.exportingPdf', 'Exporting PDF…') : t('coursePrep.exporting', 'Exporting…'))
              : <>{t('coursePrep.export', 'Export')} ▾</>}
          </button>
          {exportOpen && (
            <ul className="cp-menu-list" role="menu">
              {FORMATS.map((f) => (
                <li key={f.id} role="none">
                  <button type="button" role="menuitem" onClick={() => download(f.id)}>{f.label}</button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {!!error && (
        <div className="cp-note cp-note-error" role="alert">
          {conflict ? t('coursePrep.conflict', 'This draft changed since you opened it.') : describeError(error, t)}
          {conflict && <button type="button" className="cp-link" onClick={load}>{t('coursePrep.reload', 'Reload')}</button>}
        </div>
      )}

      {view.status === 'stale' && (
        <div className="cp-note">{t('coursePrep.staleDraft', 'The materials or topics changed after this was written. Regenerate to bring it up to date.')}</div>
      )}
      {view.error_detail && (
        <div className="cp-note cp-note-error">
          {t('coursePrep.lastFailed', 'The last attempt failed:')} {t(`coursePrep.errors.${view.error_code}`, { defaultValue: view.error_detail })}
        </div>
      )}
      {view.warnings.map((w, i) => <div key={i} className="cp-note">⚠ {w}</div>)}

      {!view.content || !draft ? (
        <div className="cp-empty">{t('coursePrep.noContent', 'There is no draft to show.')}</div>
      ) : kind === 'summary' ? (
        <SummaryEditor value={draft as SummaryContent} onChange={setDraft} />
      ) : (
        <LessonPlanEditor value={draft as LessonPlanContent} onChange={setDraft} sources={sources} />
      )}

      {draft && (
        <div className="cp-savebar">
          <span>{dirty ? t('coursePrep.unsaved', 'Unsaved changes') : t('coursePrep.saved', 'All changes saved')}</span>
          <button type="button" className="cp-btn" disabled={!dirty || saving} onClick={() => setDraft(view.content)}>
            {t('coursePrep.discard', 'Discard')}
          </button>
          <button type="button" className="cp-btn cp-btn-primary" disabled={!dirty || saving || disabled} onClick={save}>
            {saving ? t('coursePrep.saving', 'Saving…') : t('coursePrep.save', 'Save')}
          </button>
        </div>
      )}
    </div>
  );
};

export default OutputPane;
