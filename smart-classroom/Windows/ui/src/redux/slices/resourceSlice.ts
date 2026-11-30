import { createSlice } from '@reduxjs/toolkit';
import type { PayloadAction } from '@reduxjs/toolkit';

// Columnar series from the backend's GET /metrics (monitoring/monitor.py:
// get_metrics). `t` is epoch ms; every other column is parallel to it.
export type SourceKey = 'cpu_utilization' | 'gpu_utilization' | 'npu_utilization' | 'memory' | 'power';
export type Columns = { t: number[] } & Record<string, number[]>;
export type MetricSeries = Record<SourceKey, Columns>;

export interface MetricsResponse {
  /** Pass back on the next request to receive only newer rows. */
  cursor: string | null;
  /** true: `series` is the whole history (replace); false: only new rows (append). */
  reset: boolean;
  series: Partial<Record<SourceKey, Columns>>;
}

const SOURCES: SourceKey[] = ['cpu_utilization', 'gpu_utilization', 'npu_utilization', 'memory', 'power'];

const emptySeries = (): MetricSeries =>
  Object.fromEntries(SOURCES.map(s => [s, { t: [] }])) as unknown as MetricSeries;

interface ResourceState {
  /** Session the series and cursor belong to. */
  sessionId: string | null;
  cursor: string | null;
  series: MetricSeries;
  lastUpdated: number | null;
}

const initialState: ResourceState = {
  sessionId: null,
  cursor: null,
  series: emptySeries(),
  lastUpdated: null,
};

const resourceSlice = createSlice({
  name: 'resource',
  initialState,
  reducers: {
    applyMetrics: (
      state,
      action: PayloadAction<{ sessionId: string; requestCursor: string | null; response: MetricsResponse }>,
    ) => {
      const { sessionId, requestCursor, response } = action.payload;
      if (response.reset) {
        const series = emptySeries();
        for (const s of SOURCES) if (response.series[s]) series[s] = response.series[s]!;
        state.series = series;
      } else {
        // A delta only continues the exact history it was requested against.
        // Anything else (another session, or an overlapping request that
        // already advanced the cursor) would duplicate or misplace rows.
        if (state.sessionId !== sessionId || state.cursor !== requestCursor) return;
        for (const s of SOURCES) {
          const incoming = response.series[s];
          if (!incoming?.t.length) continue;
          const cols = state.series[s];
          for (const [name, values] of Object.entries(incoming)) {
            const target = cols[name] ?? (cols[name] = []);
            for (const v of values) target.push(v);
          }
        }
      }
      state.sessionId = sessionId;
      state.cursor = response.cursor;
      state.lastUpdated = Date.now();
    },
    clearMetrics: () => initialState,
  },
});

export const { applyMetrics, clearMetrics } = resourceSlice.actions;
export default resourceSlice.reducer;
