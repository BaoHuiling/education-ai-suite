// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0

import React, { useEffect, useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import '../../assets/css/UploadSection.css';
import { csGetTags } from '../../services/api';

export const MAX_SESSION_NAME_LENGTH = 128;
export const MAX_SESSION_TAGS = 20;
export const MAX_TAG_LENGTH = 64;

interface SessionMetaFieldsProps {
  name: string;
  tags: string[];
  onNameChange: (name: string) => void;
  onTagsChange: (tags: string[]) => void;
  disabled?: boolean;
}

const SessionMetaFields: React.FC<SessionMetaFieldsProps> = ({
  name,
  tags,
  onNameChange,
  onTagsChange,
  disabled,
}) => {
  const { t } = useTranslation();
  const nameId = useId();
  const tagsId = useId();
  const suggestionsId = useId();
  const [tagInput, setTagInput] = useState('');
  const [knownTags, setKnownTags] = useState<string[]>([]);

  useEffect(() => {
    let cancelled = false;
    csGetTags()
      .then((list) => {
        if (!cancelled) setKnownTags(list);
      })
      .catch(() => {
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const pendingTag = tagInput.trim().replace(/,$/, '').trim();
  const atLimit = tags.length >= MAX_SESSION_TAGS;

  const commitTag = () => {
    if (!pendingTag || atLimit) return;
    if (!tags.includes(pendingTag)) onTagsChange([...tags, pendingTag]);
    setTagInput('');
  };

  const handleTagKeyDown = (ev: React.KeyboardEvent<HTMLInputElement>) => {
    if (ev.key !== 'Enter' && ev.key !== ',') return;
    ev.preventDefault();
    commitTag();
  };

  return (
    <div className="cs-meta-panel">
      <div className="cs-meta-row">
        <label className="cs-meta-title" htmlFor={nameId}>{t('sessionMeta.name')}</label>
        <input
          id={nameId}
          type="text"
          className="cs-meta-input"
          value={name}
          maxLength={MAX_SESSION_NAME_LENGTH}
          placeholder={t('sessionMeta.namePlaceholder')}
          onChange={(e) => onNameChange(e.target.value)}
          disabled={disabled}
        />
      </div>

      <div className="cs-meta-row">
        <label className="cs-meta-title" htmlFor={tagsId}>{t('sessionMeta.tags')}</label>
        {tags.length > 0 && (
          <div className="cs-chip-row">
            {tags.map((tag) => (
              <span key={tag} className="cs-chip">
                {tag}
                {!disabled && (
                  <button
                    type="button"
                    className="cs-chip-remove"
                    aria-label={t('sessionMeta.removeTag', { tag })}
                    onClick={() => onTagsChange(tags.filter((x) => x !== tag))}
                  >
                    ×
                  </button>
                )}
              </span>
            ))}
          </div>
        )}
        <input
          id={tagsId}
          type="text"
          className={`cs-meta-input cs-meta-input--tags${pendingTag ? ' cs-meta-input--pending' : ''}`}
          list={suggestionsId}
          value={tagInput}
          maxLength={MAX_TAG_LENGTH}
          placeholder={
            atLimit ? t('sessionMeta.tagLimit', { max: MAX_SESSION_TAGS }) : t('sessionMeta.tagsPlaceholder')
          }
          onChange={(e) => setTagInput(e.target.value)}
          onKeyDown={handleTagKeyDown}
          onBlur={commitTag}
          disabled={disabled || atLimit}
        />
        <datalist id={suggestionsId}>
          {knownTags
            .filter((tag) => !tags.includes(tag))
            .map((tag) => (
              <option key={tag} value={tag} />
            ))}
        </datalist>
      </div>
    </div>
  );
};

export default SessionMetaFields;
