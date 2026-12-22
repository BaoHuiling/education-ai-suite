// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React, { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useAppDispatch, useAppSelector } from '../../redux/hooks';
import { setSessionIngest } from '../../redux/slices/uiSlice';
import { getSessionIngest, reingestSession, type SessionIngest } from '../../services/api';
import infoIcon from '../../assets/images/info-icon.svg';
import successIcon from '../../assets/images/success_icon.svg';
import warningIcon from '../../assets/images/warning-info.svg';
import attentionIcon from '../../assets/images/attention-triangle.svg';

const ICONS: Record<string, string> = {
  pending: infoIcon,
  queued: infoIcon,
  in_progress: infoIcon,
  ready: successIcon,
  failed: warningIcon,
  already_exists: attentionIcon,
};

interface ArtifactIngestStatusProps {
  ingest: SessionIngest | null;
  artifact: 'transcript' | 'summary';
}

const ArtifactIngestStatus: React.FC<ArtifactIngestStatusProps> = ({ ingest, artifact }) => {
  const { t } = useTranslation();
  const dispatch = useAppDispatch();
  const sessionName = useAppSelector((s) => s.ui.sessionName);
  const [retrying, setRetrying] = useState(false);

  const entry = ingest?.artifacts[artifact];
  let status: string | undefined = entry?.status;
  if (entry?.status === 'skipped') {
    // An unchanged re-run is skipped but stays indexed.
    if (entry.sha256) status = 'ready';
    else if (entry.reason === 'already_exists') status = 'already_exists';
  }
  const icon = status ? ICONS[status] : undefined;
  if (!ingest || !status || !icon) return null;
  if (status === 'pending' && !ingest.enabled) return null;

  const label = t(`sessionIngest.artifact.${status}`);
  const artifactName = t(`sessionIngest.artifactName.${artifact}`);
  let hint: string;
  if (status === 'queued' || status === 'in_progress') {
    const names = sessionName ? `${sessionName}_${ingest.session_id}` : ingest.session_id;
    hint = t('sessionIngest.stillIndexing', { names });
  } else if (status === 'failed' && entry?.error) {
    hint = t('sessionIngest.artifactHint.failedDetail', { artifact: artifactName, detail: entry.error });
  } else {
    hint = t(`sessionIngest.artifactHint.${status}`, { artifact: artifactName });
  }

  const retry = async () => {
    setRetrying(true);
    try {
      await reingestSession(ingest.session_id);
      dispatch(setSessionIngest(await getSessionIngest(ingest.session_id)));
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      window.dispatchEvent(new CustomEvent('global-error', { detail: t('sessionIngest.retryFailed', { detail }) }));
    } finally {
      setRetrying(false);
    }
  };

  return (
    <span className="tab-ingest">
      <span className={`tab-ingest-status tab-ingest-status--${status}`} title={`${label}\n${hint}`} role="status">
        <img className="tab-ingest-icon" src={icon} alt={label} />
      </span>
      {status === 'failed' && (
        <button type="button" className="tab-ingest-retry" onClick={retry} disabled={retrying}>
          {retrying ? t('sessionIngest.retrying') : t('sessionIngest.retry')}
        </button>
      )}
    </span>
  );
};

export default ArtifactIngestStatus;
