// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState } from 'react';
import type { TFunction } from 'i18next';
import * as api from '../services/coursePrepApi';
import type {
  CoursePrepCapabilities,
  CoursePrepOutput,
  CourseSummary,
  CourseView,
  JobOptions,
  JobView,
  OutlineView,
  RejectedFile,
} from '../services/coursePrepApi';
import { BACKEND_UNAVAILABLE_MESSAGE } from '../services/api';

const COURSE_KEY = 'coursePrep.courseId';
const POLL_MS = 1000;

/** A file that is uploaded but not yet read; PDFs may need OCR for scanned or handwritten pages. */
export interface PendingMaterial {
  key: string;
  batch: number;
  name: string;
  isPdf: boolean;
}

/** The text to show for a failed call: the translated reason for a known code, else the server's message. */
export function describeError(err: unknown, t: TFunction): string {
  if (err instanceof api.CoursePrepError && err.code) {
    return t(`coursePrep.errors.${err.code}`, { defaultValue: err.message });
  }
  if (err instanceof Error) {
    return err.message === BACKEND_UNAVAILABLE_MESSAGE ? t('coursePrep.errors.backend', err.message) : err.message;
  }
  return String(err);
}

export function useCoursePrep() {
  const [capabilities, setCapabilities] = useState<CoursePrepCapabilities | null>(null);
  const [courses, setCourses] = useState<CourseSummary[]>([]);
  const [course, setCourse] = useState<CourseView | null>(null);
  const [outline, setOutline] = useState<OutlineView | null>(null);
  const [job, setJob] = useState<JobView | null>(null);
  const [rejected, setRejected] = useState<RejectedFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState<PendingMaterial[]>([]);
  const uploading = pending.length > 0;
  const [error, setError] = useState<unknown>(null);
  const [generation, setGeneration] = useState(0);

  const timer = useRef<number | null>(null);
  const polledJob = useRef<string | null>(null);
  const courseRef = useRef<string | null>(null);
  const alive = useRef(true);
  const creating = useRef<Promise<string | undefined> | null>(null);
  const batchSeq = useRef(0);
  const inflight = useRef(0);

  const stopPolling = useCallback(() => {
    if (timer.current !== null) window.clearInterval(timer.current);
    timer.current = null;
    polledJob.current = null;
  }, []);

  const loadCourse = useCallback(async (id: string): Promise<CourseView | null> => {
    try {
      const view = await api.getCourse(id);
      if (!alive.current || courseRef.current !== id) return null;
      setCourse(view);
      if (view.outline.exists) {
        api.getOutline(id).then((o) => alive.current && courseRef.current === id && setOutline(o)).catch(() => undefined);
      } else {
        setOutline(null);
      }
      return view;
    } catch (err) {
      if (!alive.current) return null;
      // A course deleted elsewhere: forget it rather than keep showing an error on every visit.
      if (err instanceof api.CoursePrepError && err.status === 404) {
        courseRef.current = null;
        localStorage.removeItem(COURSE_KEY);
        setCourse(null);
        setOutline(null);
      } else {
        setError(err);
      }
      return null;
    }
  }, []);

  const refreshCourses = useCallback(async () => {
    try {
      const list = await api.listCourses();
      if (alive.current) setCourses(list);
    } catch (err) {
      if (alive.current) setError(err);
    }
  }, []);

  const poll = useCallback((jobId: string) => {
    if (polledJob.current === jobId) return;
    stopPolling();
    polledJob.current = jobId;
    const tick = async () => {
      try {
        const view = await api.getJob(jobId);
        if (!alive.current || polledJob.current !== jobId) return;
        setJob(view);
        if (api.FINISHED_JOB_STATES.includes(view.status)) {
          stopPolling();
          const id = courseRef.current;
          if (id) await loadCourse(id);
          setGeneration((n) => n + 1);
          refreshCourses();
        }
      } catch (err) {
        if (!alive.current) return;
        stopPolling();
        setError(err);
      }
    };
    tick();
    timer.current = window.setInterval(tick, POLL_MS);
  }, [loadCourse, refreshCourses, stopPolling]);

  const selectCourse = useCallback(async (id: string | null) => {
    stopPolling();
    courseRef.current = id;
    setJob(null);
    setRejected([]);
    setError(null);
    setOutline(null);
    if (!id) {
      localStorage.removeItem(COURSE_KEY);
      setCourse(null);
      return;
    }
    localStorage.setItem(COURSE_KEY, id);
    const view = await loadCourse(id);
    if (view?.active_job_id) poll(view.active_job_id);
  }, [loadCourse, poll, stopPolling]);

  useEffect(() => {
    alive.current = true;
    (async () => {
      try {
        const [caps, list] = await Promise.all([api.getCapabilities(), api.listCourses()]);
        if (!alive.current) return;
        setCapabilities(caps);
        setCourses(list);
        const saved = localStorage.getItem(COURSE_KEY);
        const pick = list.find((c) => c.course_id === saved) ?? list[0];
        if (pick) await selectCourse(pick.course_id);
      } catch (err) {
        if (alive.current) setError(err);
      } finally {
        if (alive.current) setLoading(false);
      }
    })();
    return () => {
      alive.current = false;
      stopPolling();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** Run an action, surfacing its failure; resolves to its result or undefined. */
  const guarded = useCallback(async <T,>(action: () => Promise<T>): Promise<T | undefined> => {
    setError(null);
    try {
      return await action();
    } catch (err) {
      if (alive.current) setError(err);
      return undefined;
    }
  }, []);

  const createNewCourse = useCallback(
    (title: string, language: CoursePrepCapabilities['defaults']['language'] | null = null, audience = '') =>
      guarded(async () => {
        const created = await api.createCourse({ title, language, audience });
        await refreshCourses();
        await selectCourse(created.course_id);
        return created.course_id;
      }),
    [guarded, refreshCourses, selectCourse],
  );

  const ensureCourse = useCallback(async (): Promise<string | undefined> => {
    if (courseRef.current) return courseRef.current;
    // Uploads that overlap before the first course exists must share one new course.
    creating.current ??= createNewCourse('').finally(() => { creating.current = null; });
    return creating.current;
  }, [createNewCourse]);

  const updateMeta = useCallback(
    (patch: { title?: string; language?: 'en' | 'zh'; audience?: string }) =>
      guarded(async () => {
        const id = courseRef.current;
        if (!id) return;
        await api.updateCourse(id, patch);
        await Promise.all([loadCourse(id), refreshCourses()]);
      }),
    [guarded, loadCourse, refreshCourses],
  );

  const removeCourse = useCallback(
    (id: string) =>
      guarded(async () => {
        await api.deleteCourse(id);
        const rest = (await api.listCourses());
        setCourses(rest);
        if (courseRef.current === id) await selectCourse(rest[0]?.course_id ?? null);
      }),
    [guarded, selectCourse],
  );

  const addMaterials = useCallback(
    async (files: File[], text?: { text: string; name: string }) => {
      const batch = ++batchSeq.current;
      if (inflight.current === 0) setRejected([]);
      inflight.current += 1;
      setPending((list) => [
        ...list,
        ...files.map((f, i) => ({ key: `${batch}:${i}:${f.name}`, batch, name: f.name, isPdf: /\.pdf$/i.test(f.name) })),
        ...(text ? [{ key: `${batch}:pasted`, batch, name: text.name, isPdf: false }] : []),
      ]);
      try {
        const id = await ensureCourse();
        if (!id) return;
        const result = await guarded(() => api.uploadMaterials(id, files, text));
        if (result) setRejected((prev) => [...prev, ...result.rejected]);
        await Promise.all([loadCourse(id), refreshCourses()]);
      } finally {
        inflight.current -= 1;
        if (alive.current) setPending((list) => list.filter((p) => p.batch !== batch));
      }
    },
    [ensureCourse, guarded, loadCourse, refreshCourses],
  );

  const removeMaterial = useCallback(
    (materialId: string) =>
      guarded(async () => {
        const id = courseRef.current;
        if (!id) return;
        await api.deleteMaterial(id, materialId);
        await loadCourse(id);
      }),
    [guarded, loadCourse],
  );

  const generate = useCallback(
    (outputs: CoursePrepOutput[], options: JobOptions, extra: { instructions?: string; rebuildOutline?: boolean }) =>
      guarded(async () => {
        const id = courseRef.current;
        if (!id) return;
        const started = await api.startJob(id, outputs, options, extra);
        setJob({ job_id: started.job_id, status: 'queued', error: null, steps: [] });
        poll(started.job_id);
      }),
    [guarded, poll],
  );

  const regenerate = useCallback(
    (kind: CoursePrepOutput, options: JobOptions, instructions?: string) =>
      guarded(async () => {
        const id = courseRef.current;
        if (!id) return;
        const started = await api.regenerateOutput(id, kind, options, instructions);
        setJob({ job_id: started.job_id, status: 'queued', error: null, steps: [] });
        poll(started.job_id);
      }),
    [guarded, poll],
  );

  const cancel = useCallback(
    () => guarded(async () => { if (job) await api.cancelJob(job.job_id); }),
    [guarded, job],
  );

  const dismissJob = useCallback(() => setJob(null), []);

  const running = !!job && !api.FINISHED_JOB_STATES.includes(job.status);

  return {
    capabilities, courses, course, outline, job, rejected, loading, uploading, pending, error, generation, running,
    clearError: () => setError(null),
    setError,
    selectCourse, createNewCourse, updateMeta, removeCourse,
    addMaterials, removeMaterial, generate, regenerate, cancel, dismissJob,
    reloadCourse: () => (courseRef.current ? loadCourse(courseRef.current) : Promise.resolve(null)),
  };
}

export type CoursePrep = ReturnType<typeof useCoursePrep>;
