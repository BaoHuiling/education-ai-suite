import { useCallback, useEffect, useState } from 'react';
import { listSessions, type ClassSession } from '../services/api';

export function sessionLabel(session: ClassSession | undefined, sessionId: string): string {
  return session?.session_name || sessionId;
}

export function isIndexing(session: ClassSession): boolean {
  return session.ingest_status === 'in_progress' || session.ingest_status === 'pending';
}

export function useClassSessions() {
  const [sessions, setSessions] = useState<ClassSession[]>([]);

  const refresh = useCallback(async (): Promise<ClassSession[]> => {
    try {
      const all = await listSessions();
      const indexed = all
        .filter((s) => s.ingest && Object.keys(s.ingest).length > 0)
        .reverse();
      setSessions(indexed);
      return indexed;
    } catch {
      return [];
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  return { sessions, refresh };
}
