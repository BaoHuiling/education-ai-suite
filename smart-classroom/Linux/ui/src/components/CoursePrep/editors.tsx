// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React from 'react';
import { useTranslation } from 'react-i18next';
import { LESSON_PHASES } from '../../services/coursePrepApi';
import type { LessonPlanContent, LessonSection, SummaryContent } from '../../services/coursePrepApi';

type Change<T> = (next: T) => void;

interface ListProps {
  label: string;
  items: string[];
  onChange: Change<string[]>;
  addLabel: string;
  multiline?: boolean;
}

export const ListEditor: React.FC<ListProps> = ({ label, items, onChange, addLabel, multiline }) => {
  const { t } = useTranslation();
  const set = (index: number, value: string) => onChange(items.map((item, i) => (i === index ? value : item)));
  return (
    <fieldset className="cp-field">
      <legend>{label}</legend>
      {items.map((item, index) => (
        <div key={index} className="cp-list-row">
          {multiline ? (
            <textarea rows={2} value={item} onChange={(e) => set(index, e.target.value)} />
          ) : (
            <input type="text" value={item} onChange={(e) => set(index, e.target.value)} />
          )}
          <button
            type="button"
            className="cp-icon-btn"
            aria-label={t('coursePrep.removeItem', 'Remove item')}
            onClick={() => onChange(items.filter((_, i) => i !== index))}
          >
            ×
          </button>
        </div>
      ))}
      <button type="button" className="cp-link" onClick={() => onChange([...items, ''])}>+ {addLabel}</button>
    </fieldset>
  );
};

const Field: React.FC<{ label: string; children: React.ReactNode }> = ({ label, children }) => (
  <label className="cp-field">
    <span className="cp-field-label">{label}</span>
    {children}
  </label>
);

interface SummaryEditorProps {
  value: SummaryContent;
  onChange: Change<SummaryContent>;
}

export const SummaryEditor: React.FC<SummaryEditorProps> = ({ value, onChange }) => {
  const { t } = useTranslation();
  const setTerm = (index: number, patch: Partial<SummaryContent['glossary'][number]>) =>
    onChange({ ...value, glossary: value.glossary.map((g, i) => (i === index ? { ...g, ...patch } : g)) });
  return (
    <div className="cp-editor">
      <Field label={t('coursePrep.summary.overview', 'Overview')}>
        <textarea rows={5} value={value.overview} onChange={(e) => onChange({ ...value, overview: e.target.value })} />
      </Field>
      <ListEditor
        label={t('coursePrep.summary.keyPoints', 'Key points')}
        items={value.key_points}
        addLabel={t('coursePrep.addPoint', 'Add point')}
        onChange={(key_points) => onChange({ ...value, key_points })}
      />
      <fieldset className="cp-field">
        <legend>{t('coursePrep.summary.glossary', 'Glossary')}</legend>
        {value.glossary.map((entry, index) => (
          <div key={index} className="cp-term-row">
            <input
              type="text"
              aria-label={t('coursePrep.summary.term', 'Term')}
              placeholder={t('coursePrep.summary.term', 'Term')}
              value={entry.term}
              onChange={(e) => setTerm(index, { term: e.target.value })}
            />
            <textarea
              rows={2}
              aria-label={t('coursePrep.summary.definition', 'Definition')}
              placeholder={t('coursePrep.summary.definition', 'Definition')}
              value={entry.definition}
              onChange={(e) => setTerm(index, { definition: e.target.value })}
            />
            <button
              type="button"
              className="cp-icon-btn"
              aria-label={t('coursePrep.removeItem', 'Remove item')}
              onClick={() => onChange({ ...value, glossary: value.glossary.filter((_, i) => i !== index) })}
            >
              ×
            </button>
          </div>
        ))}
        <button
          type="button"
          className="cp-link"
          onClick={() => onChange({ ...value, glossary: [...value.glossary, { term: '', definition: '' }] })}
        >
          + {t('coursePrep.summary.addTerm', 'Add term')}
        </button>
      </fieldset>
    </div>
  );
};

interface AreaProps {
  label: string;
  value: string;
  onChange: Change<string>;
  rows?: number;
}

const Area: React.FC<AreaProps> = ({ label, value, onChange, rows = 2 }) => (
  <Field label={label}>
    <textarea rows={rows} value={value} onChange={(e) => onChange(e.target.value)} />
  </Field>
);

const Line: React.FC<Omit<AreaProps, 'rows'>> = ({ label, value, onChange }) => (
  <Field label={label}>
    <input type="text" value={value} onChange={(e) => onChange(e.target.value)} />
  </Field>
);

const Heading: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <div className="cp-section-head"><h4>{children}</h4></div>
);

type Group = 'curriculum' | 'learner' | 'assessment' | 'homework';

interface LessonPlanEditorProps {
  value: LessonPlanContent;
  onChange: Change<LessonPlanContent>;
  /** Source tag -> readable name, from the outline. */
  sources: Record<string, string>;
}

export const LessonPlanEditor: React.FC<LessonPlanEditorProps> = ({ value, onChange, sources }) => {
  const { t } = useTranslation();
  const patch = (next: Partial<LessonPlanContent>) => onChange({ ...value, ...next });
  const grouped = (group: Group, key: string, label: string) => (
    <Area
      label={label}
      value={(value[group] as Record<string, string>)[key] ?? ''}
      onChange={(text) => patch({ [group]: { ...value[group], [key]: text } } as Partial<LessonPlanContent>)}
    />
  );
  const setConcept = (index: number, next: Partial<LessonPlanContent['key_concepts'][number]>) =>
    patch({ key_concepts: value.key_concepts.map((k, i) => (i === index ? { ...k, ...next } : k)) });
  const setSection = (index: number, next: Partial<LessonSection>) =>
    patch({ sections: value.sections.map((s, i) => (i === index ? { ...s, ...next } : s)) });
  const move = (index: number, by: -1 | 1) => {
    const target = index + by;
    if (target < 0 || target >= value.sections.length) return;
    const sections = [...value.sections];
    [sections[index], sections[target]] = [sections[target], sections[index]];
    patch({ sections });
  };
  const total = value.sections.reduce((sum, s) => sum + (Number.isFinite(s.minutes) ? s.minutes : 0), 0);
  const addLabel = t('coursePrep.addItem', 'Add item');

  return (
    <div className="cp-editor">
      <Heading>{t('coursePrep.lesson.info', '1. Lesson information')}</Heading>
      <Line label={t('coursePrep.lesson.title', 'Lesson title')} value={value.title} onChange={(title) => patch({ title })} />
      <div className="cp-lesson-columns">
        <Line label={t('coursePrep.lesson.subject', 'Subject')} value={value.subject} onChange={(subject) => patch({ subject })} />
        <Line label={t('coursePrep.lesson.grade', 'Grade / Class')} value={value.grade} onChange={(grade) => patch({ grade })} />
        <Line label={t('coursePrep.lesson.textbook', 'Textbook / Reference')} value={value.textbook} onChange={(textbook) => patch({ textbook })} />
        <Line label={t('coursePrep.lesson.unit', 'Unit / Chapter')} value={value.unit} onChange={(unit) => patch({ unit })} />
        <Field label={t('coursePrep.lesson.duration', 'Lesson length (minutes)')}>
          <input
            type="number"
            min={10}
            max={240}
            value={value.duration_min}
            onChange={(e) => patch({ duration_min: Number(e.target.value) || value.duration_min })}
          />
        </Field>
        <Line label={t('coursePrep.lesson.teachingMode', 'Teaching mode')} value={value.teaching_mode} onChange={(teaching_mode) => patch({ teaching_mode })} />
      </div>
      <Line label={t('coursePrep.lesson.preparedBy', 'Prepared by')} value={value.prepared_by} onChange={(prepared_by) => patch({ prepared_by })} />

      <Heading>{t('coursePrep.lesson.curriculum', '2. Curriculum standards analysis')}</Heading>
      {grouped('curriculum', 'alignment', t('coursePrep.lesson.alignment', 'Curriculum alignment'))}
      {grouped('curriculum', 'competencies', t('coursePrep.lesson.competencies', 'Subject competencies'))}
      {grouped('curriculum', 'learning_domain', t('coursePrep.lesson.learningDomain', 'Learning domain'))}
      {grouped('curriculum', 'interdisciplinary', t('coursePrep.lesson.interdisciplinary', 'Interdisciplinary connections'))}

      <Heading>{t('coursePrep.lesson.learner', '3. Learner analysis')}</Heading>
      {grouped('learner', 'prior_knowledge', t('coursePrep.lesson.priorKnowledge', 'Prior knowledge'))}
      {grouped('learner', 'readiness', t('coursePrep.lesson.readiness', 'Learning readiness'))}
      {grouped('learner', 'needs', t('coursePrep.lesson.needs', 'Learning needs'))}
      {grouped('learner', 'engagement', t('coursePrep.lesson.engagement', 'Engagement considerations'))}

      <Heading>{t('coursePrep.lesson.objectivesHeading', '4. Learning objectives')}</Heading>
      <ListEditor
        label={t('coursePrep.lesson.objectives', 'Students will be able to')}
        items={value.objectives}
        addLabel={t('coursePrep.addObjective', 'Add objective')}
        onChange={(objectives) => patch({ objectives })}
      />
      <Area label={t('coursePrep.lesson.teachingFocus', 'Teaching focus')} value={value.teaching_focus} onChange={(teaching_focus) => patch({ teaching_focus })} />
      <Area label={t('coursePrep.lesson.teachingChallenges', 'Teaching challenges')} value={value.teaching_challenges} onChange={(teaching_challenges) => patch({ teaching_challenges })} />

      <Heading>{t('coursePrep.lesson.concepts', '5. Key concepts and topics')}</Heading>
      <fieldset className="cp-field">
        {value.key_concepts.map((concept, index) => (
          <div key={index} className="cp-term-row">
            <input
              type="text"
              aria-label={t('coursePrep.lesson.topic', 'Topic')}
              placeholder={t('coursePrep.lesson.topic', 'Topic')}
              value={concept.topic}
              onChange={(e) => setConcept(index, { topic: e.target.value })}
            />
            <textarea
              rows={2}
              aria-label={t('coursePrep.lesson.subtopics', 'Subtopics / concepts')}
              placeholder={t('coursePrep.lesson.subtopics', 'Subtopics / concepts')}
              value={concept.concepts}
              onChange={(e) => setConcept(index, { concepts: e.target.value })}
            />
            <button
              type="button"
              className="cp-icon-btn"
              aria-label={t('coursePrep.removeItem', 'Remove item')}
              onClick={() => patch({ key_concepts: value.key_concepts.filter((_, i) => i !== index) })}
            >
              ×
            </button>
          </div>
        ))}
        <button
          type="button"
          className="cp-link"
          onClick={() => patch({ key_concepts: [...value.key_concepts, { topic: '', concepts: '' }] })}
        >
          + {t('coursePrep.lesson.addTopic', 'Add topic')}
        </button>
      </fieldset>

      <Heading>{t('coursePrep.lesson.resourcesHeading', '6. Teaching and learning resources')}</Heading>
      <ListEditor
        label={t('coursePrep.lesson.resources', 'Resources')}
        items={value.resources}
        addLabel={addLabel}
        onChange={(resources) => patch({ resources })}
      />

      <div className="cp-section-head">
        <h4>{t('coursePrep.lesson.sections', '7. Lesson delivery')}</h4>
        <span className={total === value.duration_min ? 'cp-ok' : 'cp-warn'}>
          {t('coursePrep.lesson.total', '{{total}} of {{duration}} min', { total, duration: value.duration_min })}
        </span>
      </div>
      {value.sections.map((section, index) => (
        <div key={index} className="cp-lesson-section">
          <div className="cp-lesson-section-head">
            <span className="cp-lesson-number">{index + 1}</span>
            <input
              type="text"
              aria-label={t('coursePrep.lesson.sectionTitle', 'Section title')}
              value={section.title}
              onChange={(e) => setSection(index, { title: e.target.value })}
            />
            <select
              aria-label={t('coursePrep.lesson.phase', 'Phase')}
              value={section.phase}
              onChange={(e) => setSection(index, { phase: e.target.value as LessonSection['phase'] })}
            >
              {LESSON_PHASES.map((phase) => (
                <option key={phase} value={phase}>{t(`coursePrep.phase.${phase}`, phase)}</option>
              ))}
            </select>
            <input
              type="number"
              min={1}
              max={240}
              className="cp-minutes"
              aria-label={t('coursePrep.lesson.minutes', 'Minutes')}
              value={section.minutes}
              onChange={(e) => setSection(index, { minutes: Math.max(1, Number(e.target.value) || 1) })}
            />
            <button type="button" className="cp-icon-btn" disabled={index === 0} aria-label={t('coursePrep.moveUp', 'Move up')} onClick={() => move(index, -1)}>↑</button>
            <button type="button" className="cp-icon-btn" disabled={index === value.sections.length - 1} aria-label={t('coursePrep.moveDown', 'Move down')} onClick={() => move(index, 1)}>↓</button>
            <button
              type="button"
              className="cp-icon-btn"
              disabled={value.sections.length === 1}
              aria-label={t('coursePrep.removeItem', 'Remove item')}
              onClick={() => patch({ sections: value.sections.filter((_, i) => i !== index) })}
            >
              ×
            </button>
          </div>
          <Area
            label={t('coursePrep.lesson.objective', 'Teaching objective')}
            value={section.objective ?? ''}
            onChange={(objective) => setSection(index, { objective })}
          />
          <div className="cp-lesson-columns">
            <Field label={t('coursePrep.lesson.teacher', "Teacher's instructions / questions")}>
              <textarea rows={4} value={section.teacher_activity} onChange={(e) => setSection(index, { teacher_activity: e.target.value })} />
            </Field>
            <Field label={t('coursePrep.lesson.students', 'Expected student responses')}>
              <textarea rows={4} value={section.student_activity} onChange={(e) => setSection(index, { student_activity: e.target.value })} />
            </Field>
          </div>
          {section.source_refs.length > 0 && (
            <div className="cp-sources">
              {t('coursePrep.source', 'Source')}: {section.source_refs.map((ref) => sources[ref] ?? ref).join(' · ')}
            </div>
          )}
        </div>
      ))}
      <button
        type="button"
        className="cp-link"
        onClick={() => patch({
          sections: [...value.sections, { phase: 'application', minutes: 5, title: '', objective: '', teacher_activity: '', student_activity: '', source_refs: [] }],
        })}
      >
        + {t('coursePrep.lesson.addSection', 'Add section')}
      </button>

      <Heading>{t('coursePrep.lesson.engagementHeading', '8. Student engagement activities')}</Heading>
      <ListEditor
        label={t('coursePrep.lesson.activities', 'Activities')}
        items={value.engagement_activities}
        addLabel={addLabel}
        multiline
        onChange={(engagement_activities) => patch({ engagement_activities })}
      />

      <Heading>{t('coursePrep.lesson.assessmentHeading', '9. Assessment and evaluation')}</Heading>
      {grouped('assessment', 'formative', t('coursePrep.lesson.formative', 'Formative assessment'))}
      {grouped('assessment', 'summative', t('coursePrep.lesson.summative', 'Summative assessment'))}
      {grouped('assessment', 'criteria', t('coursePrep.lesson.criteria', 'Assessment criteria'))}

      <Heading>{t('coursePrep.lesson.outcomesHeading', '10. Expected learning outcomes')}</Heading>
      <ListEditor
        label={t('coursePrep.lesson.outcomes', 'Students are expected to demonstrate')}
        items={value.expected_outcomes}
        addLabel={addLabel}
        onChange={(expected_outcomes) => patch({ expected_outcomes })}
      />

      <Heading>{t('coursePrep.lesson.homeworkHeading', '11. Homework and further learning')}</Heading>
      {grouped('homework', 'core_assignment', t('coursePrep.lesson.coreAssignment', 'Core assignment'))}
      {grouped('homework', 'extension_activity', t('coursePrep.lesson.extension', 'Extension activity'))}
      {grouped('homework', 'additional_resources', t('coursePrep.lesson.additionalResources', 'Additional resources'))}

      <Heading>{t('coursePrep.lesson.boardHeading', '12. Board plan / classroom presentation plan')}</Heading>
      <ListEditor
        label={t('coursePrep.lesson.board', 'Board items')}
        items={value.board_plan}
        addLabel={addLabel}
        onChange={(board_plan) => patch({ board_plan })}
      />

      <Heading>{t('coursePrep.lesson.reflectionHeading', '13. Teacher reflection (post-lesson)')}</Heading>
      <ListEditor
        label={t('coursePrep.lesson.reflection', 'Reflection questions')}
        items={value.reflection}
        addLabel={addLabel}
        onChange={(reflection) => patch({ reflection })}
      />
    </div>
  );
};
