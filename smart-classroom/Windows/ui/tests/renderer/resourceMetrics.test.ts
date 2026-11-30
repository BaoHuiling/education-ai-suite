// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import { describe, expect, it } from 'vitest';

import reducer, { applyMetrics, clearMetrics } from '../../src/redux/slices/resourceSlice';
import type { MetricsResponse } from '../../src/redux/slices/resourceSlice';

const full = (cursor: string, t: number[], value: number[]): MetricsResponse => ({
  cursor,
  reset: true,
  series: { cpu_utilization: { t, value } },
});

const delta = (cursor: string, t: number[], value: number[]): MetricsResponse => ({
  cursor,
  reset: false,
  series: { cpu_utilization: { t, value }, power: { t: [], value: [] } },
});

describe('resourceSlice.applyMetrics', () => {
  it('replaces on reset and appends deltas that continue the held cursor', () => {
    let state = reducer(undefined, applyMetrics({ sessionId: 's1', requestCursor: null, response: full('c1', [1, 2], [10, 20]) }));
    expect(state.series.cpu_utilization).toEqual({ t: [1, 2], value: [10, 20] });
    expect(state.series.gpu_utilization).toEqual({ t: [] });
    expect(state.cursor).toBe('c1');

    state = reducer(state, applyMetrics({ sessionId: 's1', requestCursor: 'c1', response: delta('c2', [3], [30]) }));
    expect(state.series.cpu_utilization).toEqual({ t: [1, 2, 3], value: [10, 20, 30] });
    expect(state.cursor).toBe('c2');
    expect(state.lastUpdated).not.toBeNull();
  });

  it('ignores a delta requested against an older cursor (overlapping polls)', () => {
    let state = reducer(undefined, applyMetrics({ sessionId: 's1', requestCursor: null, response: full('c1', [1], [10]) }));
    state = reducer(state, applyMetrics({ sessionId: 's1', requestCursor: 'c1', response: delta('c2', [2], [20]) }));
    const again = reducer(state, applyMetrics({ sessionId: 's1', requestCursor: 'c1', response: delta('c2', [2], [20]) }));
    expect(again).toBe(state);
    expect(again.series.cpu_utilization.t).toEqual([1, 2]);
  });

  it('ignores a delta for another session, but accepts its full history', () => {
    let state = reducer(undefined, applyMetrics({ sessionId: 's1', requestCursor: null, response: full('c1', [1], [10]) }));
    const stale = reducer(state, applyMetrics({ sessionId: 's2', requestCursor: 'c1', response: delta('x2', [9], [90]) }));
    expect(stale).toBe(state);

    state = reducer(state, applyMetrics({ sessionId: 's2', requestCursor: null, response: full('d1', [5], [50]) }));
    expect(state.sessionId).toBe('s2');
    expect(state.series.cpu_utilization).toEqual({ t: [5], value: [50] });
  });

  it('clears everything', () => {
    const state = reducer(undefined, applyMetrics({ sessionId: 's1', requestCursor: null, response: full('c1', [1], [10]) }));
    const cleared = reducer(state, clearMetrics());
    expect(cleared.sessionId).toBeNull();
    expect(cleared.cursor).toBeNull();
    expect(cleared.series.cpu_utilization.t).toEqual([]);
  });
});
