import { useEffect, useRef } from "react";
import { useStore } from "react-redux";
import { useAppDispatch, useAppSelector } from "../../redux/hooks";
import type { RootState } from "../../redux/store";
import { getResourceMetrics } from "../../services/api";
import { applyMetrics } from "../../redux/slices/resourceSlice";

const POLL_MS = 3000;

const MetricsPoller: React.FC = () => {
  const sessionId = useAppSelector(s => s.ui.sessionId);
  const aiProcessing = useAppSelector(s => s.ui.aiProcessing);
  const csProcessing = useAppSelector(s => s.ui.csProcessing);
  const monitoringActive = useAppSelector(s => s.ui.monitoringActive);
  const summaryStatus = useAppSelector(s => s.summary.status);
  const monitoringPaused = useAppSelector(s => s.ui.monitoringPaused);
  const dispatch = useAppDispatch();
  const store = useStore<RootState>();

  const timeoutRef = useRef<number | null>(null);
  const finalFetchDoneRef = useRef(false);
  const lastSessionRef = useRef<string | null>(null);

  useEffect(() => {
    const effectiveSessionId = sessionId;

    if (lastSessionRef.current !== effectiveSessionId) {
      if (timeoutRef.current) { clearTimeout(timeoutRef.current); timeoutRef.current = null; }
      finalFetchDoneRef.current = false;
      lastSessionRef.current = effectiveSessionId;
    }

    if (!effectiveSessionId) {
      if (timeoutRef.current) { clearTimeout(timeoutRef.current); timeoutRef.current = null; }
      finalFetchDoneRef.current = false;
      return; // keep previous metrics visible
    }

    let cancelled = false;

    // Ask only for rows newer than what we hold for this session; the first
    // request of a session (no cursor) returns its whole history.
    const fetchMetrics = async () => {
      const held = store.getState().resource;
      const cursor = held.sessionId === effectiveSessionId ? held.cursor : null;
      const response = await getResourceMetrics(effectiveSessionId, cursor);
      // Drop answers that land after the user moved on to another session.
      if (response && store.getState().ui.sessionId === effectiveSessionId) {
        dispatch(applyMetrics({ sessionId: effectiveSessionId, requestCursor: cursor, response }));
      }
    };

    // Stop polling when monitoring has been paused by the duration timer
    if (monitoringPaused) {
      if (timeoutRef.current) { clearTimeout(timeoutRef.current); timeoutRef.current = null; }
      return;
    }

    if (summaryStatus === 'done' && !aiProcessing && !csProcessing) {
      if (timeoutRef.current) { clearTimeout(timeoutRef.current); timeoutRef.current = null; }
      if (!finalFetchDoneRef.current) {
        (async () => {
          try { await fetchMetrics(); } catch { /* best effort: keep what is shown */ }
          finally { finalFetchDoneRef.current = true; }
        })();
      }
      return;
    }

    const shouldPoll = monitoringActive || aiProcessing || csProcessing || summaryStatus === 'streaming';
    if (!shouldPoll) return;

    const poll = async () => {
      if (cancelled) return;
      try { await fetchMetrics(); } catch (e) { console.warn('Metrics poll error:', e); }
      finally { if (!cancelled) timeoutRef.current = window.setTimeout(poll, POLL_MS); }
    };
    poll();

    return () => {
      cancelled = true;
      if (timeoutRef.current) { clearTimeout(timeoutRef.current); timeoutRef.current = null; }
    };
  }, [sessionId, aiProcessing, csProcessing, monitoringActive, summaryStatus, monitoringPaused, dispatch, store]);

  return null;
};

export default MetricsPoller;
