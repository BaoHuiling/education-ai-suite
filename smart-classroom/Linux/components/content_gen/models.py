# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Data model shared by the content-generation engine, its store and its API."""

from __future__ import annotations

from typing import Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, model_validator

OutputKind = Literal["summary", "lesson_plan"]

#: Fixed generation order; every output is independent of the others.
OUTPUT_ORDER: Tuple[str, ...] = ("summary", "lesson_plan")

MaterialKind = Literal["text", "pdf", "pptx", "docx"]

SCHEMA_VERSION = 1


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


# ---------------------------------------------------------------------------
# Materials and outline
# ---------------------------------------------------------------------------

class Section(_Model):
    ref: str                    # "p12", "s5", "para-3"
    text: str


class MaterialStats(_Model):
    pages: Optional[int] = None
    slides: Optional[int] = None
    chars: int = 0
    est_tokens: int = 0


class Material(_Model):
    material_id: str
    filename: str
    kind: MaterialKind
    sections: List[Section] = Field(default_factory=list)
    stats: MaterialStats = Field(default_factory=MaterialStats)
    warnings: List[str] = Field(default_factory=list)
    created_at: str = ""


class Topic(_Model):
    id: str
    title: str
    summary: str = ""
    key_points: List[str] = Field(default_factory=list)
    keywords: List[str] = Field(default_factory=list)
    source_refs: List[str] = Field(default_factory=list)    # "<material_id>:<section ref>"


class Outline(_Model):
    title: str = ""
    subject: str = ""
    learning_objectives: List[str] = Field(default_factory=list)
    topics: List[Topic] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Options
# ---------------------------------------------------------------------------

class LessonOptions(_Model):
    duration_min: int = Field(45, ge=10, le=240)


class GenOptions(_Model):
    language: Optional[Literal["en", "zh"]] = None       # None = app.language
    audience: str = Field("", max_length=120)
    lesson: LessonOptions = Field(default_factory=LessonOptions)


# ---------------------------------------------------------------------------
# Output content (what is stored, edited by the teacher and exported)
# ---------------------------------------------------------------------------

class GlossaryEntry(_Model):
    term: str = Field(min_length=1, max_length=120)
    definition: str = Field(min_length=1, max_length=600)


class SummaryContent(_Model):
    overview: str = Field(min_length=1)
    key_points: List[str] = Field(default_factory=list)
    glossary: List[GlossaryEntry] = Field(default_factory=list)


LessonPhase = Literal["introduction", "concept_introduction", "guided_learning", "application", "closure"]

# Phases of drafts written before the lesson plan template was reworked.
_LEGACY_PHASES = {"warm_up": "introduction", "instruction": "concept_introduction",
                  "practice": "application", "assessment": "application"}


class LessonSection(_Model):
    phase: LessonPhase
    minutes: int = Field(ge=1, le=240)
    title: str = Field(min_length=1)
    objective: str = ""
    teacher_activity: str = ""
    student_activity: str = ""
    source_refs: List[str] = Field(default_factory=list)


class CurriculumAnalysis(_Model):
    alignment: str = ""
    competencies: str = ""
    learning_domain: str = ""
    interdisciplinary: str = ""


class LearnerAnalysis(_Model):
    prior_knowledge: str = ""
    readiness: str = ""
    needs: str = ""
    engagement: str = ""


class KeyConcept(_Model):
    topic: str = ""
    concepts: str = ""


class AssessmentPlan(_Model):
    formative: str = ""
    summative: str = ""
    criteria: str = ""


class HomeworkPlan(_Model):
    core_assignment: str = ""
    extension_activity: str = ""
    additional_resources: str = ""


class LessonPlanContent(_Model):
    title: str = Field(min_length=1)
    subject: str = ""
    grade: str = ""
    textbook: str = ""
    unit: str = ""
    duration_min: int = Field(ge=10, le=240)
    teaching_mode: str = ""
    prepared_by: str = ""
    curriculum: CurriculumAnalysis = Field(default_factory=CurriculumAnalysis)
    learner: LearnerAnalysis = Field(default_factory=LearnerAnalysis)
    objectives: List[str] = Field(default_factory=list)
    teaching_focus: str = ""
    teaching_challenges: str = ""
    key_concepts: List[KeyConcept] = Field(default_factory=list)
    resources: List[str] = Field(default_factory=list)
    sections: List[LessonSection] = Field(min_length=1)
    engagement_activities: List[str] = Field(default_factory=list)
    assessment: AssessmentPlan = Field(default_factory=AssessmentPlan)
    expected_outcomes: List[str] = Field(default_factory=list)
    homework: HomeworkPlan = Field(default_factory=HomeworkPlan)
    board_plan: List[str] = Field(default_factory=list)
    reflection: List[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _from_legacy(cls, data):
        """Read drafts saved before the template rework."""
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if isinstance(data.get("assessment"), str):
            data["assessment"] = {"formative": data["assessment"]}
        if "homework_idea" in data:
            data.setdefault("homework", {"core_assignment": data.pop("homework_idea")})
        if "materials" in data:
            data.setdefault("resources", data.pop("materials"))
        if isinstance(data.get("prerequisites"), list):
            data.setdefault("learner", {"prior_knowledge": "; ".join(map(str, data.pop("prerequisites")))})
        if isinstance(data.get("sections"), list):
            data["sections"] = [
                {**s, "phase": _LEGACY_PHASES.get(s.get("phase"), s.get("phase"))} if isinstance(s, dict) else s
                for s in data["sections"]
            ]
        return data


CONTENT_MODELS: Dict[str, type] = {
    "summary": SummaryContent,
    "lesson_plan": LessonPlanContent,
}


# ---------------------------------------------------------------------------
# Drafts and jobs
# ---------------------------------------------------------------------------

DraftStatus = Literal["generating", "draft", "edited", "failed", "stale"]


class DraftMeta(_Model):
    kind: OutputKind
    status: DraftStatus = "draft"
    revision: int = 1
    updated_at: str = ""
    error_code: Optional[str] = None
    error_detail: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)


JobStatus = Literal["queued", "running", "completed", "partial", "failed", "cancelled", "interrupted"]
StepStatus = Literal["pending", "running", "done", "failed", "skipped", "cancelled"]

TERMINAL_JOB_STATES = ("completed", "partial", "failed", "cancelled", "interrupted")


class JobStep(_Model):
    id: str                       # "ingest", "topics", or an OutputKind
    status: StepStatus = "pending"
    detail: Optional[str] = None
    stage: Optional[str] = None          # sub-stage of a running step, e.g. "analyse" while finding topics
    stage_detail: Optional[str] = None   # e.g. "2/5" parts
    error_code: Optional[str] = None
    started_at: Optional[str] = None
    ended_at: Optional[str] = None


class Job(_Model):
    job_id: str
    status: JobStatus = "queued"
    source: dict
    outputs: List[OutputKind]
    options: GenOptions = Field(default_factory=GenOptions)
    instructions: Optional[str] = None
    rebuild_outline: bool = False
    steps: List[JobStep] = Field(default_factory=list)
    created_at: str = ""
    finished_at: Optional[str] = None
    error: Optional[str] = None
    course_id: Optional[str] = None
    results: Dict[str, dict] = Field(default_factory=dict)   # only for text / session sources
