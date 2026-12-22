import { useEffect } from 'react';
import { useAppDispatch, useAppSelector } from '../redux/hooks';
import { setSessionIngest } from '../redux/slices/uiSlice';
import { getSessionIngest, type SessionIngest, type SessionIngestStatus } from '../services/api';

const ACTIVE_POLL_MS = 4000;
const IDLE_POLL_MS = 10000;
const MAX_CONSECUTIVE_ERRORS = 5;

const SETTLED_ARTIFACT_STATUSES = ['ready', 'failed', 'skipped'];

export function isIngestSettled(ingest: SessionIngest): boolean {
  if (!ingest.enabled) return true;
  return Object.values(ingest.artifacts).every((a) => SETTLED_ARTIFACT_STATUSES.includes(a.status));
}

export function ingestStatusKey(status: SessionIngestStatus): string {
  return `sessionIngest.status.${status}`;
}

export function useSessionIngestStatus(sessionId: string | null, enabled = true): SessionIngest | null {
  const dispatch = useAppDispatch();
  const ingest = useAppSelector((s) => (sessionId ? s.ui.ingestStatusBySession[sessionId] ?? null : null));
  const settled = ingest ? isIngestSettled(ingest) : false;

  useEffect(() => {
    if (!sessionId || !enabled || settled) return;
    let cancelled = false;
    let timer: number | undefined;
    let errors = 0;

    const poll = async () => {
      let delay = ACTIVE_POLL_MS;
      try {
        const next = await getSessionIngest(sessionId);
        if (cancelled) return;
        errors = 0;
        dispatch(setSessionIngest(next));
        if (isIngestSettled(next)) return;
        if (next.status !== 'in_progress') delay = IDLE_POLL_MS;
      } catch {
        if (cancelled || ++errors >= MAX_CONSECUTIVE_ERRORS) return;
      }
      timer = window.setTimeout(poll, delay);
    };

    poll();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [sessionId, enabled, settled, dispatch]);

  return ingest;
}
