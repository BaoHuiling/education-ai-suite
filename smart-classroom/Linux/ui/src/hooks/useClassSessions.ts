import { useCallback, useEffect, useState } from 'react';
import { useAppSelector } from '../redux/hooks';
import { listSessions, type ClassSession } from '../services/api';

export function sessionLabel(session: ClassSession | undefined, sessionId: string): string {
  return session?.session_name || sessionId;
}

export function isIndexing(session: ClassSession): boolean {
  return session.ingest_status === 'in_progress' || session.ingest_status === 'pending';
}

export function useClassSessions() {
  const [sessions, setSessions] = useState<ClassSession[]>([]);
  const ingestKey = useAppSelector((s) =>
    Object.values(s.ui.ingestStatusBySession).map((i) => `${i.session_id}:${i.status}`).join(','),
  );

  const refresh = useCallback(async (): Promise<ClassSession[]> => {
    try {
      const all = await listSessions();
      const recent = all.reverse();
      setSessions(recent);
      return recent;
    } catch {
      return [];
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh, ingestKey]);

  return { sessions, refresh };
}
