// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React, { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { useTranslation } from 'react-i18next';
import { describeError } from '../../hooks/useCoursePrep';
import { getMaterialText } from '../../services/coursePrepApi';
import type { MaterialInfo } from '../../services/coursePrepApi';

interface MaterialPreviewProps {
  courseId: string;
  material: MaterialInfo;
  onClose: () => void;
}

interface Block {
  ref: string;
  body: string;
}

/** The server joins sections as "[ref] text"; split them back so each reads as its own block. */
function toBlocks(text: string): Block[] {
  return text
    .split(/\n\n(?=\[[^\]\n]+\] )/)
    .map((part) => {
      const match = /^\[([^\]\n]+)\] ([\s\S]*)$/.exec(part);
      return match ? { ref: match[1], body: match[2].trim() } : { ref: '', body: part.trim() };
    })
    .filter((b) => b.body);
}

/** The text the AI reads from a file, so a teacher can check it, scanned pages included. */
const MaterialPreview: React.FC<MaterialPreviewProps> = ({ courseId, material, onClose }) => {
  const { t } = useTranslation();
  const [state, setState] = useState<{ text: string; truncated: boolean } | null>(null);
  const [error, setError] = useState<unknown>(null);
  const blocks = useMemo(() => (state ? toBlocks(state.text) : []), [state]);

  useEffect(() => {
    let cancelled = false;
    getMaterialText(courseId, material.material_id)
      .then((r) => { if (!cancelled) setState({ text: r.text, truncated: r.truncated }); })
      .catch((err) => { if (!cancelled) setError(err); });
    return () => { cancelled = true; };
  }, [courseId, material.material_id]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return createPortal(
    <div className="cp-modal-backdrop" onClick={onClose}>
      <div
        className="cp-modal"
        role="dialog"
        aria-modal="true"
        aria-label={material.filename}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="cp-modal-head">
          <div>
            <h3 title={material.filename}>{material.filename}</h3>
            <div className="cp-hint">{t('coursePrep.preview.hint', 'This is the text the AI reads from this file.')}</div>
          </div>
          <button type="button" className="cp-icon-btn" aria-label={t('coursePrep.preview.close', 'Close')} onClick={onClose}>
            ×
          </button>
        </div>
        <div className="cp-modal-body">
          {error ? (
            <div className="cp-note cp-note-error" role="alert">{describeError(error, t)}</div>
          ) : !state ? (
            <div className="cp-empty">{t('coursePrep.loading', 'Loading…')}</div>
          ) : !state.text.trim() ? (
            <div className="cp-empty">{t('coursePrep.preview.empty', 'No text could be read from this file.')}</div>
          ) : (
            <div className="cp-preview-text">
              {blocks.map((b, i) => (
                <section key={i} className="cp-preview-block">
                  {b.ref && <div className="cp-preview-ref">{b.ref}</div>}
                  <p>{b.body}</p>
                </section>
              ))}
            </div>
          )}
          {state?.truncated && (
            <div className="cp-note">{t('coursePrep.preview.truncated', 'Only the first part is shown. The AI still reads the whole file.')}</div>
          )}
        </div>
      </div>
    </div>,
    document.body,
  );
};

export default MaterialPreview;
