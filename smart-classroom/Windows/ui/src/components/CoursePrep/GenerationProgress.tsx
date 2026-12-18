// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React, { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { FINISHED_JOB_STATES } from '../../services/coursePrepApi';
import type { JobStep, JobView } from '../../services/coursePrepApi';

interface GenerationProgressProps {
  job: JobView;
  onCancel: () => void;
  onDismiss: () => void;
}

const MARK: Record<JobStep['status'], string> = {
  pending: '○',
  running: '◐',
  done: '✓',
  failed: '✕',
  skipped: '–',
  cancelled: '–',
};

const GenerationProgress: React.FC<GenerationProgressProps> = ({ job, onCancel, onDismiss }) => {
  const { t } = useTranslation();
  const finished = FINISHED_JOB_STATES.includes(job.status);
  const [cancelledJob, setCancelledJob] = useState<string | null>(null);
  const cancelling = !finished && cancelledJob === job.job_id;
  // Long material is analysed in parts and merged; remember that once seen, since later stages no longer say so.
  const multiPart = useRef(false);
  const jobId = useRef(job.job_id);
  if (jobId.current !== job.job_id) {
    jobId.current = job.job_id;
    multiPart.current = false;
  }

  const topicStages = (step: JobStep): { id: string; label: string; state: 'done' | 'running' | 'pending' }[] => {
    const current = step.stage ?? 'prepare';
    if (current === 'merge' || (step.stage_detail ?? '').includes('/')) multiPart.current = true;
    const parts = (step.stage_detail ?? '').split('/');
    const analyseDetail = parts.length === 2 ? t('coursePrep.stage.part', 'part {{n}} of {{total}}', { n: parts[0], total: parts[1] }) : '';
    const all = [
      { id: 'prepare', label: t('coursePrep.stage.prepare', 'Preparing the material') },
      { id: 'analyse', label: `${t('coursePrep.stage.analyse', 'Extracting topics')}${analyseDetail ? ` (${analyseDetail})` : ''}` },
      ...(multiPart.current ? [{ id: 'merge', label: t('coursePrep.stage.merge', 'Combining the parts into one outline') }] : []),
      { id: 'save', label: t('coursePrep.stage.save', 'Saving the outline') },
    ];
    const at = all.findIndex((s) => s.id === current);
    return all.map((s, i) => ({ ...s, state: i < at ? 'done' : i === at ? 'running' : 'pending' }));
  };

  const stepLabel = (step: JobStep): string => {
    switch (step.id) {
      case 'ingest':
        return t('coursePrep.step.ingest', 'Read the materials');
      case 'topics':
        return t('coursePrep.step.topics', 'Find the key topics');
      case 'summary':
        return t('coursePrep.step.summary', 'Write the summary');
      default:
        return t('coursePrep.step.lesson_plan', 'Write the lesson plan');
    }
  };

  const stepDetail = (step: JobStep): string => {
    if (step.status === 'failed') {
      return t(`coursePrep.errors.${step.error_code}`, { defaultValue: step.detail ?? t('coursePrep.failed', 'Failed') });
    }
    if (step.id === 'topics' && step.detail === 'reused') return t('coursePrep.topicsReused', 'using the current topics');
    if (step.id === 'topics' && step.detail) {
      const count = Number.parseInt(step.detail, 10);
      return Number.isNaN(count) ? step.detail : t('coursePrep.topicCount', '{{count}} topics', { count });
    }
    if (step.id === 'ingest' && step.detail) {
      const count = Number.parseInt(step.detail, 10);
      return Number.isNaN(count) ? '' : t('coursePrep.materialCount', '{{count}} material(s)', { count });
    }
    return '';
  };

  const headline = finished
    ? t(`coursePrep.job.${job.status}`, job.status)
    : cancelling
      ? t('coursePrep.job.cancelling', 'Cancelling…')
      : t('coursePrep.job.running', 'Generating drafts. This runs locally and can take a few minutes.');

  return (
    <section className={`cp-card cp-progress cp-progress-${job.status}`} aria-live="polite">
      <div className="cp-card-head">
        <h3>{headline}</h3>
        {finished ? (
          <button type="button" className="cp-btn" onClick={onDismiss}>{t('coursePrep.dismiss', 'Dismiss')}</button>
        ) : (
          <button
            type="button"
            className="cp-btn"
            disabled={cancelling}
            onClick={() => { setCancelledJob(job.job_id); onCancel(); }}
          >
            {cancelling ? t('coursePrep.cancelling', 'Cancelling…') : t('coursePrep.cancel', 'Cancel')}
          </button>
        )}
      </div>
      {job.steps.length === 0 && <div className="cp-hint">{t('coursePrep.starting', 'Starting…')}</div>}
      <ol className="cp-steps">
        {job.steps.map((step) => (
          <li key={step.id} className={`cp-step cp-step-${step.status}`}>
            <span className="cp-step-mark" aria-hidden="true">{MARK[step.status]}</span>
            <span className="cp-step-name">{stepLabel(step)}</span>
            <span className="cp-step-detail">{stepDetail(step)}</span>
            {step.id === 'topics' && step.status === 'running' && (
              <ul className="cp-substeps">
                {topicStages(step).map((s) => (
                  <li key={s.id} className={`cp-substep cp-substep-${s.state}`}>
                    <span className="cp-step-mark" aria-hidden="true">{s.state === 'done' ? '✓' : s.state === 'running' ? '◐' : '○'}</span>
                    <span>{s.label}</span>
                  </li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ol>
      {finished && job.error && <div className="cp-note cp-note-error">{job.error}</div>}
    </section>
  );
};

export default GenerationProgress;
