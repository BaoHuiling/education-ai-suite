import { useCallback, useEffect, useState } from 'react';
import { useAppSelector } from '../redux/hooks';
import { listSessions, type ClassSession } from '../services/api';

const PAGE_SIZE = 200;

export function sessionLabel(session: ClassSession | undefined, sessionId: string): string {
  return session?.session_name || sessionId;
}

export function isIndexing(session: ClassSession): boolean {
  return session.ingest_status === 'in_progress' || session.ingest_status === 'pending';
}

async function listClassSessions(): Promise<ClassSession[]> {
  const sessions: ClassSession[] = [];
  for (;;) {
    const page = await listSessions(PAGE_SIZE, sessions.length);
    sessions.push(...page.sessions);
    if (page.sessions.length === 0 || sessions.length >= page.total) return sessions;
  }
}

export function useClassSessions() {
  const [sessions, setSessions] = useState<ClassSession[]>([]);
  const ingestKey = useAppSelector((s) =>
    Object.values(s.ui.ingestStatusBySession).map((i) => `${i.session_id}:${i.status}`).join(','),
  );

  const refresh = useCallback(async (): Promise<ClassSession[]> => {
    try {
      const all = await listClassSessions();
      setSessions(all);
      return all;
    } catch {
      return [];
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh, ingestKey]);

  return { sessions, refresh };
}
