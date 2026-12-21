// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { CoursePrep } from '../../hooks/useCoursePrep';
import { downloadAll, OUTPUT_KINDS } from '../../services/coursePrepApi';
import type { CoursePrepOutput, DraftStatus, JobOptions } from '../../services/coursePrepApi';
import GenerationProgress from './GenerationProgress';
import OutputPane from './OutputPane';

interface DraftsPanelProps {
  cp: CoursePrep;
  jobOptions: () => JobOptions;
  instructions: string;
  onDirtyChange: (dirty: boolean) => void;
}

const DraftsPanel: React.FC<DraftsPanelProps> = ({ cp, jobOptions, instructions, onDirtyChange }) => {
  const { t } = useTranslation();
  const { course, job, running } = cp;
  const [tab, setTab] = useState<CoursePrepOutput>('summary');
  const [dirty, setDirty] = useState(false);
  const [topicsOpen, setTopicsOpen] = useState(false);

  const statusOf = (kind: CoursePrepOutput): DraftStatus =>
    course?.outputs.find((o) => o.type === kind)?.status ?? 'none';

  const setDirtyFlag = useCallback((value: boolean) => {
    setDirty(value);
    onDirtyChange(value);
  }, [onDirtyChange]);

  const switchTab = (kind: CoursePrepOutput) => {
    if (kind === tab) return;
    if (dirty && !window.confirm(t('coursePrep.confirmLeave', 'You have unsaved edits that will be lost. Switch anyway?'))) return;
    setTab(kind);
  };

  const hasAny = OUTPUT_KINDS.some((k) => statusOf(k) !== 'none');
  const topics = cp.outline?.outline.topics ?? [];

  return (
    <div className="cp-drafts">
      {job && <GenerationProgress job={job} onCancel={cp.cancel} onDismiss={cp.dismissJob} />}

      {!course ? (
        <div className="cp-empty cp-empty-large">
          <h3>{t('coursePrep.welcomeTitle', 'Prepare a lesson')}</h3>
          <p>{t('coursePrep.welcomeBody', 'Add your slides, notes or a story, then generate a summary and a lesson plan to review and edit.')}</p>
        </div>
      ) : (
        <>
          {topics.length > 0 && (
            <section className="cp-card cp-topics">
              <button
                type="button"
                className="cp-topics-toggle"
                aria-expanded={topicsOpen}
                onClick={() => setTopicsOpen((open) => !open)}
              >
                {topicsOpen ? '▾' : '▸'} {t('coursePrep.topics', 'Key topics ({{count}})', { count: topics.length })}
                {cp.outline?.stale && <span className="cp-chip cp-chip-stale">{t('coursePrep.status.stale', 'Out of date')}</span>}
              </button>
              {topicsOpen && (
                <ol className="cp-topic-list">
                  {topics.map((topic) => (
                    <li key={topic.id}>
                      <strong>{topic.title}</strong>
                      <div>{topic.summary}</div>
                    </li>
                  ))}
                </ol>
              )}
            </section>
          )}

          <div className="cp-tabs" role="tablist">
            {OUTPUT_KINDS.map((kind) => {
              const status = statusOf(kind);
              return (
                <button
                  key={kind}
                  type="button"
                  role="tab"
                  aria-selected={tab === kind}
                  className={`cp-tab${tab === kind ? ' active' : ''}`}
                  onClick={() => switchTab(kind)}
                >
                  {t(`coursePrep.kind.${kind}`, kind === 'summary' ? 'Summary' : 'Lesson plan')}
                  {status !== 'none' && <span className={`cp-dot cp-dot-${status}`} title={t(`coursePrep.status.${status}`, status)} />}
                </button>
              );
            })}
            <div className="cp-spacer" />
            {hasAny && (
              <button type="button" className="cp-link" onClick={() => downloadAll(course.course_id).catch(cp.setError)}>
                {t('coursePrep.exportAll', 'Export all (.zip)')}
              </button>
            )}
          </div>

          <OutputPane
            key={`${course.course_id}:${tab}`}
            courseId={course.course_id}
            kind={tab}
            generation={cp.generation}
            stepStatus={job?.steps.find((s) => s.id === tab)?.status}
            disabled={running}
            sources={cp.outline?.sources ?? {}}
            jobOptions={jobOptions}
            instructions={instructions}
            onRegenerate={cp.regenerate}
            onDirtyChange={setDirtyFlag}
            onSaved={cp.reloadCourse}
          />
        </>
      )}
    </div>
  );
};

export default DraftsPanel;
