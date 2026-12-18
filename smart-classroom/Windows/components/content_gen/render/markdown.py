# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Text forms of the drafts: the Markdown preview and the shared labels."""

from __future__ import annotations

from typing import Dict, List, Optional

DRAFT_NOTICE = {
    "en": "AI draft - review before use",
    "zh": "AI 草稿 - 使用前请审阅",
}

LABELS = {
    "en": {
        "overview": "Overview", "key_points": "Key points", "glossary": "Glossary",
        "minutes": "min", "source": "Source", "duration": "Duration",
        "prepared_by": "Prepared by", "field": "Field", "details": "Details",
        "title": "Lesson Title", "subject": "Subject", "grade": "Grade / Class",
        "textbook": "Textbook / Reference", "unit": "Unit / Chapter", "teaching_mode": "Teaching Mode",
        "h_info": "Lesson Information", "h_curriculum": "Curriculum Standards Analysis",
        "h_learner": "Learner Analysis", "h_objectives": "Learning Objectives",
        "h_concepts": "Key Concepts and Topics", "h_resources": "Teaching and Learning Resources",
        "h_delivery": "Lesson Delivery / Learning Sequence", "h_engagement": "Student Engagement Activities",
        "h_assessment": "Assessment and Evaluation", "h_outcomes": "Expected Learning Outcomes",
        "h_homework": "Homework and Further Learning", "h_board": "Board Plan / Classroom Presentation Plan",
        "h_reflection": "Teacher Reflection (Post-Lesson)",
        "alignment": "Curriculum Alignment", "competencies": "Subject Competencies",
        "learning_domain": "Learning Domain", "interdisciplinary": "Interdisciplinary Connections",
        "prior_knowledge": "Prior Knowledge", "readiness": "Learning Readiness",
        "needs": "Learning Needs", "engagement": "Engagement Considerations",
        "objectives_intro": "By the end of the lesson, students will be able to:",
        "teaching_focus": "Teaching Focus", "teaching_challenges": "Teaching Challenges",
        "topic": "Topic", "concepts": "Subtopics / Concepts",
        "formative": "Formative Assessment", "summative": "Summative Assessment",
        "criteria": "Assessment Criteria",
        "core_assignment": "Core Assignment", "extension_activity": "Extension Activity",
        "additional_resources": "Additional Resources",
        "outcomes_intro": "Students are expected to demonstrate:",
        "phase_n": "Phase {n}", "focus": "Focus", "objective": "Teaching objective",
        "teacher": "Teacher's instructions / questions", "students": "Expected student responses",
        "phase": {"introduction": "Introduction and Context Setting",
                  "concept_introduction": "Concept Introduction and Explanation",
                  "guided_learning": "Guided Learning and Exploration",
                  "application": "Application and Collaborative Activities",
                  "closure": "Recap and Lesson Closure"},
    },
    "zh": {
        "overview": "概述", "key_points": "要点", "glossary": "术语表",
        "minutes": "分钟", "source": "来源", "duration": "时长",
        "prepared_by": "编写人", "field": "项目", "details": "内容",
        "title": "课题", "subject": "学科", "grade": "年级 / 班级",
        "textbook": "教材 / 参考资料", "unit": "单元 / 章节", "teaching_mode": "教学方式",
        "h_info": "课程信息", "h_curriculum": "课程标准分析",
        "h_learner": "学情分析", "h_objectives": "学习目标",
        "h_concepts": "核心概念与主题", "h_resources": "教学资源",
        "h_delivery": "教学过程 / 学习流程", "h_engagement": "学生参与活动",
        "h_assessment": "评估与评价", "h_outcomes": "预期学习成果",
        "h_homework": "课后作业与拓展学习", "h_board": "板书 / 课堂展示计划",
        "h_reflection": "教师反思（课后）",
        "alignment": "课程标准对接", "competencies": "学科能力",
        "learning_domain": "学习领域", "interdisciplinary": "跨学科联系",
        "prior_knowledge": "已有知识", "readiness": "学习准备程度",
        "needs": "学习需求", "engagement": "参与度考虑",
        "objectives_intro": "课程结束时，学生能够：",
        "teaching_focus": "教学重点", "teaching_challenges": "教学难点",
        "topic": "主题", "concepts": "子主题 / 概念",
        "formative": "形成性评估", "summative": "总结性评估",
        "criteria": "评估标准",
        "core_assignment": "基础作业", "extension_activity": "拓展活动",
        "additional_resources": "附加资源",
        "outcomes_intro": "学生应能够展现：",
        "phase_n": "第 {n} 阶段", "focus": "环节", "objective": "教学目标",
        "teacher": "教师指令 / 提问", "students": "学生预期回应",
        "phase": {"introduction": "导入与情境创设",
                  "concept_introduction": "概念引入与讲解",
                  "guided_learning": "引导学习与探究",
                  "application": "应用与合作活动",
                  "closure": "回顾与课堂小结"},
    },
}


def labels(language: str) -> dict:
    return LABELS.get(language, LABELS["en"])


def notice(language: str) -> str:
    return DRAFT_NOTICE.get(language, DRAFT_NOTICE["en"])


def sources_text(refs: List[str], source_labels: Optional[Dict[str, str]]) -> str:
    if not refs:
        return ""
    names = [(source_labels or {}).get(r, r) for r in refs]
    return "; ".join(names)


# A lesson plan is described once as blocks; the Markdown and Word writers each draw them.
#   ("h1" | "h2" | "h3" | "para", text)      ("field", label, text)
#   ("list" | "numbered", [(label, text), ...])  ("table", header_row, rows)
Block = tuple


def lesson_blocks(content: dict, language: str = "en",
                  source_labels: Optional[Dict[str, str]] = None) -> List[Block]:
    L = labels(language)
    blocks: List[Block] = []
    c = content

    def pairs(obj: dict, keys) -> list:
        return [(L[k], obj.get(k, "")) for k in keys if obj.get(k)]

    def part(heading: str, *body: Block) -> None:
        body = tuple(b for b in body if b)
        if body:
            number = sum(1 for b in blocks if b[0] == "h2") + 1
            blocks.append(("h2", f"{number}. {heading}"))
            blocks.extend(body)

    def bullets(items) -> Optional[Block]:
        items = [("", str(i)) for i in items or [] if str(i).strip()]
        return ("list", items) if items else None

    def fields(items: list) -> Optional[Block]:
        return ("list", items) if items else None

    blocks.append(("h1", c.get("title", "")))
    line = " · ".join(v for v in (c.get("subject"), c.get("grade"), c.get("unit")) if v)
    if line:
        blocks.append(("para", line))
    if c.get("prepared_by"):
        blocks.append(("field", L["prepared_by"], c["prepared_by"]))

    info = [(L[k], c[k]) for k in ("title", "subject", "grade", "textbook", "unit") if c.get(k)]
    info.append((L["duration"], f"{c.get('duration_min')} {L['minutes']}"))
    if c.get("teaching_mode"):
        info.append((L["teaching_mode"], c["teaching_mode"]))
    part(L["h_info"], ("table", [L["field"], L["details"]], [list(r) for r in info]))

    part(L["h_curriculum"], fields(pairs(c.get("curriculum") or {},
                                         ("alignment", "competencies", "learning_domain", "interdisciplinary"))))
    part(L["h_learner"], fields(pairs(c.get("learner") or {},
                                      ("prior_knowledge", "readiness", "needs", "engagement"))))

    objectives = [("", o) for o in c.get("objectives") or []]
    part(L["h_objectives"],
         ("para", L["objectives_intro"]) if objectives else None,
         ("numbered", objectives) if objectives else None,
         *[("field", L[k], c[k]) for k in ("teaching_focus", "teaching_challenges") if c.get(k)])

    concepts = [[k.get("topic", ""), k.get("concepts", "")] for k in c.get("key_concepts") or []]
    part(L["h_concepts"], ("table", [L["topic"], L["concepts"]], concepts) if concepts else None)
    part(L["h_resources"], bullets(c.get("resources")))

    delivery: List[Block] = []
    for number, s in enumerate(c.get("sections") or [], start=1):
        name = L["phase"].get(s.get("phase"), s.get("phase", ""))
        delivery.append(("h3", f"{L['phase_n'].format(n=number)}: {name}"))
        items = pairs({"focus": s.get("title"), "objective": s.get("objective"),
                       "teacher": s.get("teacher_activity"), "students": s.get("student_activity")},
                      ("focus", "objective", "teacher", "students"))
        items.append((L["duration"], f"{s.get('minutes')} {L['minutes']}"))
        src = sources_text(s.get("source_refs", []), source_labels)
        if src:
            items.append((L["source"], src))
        delivery.append(("list", items))
    part(L["h_delivery"], *delivery)

    part(L["h_engagement"], bullets(c.get("engagement_activities")))
    part(L["h_assessment"], fields(pairs(c.get("assessment") or {}, ("formative", "summative", "criteria"))))
    outcomes = bullets(c.get("expected_outcomes"))
    part(L["h_outcomes"], ("para", L["outcomes_intro"]) if outcomes else None, outcomes)
    part(L["h_homework"], fields(pairs(c.get("homework") or {},
                                       ("core_assignment", "extension_activity", "additional_resources"))))
    part(L["h_board"], bullets(c.get("board_plan")))
    part(L["h_reflection"], bullets(c.get("reflection")))
    return blocks


def _cell(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _blocks_markdown(blocks: List[Block]) -> List[str]:
    out: List[str] = []
    for block in blocks:
        kind = block[0]
        if kind in ("h1", "h2", "h3"):
            out += [f"{'#' * int(kind[1])} {block[1]}", ""]
        elif kind == "para":
            out += [block[1], ""]
        elif kind == "field":
            out += [f"**{block[1]}:** {block[2]}", ""]
        elif kind == "list":
            out += [f"- **{label}:** {text}" if label else f"- {text}" for label, text in block[1]] + [""]
        elif kind == "numbered":
            out += [f"{i}. {text}" for i, (_, text) in enumerate(block[1], start=1)] + [""]
        elif kind == "table":
            header, rows = block[1], block[2]
            out += ["| " + " | ".join(_cell(h) for h in header) + " |", "|" + " --- |" * len(header)]
            out += ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows] + [""]
    return out


def to_markdown(kind: str, content: dict, *, language: str = "en",
                source_labels: Optional[Dict[str, str]] = None) -> str:
    L = labels(language)
    out: List[str] = []

    if kind == "summary":
        out += [f"## {L['overview']}", content.get("overview", ""), ""]
        if content.get("key_points"):
            out += [f"## {L['key_points']}"] + [f"- {p}" for p in content["key_points"]] + [""]
        if content.get("glossary"):
            out += [f"## {L['glossary']}"] + [f"- **{g['term']}**: {g['definition']}" for g in content["glossary"]]

    elif kind == "lesson_plan":
        out += _blocks_markdown(lesson_blocks(content, language, source_labels))

    return "\n".join(out).strip() + "\n"
