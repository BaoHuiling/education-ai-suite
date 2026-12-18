// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

// Client for /api/v1/course-prep (workspace) and /api/v1/content-gen (jobs).

import { safeApiCall } from './api';

const BASE_URL: string = (import.meta.env.VITE_API_BASE_URL as string | undefined) || 'http://127.0.0.1:8000';
const CP = '/api/v1/course-prep';
const CG = '/api/v1/content-gen';

export type CoursePrepOutput = 'summary' | 'lesson_plan';
export const OUTPUT_KINDS: readonly CoursePrepOutput[] = ['summary', 'lesson_plan'];
export type CoursePrepLanguage = 'en' | 'zh';
export type DraftStatus = 'none' | 'generating' | 'draft' | 'edited' | 'failed' | 'stale';
export type ExportFormat = 'docx' | 'md' | 'pdf';

export interface CoursePrepCapabilities {
  formats: { extension: string; kind: string }[];
  limits: { max_files: number; max_file_mb: number; max_total_mb: number; max_pages: number; max_chars: number };
  outputs: { id: CoursePrepOutput; export: ExportFormat[] }[];
  defaults: { language: CoursePrepLanguage; lesson: { duration_min: number } };
  model: { name?: string | null; device?: string | null; weight_format?: string | null; runs_locally: boolean };
  ocr_enabled: boolean;
}

export interface CourseSummary {
  course_id: string;
  title: string;
  language: CoursePrepLanguage | null;
  audience: string;
  created_at: string;
  updated_at: string;
  material_count?: number;
  outputs?: OutputSummary[];
}

export interface MaterialInfo {
  material_id: string;
  filename: string;
  kind: 'text' | 'pdf' | 'pptx' | 'docx';
  pages: number | null;
  slides: number | null;
  chars: number;
  est_tokens: number;
  warnings: string[];
}

export interface OutputSummary {
  type: CoursePrepOutput;
  status: DraftStatus;
  revision: number;
  updated_at: string | null;
  error_code: string | null;
}

export interface CourseView extends CourseSummary {
  outline: { exists: boolean; stale: boolean };
  materials: MaterialInfo[];
  outputs: OutputSummary[];
  active_job_id: string | null;
}

export interface RejectedFile {
  filename: string;
  code: string;
  message: string;
}

export interface UploadResult {
  materials: MaterialInfo[];
  rejected: RejectedFile[];
}

export interface Topic {
  id: string;
  title: string;
  summary: string;
  key_points: string[];
  keywords: string[];
  source_refs: string[];
}

export interface OutlineView {
  outline: { title: string; subject: string; learning_objectives: string[]; topics: Topic[] };
  stale: boolean;
  sources: Record<string, string>;
}

export interface SummaryContent {
  overview: string;
  key_points: string[];
  glossary: { term: string; definition: string }[];
}

export type LessonPhase = 'introduction' | 'concept_introduction' | 'guided_learning' | 'application' | 'closure';
export const LESSON_PHASES: readonly LessonPhase[] = ['introduction', 'concept_introduction', 'guided_learning', 'application', 'closure'];

export interface LessonSection {
  phase: LessonPhase;
  minutes: number;
  title: string;
  objective: string;
  teacher_activity: string;
  student_activity: string;
  source_refs: string[];
}

export interface LessonPlanContent {
  title: string;
  subject: string;
  grade: string;
  textbook: string;
  unit: string;
  duration_min: number;
  teaching_mode: string;
  prepared_by: string;
  curriculum: { alignment: string; competencies: string; learning_domain: string; interdisciplinary: string };
  learner: { prior_knowledge: string; readiness: string; needs: string; engagement: string };
  objectives: string[];
  teaching_focus: string;
  teaching_challenges: string;
  key_concepts: { topic: string; concepts: string }[];
  resources: string[];
  sections: LessonSection[];
  engagement_activities: string[];
  assessment: { formative: string; summative: string; criteria: string };
  expected_outcomes: string[];
  homework: { core_assignment: string; extension_activity: string; additional_resources: string };
  board_plan: string[];
  reflection: string[];
}

export interface OutputView<T = SummaryContent | LessonPlanContent> extends OutputSummary {
  label: string;
  content: T | null;
  markdown: string;
  warnings: string[];
  error_detail: string | null;
}

export type JobState = 'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'cancelled' | 'interrupted';
export type StepState = 'pending' | 'running' | 'done' | 'failed' | 'skipped' | 'cancelled';
export const FINISHED_JOB_STATES: readonly JobState[] = ['completed', 'partial', 'failed', 'cancelled', 'interrupted'];

export interface JobStep {
  id: 'ingest' | 'topics' | CoursePrepOutput;
  status: StepState;
  detail: string | null;
  stage?: string | null;
  stage_detail?: string | null;
  error_code: string | null;
}

export interface JobView {
  job_id: string;
  status: JobState;
  steps: JobStep[];
  error: string | null;
}

export interface JobOptions {
  language?: CoursePrepLanguage;
  audience?: string;
  lesson?: { duration_min: number };
}

export class CoursePrepError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly fields: { field: string; message: string }[];

  constructor(message: string, status: number, code?: string, fields: { field: string; message: string }[] = []) {
    super(message);
    this.name = 'CoursePrepError';
    this.status = status;
    this.code = code;
    this.fields = fields;
  }
}

async function toError(res: Response): Promise<CoursePrepError> {
  const body = await res.json().catch(() => null);
  const detail = body?.detail;
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    return new CoursePrepError(detail.message || `Request failed (${res.status})`, res.status, detail.code, detail.errors ?? []);
  }
  if (Array.isArray(detail)) {
    const first = detail[0];
    return new CoursePrepError(first?.msg || `Request failed (${res.status})`, res.status, 'invalid_request');
  }
  return new CoursePrepError(typeof detail === 'string' ? detail : `Request failed (${res.status})`, res.status);
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  return safeApiCall(async () => {
    const res = await fetch(`${BASE_URL}${path}`, { cache: 'no-store', ...init });
    if (!res.ok) throw await toError(res);
    return (await res.json()) as T;
  });
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: body === undefined ? undefined : JSON.stringify(body),
});

const enc = encodeURIComponent;

export const getCapabilities = () => request<CoursePrepCapabilities>(`${CP}/capabilities`);

export const listCourses = () => request<{ courses: CourseSummary[] }>(`${CP}/courses`).then((r) => r.courses);

export const createCourse = (body: { title?: string; language?: CoursePrepLanguage | null; audience?: string }) =>
  request<CourseSummary>(`${CP}/courses`, json('POST', body));

export const getCourse = (id: string) => request<CourseView>(`${CP}/courses/${enc(id)}`);

export const updateCourse = (id: string, body: { title?: string; language?: CoursePrepLanguage; audience?: string }) =>
  request<CourseSummary>(`${CP}/courses/${enc(id)}`, json('PATCH', body));

export const deleteCourse = (id: string) => request<{ deleted: boolean }>(`${CP}/courses/${enc(id)}`, { method: 'DELETE' });

export function uploadMaterials(id: string, files: File[], text?: { text: string; name: string }): Promise<UploadResult> {
  const form = new FormData();
  files.forEach((file) => form.append('files', file));
  if (text) {
    form.append('text', text.text);
    form.append('name', text.name);
  }
  return request<UploadResult>(`${CP}/courses/${enc(id)}/materials`, { method: 'POST', body: form });
}

export const deleteMaterial = (id: string, materialId: string) =>
  request<{ deleted: boolean }>(`${CP}/courses/${enc(id)}/materials/${enc(materialId)}`, { method: 'DELETE' });

export const getOutline = (id: string) => request<OutlineView>(`${CP}/courses/${enc(id)}/outline`);

export const getMaterialText = (id: string, materialId: string) =>
  request<{ material_id: string; text: string; truncated: boolean }>(
    `${CP}/courses/${enc(id)}/materials/${enc(materialId)}/text`,
  );

export const getOutput = <T = SummaryContent | LessonPlanContent>(id: string, kind: CoursePrepOutput) =>
  request<OutputView<T>>(`${CP}/courses/${enc(id)}/outputs/${kind}`);

export const saveOutput = <T>(id: string, kind: CoursePrepOutput, content: T, baseRevision: number) =>
  request<OutputView<T>>(`${CP}/courses/${enc(id)}/outputs/${kind}`, json('PUT', { content, base_revision: baseRevision }));

export const revertOutput = <T>(id: string, kind: CoursePrepOutput) =>
  request<OutputView<T>>(`${CP}/courses/${enc(id)}/outputs/${kind}/revert`, { method: 'POST' });

export const startJob = (
  courseId: string,
  outputs: CoursePrepOutput[],
  options: JobOptions,
  extra: { instructions?: string; rebuildOutline?: boolean } = {},
) =>
  request<{ job_id: string; status: JobState }>(`${CG}/jobs`, json('POST', {
    source: { type: 'course', course_id: courseId },
    outputs,
    options,
    instructions: extra.instructions?.trim() || null,
    rebuild_outline: !!extra.rebuildOutline,
  }));

export const regenerateOutput = (courseId: string, kind: CoursePrepOutput, options: JobOptions, instructions?: string) =>
  request<{ job_id: string; status: JobState }>(
    `${CP}/courses/${enc(courseId)}/outputs/${kind}/regenerate`,
    json('POST', { options, instructions: instructions?.trim() || null }),
  );

export const getJob = (jobId: string) => request<JobView>(`${CG}/jobs/${enc(jobId)}`);

export const cancelJob = (jobId: string) => request<JobView>(`${CG}/jobs/${enc(jobId)}/cancel`, { method: 'POST' });

/** Download an export through the browser's save flow. */
export async function downloadExport(courseId: string, kind: CoursePrepOutput, format: ExportFormat): Promise<void> {
  const res = await safeApiCall(() =>
    fetch(`${BASE_URL}${CP}/courses/${enc(courseId)}/outputs/${kind}/export?format=${format}`, { cache: 'no-store' }),
  );
  if (!res.ok) throw await toError(res);
  await saveBlob(res, `${kind}.${format}`);
}

export async function downloadAll(courseId: string): Promise<void> {
  const res = await safeApiCall(() => fetch(`${BASE_URL}${CP}/courses/${enc(courseId)}/export`, { cache: 'no-store' }));
  if (!res.ok) throw await toError(res);
  await saveBlob(res, 'course-prep.zip');
}

async function saveBlob(res: Response, fallbackName: string): Promise<void> {
  const disposition = res.headers.get('content-disposition') ?? '';
  const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(disposition);
  const name = match ? decodeURIComponent(match[1]) : fallbackName;
  const url = URL.createObjectURL(await res.blob());
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  URL.revokeObjectURL(url);
}
