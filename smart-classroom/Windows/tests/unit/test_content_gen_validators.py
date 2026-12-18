import pytest

from components.content_gen import validators as v


@pytest.mark.parametrize("minutes,total", [([10, 10, 10, 10], 45), ([5, 30, 5], 45), ([1, 1, 1], 45), ([50, 50], 20)])
def test_rescale_minutes_sums_to_total(minutes, total):
    scaled = v.rescale_minutes(minutes, total)
    assert sum(scaled) == total and all(m >= 1 for m in scaled)


def _plan(phases):
    return {"title": "L", "objectives": ["a", "b"], "assessment": {"formative": "x"}, "homework": {"core_assignment": "y"},
            "sections": [{"phase": p, "minutes": 7, "title": "T", "teacher_activity": "a", "student_activity": "b",
                          "source_refs": ["m1:p1", "m9:p9"]} for p in phases]}


def test_lesson_plan_refs_are_filtered_and_minutes_fixed():
    plan, warnings = v.build_lesson_plan(_plan(["concept_introduction", "application"]), duration=30, valid_refs={"m1:p1"})
    assert sum(s.minutes for s in plan.sections) == 30 and plan.duration_min == 30
    assert plan.sections[0].source_refs == ["m1:p1"]
    assert len(warnings) == 2          # no introduction, no closure


def test_well_formed_lesson_plan_has_no_warnings():
    plan, warnings = v.build_lesson_plan(_plan(["introduction", "concept_introduction", "closure"]), duration=45,
                                         valid_refs=set())
    assert warnings == []
    assert len(plan.reflection) == 4


def test_reflection_questions_follow_the_language():
    plan, _ = v.build_lesson_plan(_plan(["introduction", "closure"]), duration=45, valid_refs=set(), language="zh")
    assert plan.reflection == list(v.REFLECTION_PROMPTS["zh"])


def test_legacy_lesson_plan_is_read_in_the_new_shape():
    from components.content_gen.models import LessonPlanContent

    old = {"title": "L", "duration_min": 45, "objectives": ["o"], "prerequisites": ["p", "q"], "materials": ["board"],
           "sections": [{"phase": "warm_up", "minutes": 45, "title": "S"}], "assessment": "a", "homework_idea": "h"}
    plan = LessonPlanContent.model_validate(old)
    assert plan.sections[0].phase == "introduction" and plan.resources == ["board"]
    assert plan.assessment.formative == "a" and plan.homework.core_assignment == "h"
    assert plan.learner.prior_knowledge == "p; q"


def test_lesson_plan_needs_sections():
    with pytest.raises(ValueError):
        v.build_lesson_plan({"title": "L", "sections": []}, duration=45, valid_refs=set())


def test_summary_glossary_deduplicated():
    summary = v.build_summary({"overview": "o", "key_points": ["a"], "glossary": [
        {"term": "Cell", "definition": "x"}, {"term": "cell", "definition": "y"}]})
    assert len(summary.glossary) == 1


def test_similar_texts_are_deduplicated():
    items = ["What is photosynthesis?", "what is photosynthesis", "Name the gas plants release."]
    kept, dropped = v.dedupe_by(items, lambda s: s)
    assert kept == [items[0], items[2]] and dropped == 1


def test_a_longer_text_is_not_a_duplicate_of_a_shorter_one():
    assert not v.similar("What is photosynthesis?", "What is photosynthesis and where does it occur in a leaf?")
