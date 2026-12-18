// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { afterEach, describe, expect, it, vi } from 'vitest';
import { CoursePrepError, getCourse, startJob, uploadMaterials } from '../../src/services/coursePrepApi';

const reply = (status: number, body: unknown) =>
  Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));

afterEach(() => vi.unstubAllGlobals());

describe('course preparation client', () => {
  it('turns a coded error response into a CoursePrepError', async () => {
    vi.stubGlobal('fetch', vi.fn(() => reply(409, { detail: { code: 'stale_revision', message: 'changed' } })));
    const err = await getCourse('abc').catch((e) => e);
    expect(err).toBeInstanceOf(CoursePrepError);
    expect(err).toMatchObject({ status: 409, code: 'stale_revision', message: 'changed' });
  });

  it('keeps the field errors of a rejected edit', async () => {
    const errors = [{ field: 'overview', message: 'required' }];
    vi.stubGlobal('fetch', vi.fn(() => reply(400, { detail: { code: 'invalid_content', message: 'bad', errors } })));
    const err = await getCourse('abc').catch((e) => e);
    expect(err.fields).toEqual(errors);
  });

  it('reads the first message of a framework validation error', async () => {
    vi.stubGlobal('fetch', vi.fn(() => reply(422, { detail: [{ msg: 'outputs: too short' }] })));
    const err = await getCourse('abc').catch((e) => e);
    expect(err).toMatchObject({ status: 422, message: 'outputs: too short', code: 'invalid_request' });
  });

  it('starts a course job with the options and trimmed instructions', async () => {
    const fetchMock = vi.fn(() => reply(202, { job_id: 'j1', status: 'queued' }));
    vi.stubGlobal('fetch', fetchMock);
    await startJob('c1', ['summary', 'lesson_plan'], { lesson: { duration_min: 60 } }, { instructions: '  short  ', rebuildOutline: true });
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/api\/v1\/content-gen\/jobs$/);
    expect(JSON.parse(init.body as string)).toEqual({
      source: { type: 'course', course_id: 'c1' },
      outputs: ['summary', 'lesson_plan'],
      options: { lesson: { duration_min: 60 } },
      instructions: 'short',
      rebuild_outline: true,
    });
  });

  it('uploads files and pasted text as one multipart form without a content type', async () => {
    const fetchMock = vi.fn(() => reply(201, { materials: [], rejected: [] }));
    vi.stubGlobal('fetch', fetchMock);
    await uploadMaterials('c1', [new File(['x'], 'a.txt')], { text: 'hello', name: 'pasted.txt' });
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    const form = init.body as FormData;
    expect(form.getAll('files')).toHaveLength(1);
    expect(form.get('text')).toBe('hello');
    expect(form.get('name')).toBe('pasted.txt');
    expect(init.headers).toBeUndefined();
  });
});
