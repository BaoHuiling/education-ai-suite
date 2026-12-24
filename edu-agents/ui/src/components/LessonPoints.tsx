// SPDX-FileCopyrightText: (C) 2026 Intel Corporation
// SPDX-License-Identifier: Apache-2.0
import { useTranslation } from 'react-i18next'

/** The knowledge points the planner found in the class; the ones a question tests are highlighted. */
export default function LessonPoints({ points, chosen }: { points?: string[]; chosen: (string | undefined)[] }) {
  const { t } = useTranslation()
  if (!points?.length) return null
  return (
    <div className="lesson-points">
      <b>{t('review.lessonKnowledgePoints')}:</b>
      {points.map((p) => <span key={p} className={chosen.includes(p) ? 'chip' : 'chip soft'}>{p}</span>)}
    </div>
  )
}
