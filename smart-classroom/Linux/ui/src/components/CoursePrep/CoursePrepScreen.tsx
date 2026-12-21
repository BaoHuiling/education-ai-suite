// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import '../../assets/css/CoursePrep.css';
import { describeError, useCoursePrep } from '../../hooks/useCoursePrep';
import type { JobOptions } from '../../services/coursePrepApi';
import CourseInputs from './CourseInputs';
import type { Prefs } from './CourseInputs';
import DraftsPanel from './DraftsPanel';

const CoursePrepScreen: React.FC = () => {
  const { t } = useTranslation();
  const cp = useCoursePrep();
  const { capabilities } = cp;
  const [prefs, setPrefs] = useState<Prefs>({
    outputs: ['summary', 'lesson_plan'],
    durationMin: 45,
    instructions: '',
    rebuildOutline: false,
  });
  const dirty = useRef(false);
  const onDirtyChange = useCallback((value: boolean) => { dirty.current = value; }, []);

  // The configured default lesson length, once the backend has said what it is.
  useEffect(() => {
    if (capabilities) setPrefs((p) => ({ ...p, durationMin: capabilities.defaults.lesson.duration_min }));
  }, [capabilities]);

  const jobOptions = useCallback((): JobOptions => ({ lesson: { duration_min: prefs.durationMin } }), [prefs.durationMin]);

  const generate = () => {
    if (dirty.current && !window.confirm(t('coursePrep.confirmRegenerate', 'You have unsaved edits. Regenerating replaces them. Continue?'))) return;
    cp.generate(prefs.outputs, jobOptions(), { instructions: prefs.instructions, rebuildOutline: prefs.rebuildOutline });
    setPrefs((p) => ({ ...p, rebuildOutline: false }));
  };

  if (cp.loading) {
    return <div className="cp-screen cp-loading">{t('coursePrep.loading', 'Loading…')}</div>;
  }

  if (!capabilities) {
    return (
      <div className="cp-screen cp-loading">
        <div className="cp-note cp-note-error" role="alert">
          {cp.error ? describeError(cp.error, t) : t('coursePrep.unavailable', 'Course preparation is not available.')}
        </div>
      </div>
    );
  }

  return (
    <div className={`cp-screen${cp.course ? '' : ' cp-screen-start'}`}>
      <div className="cp-left">
        <CourseInputs cp={cp} prefs={prefs} onPrefs={setPrefs} onGenerate={generate} />
      </div>
      {cp.course && (
        <div className="cp-right">
          <DraftsPanel cp={cp} jobOptions={jobOptions} instructions={prefs.instructions} onDirtyChange={onDirtyChange} />
        </div>
      )}
    </div>
  );
};

export default CoursePrepScreen;
