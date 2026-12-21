# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from pathlib import Path

from ...errors import IngestError
from ...limits import Settings
from ...models import Section
from ..sanitize import check_archive, clean_text, split_long
from .text import Extracted


def _shape_lines(shape, lines: list) -> None:
    if getattr(shape, "shape_type", None) == 6 and hasattr(shape, "shapes"):   # group
        for child in shape.shapes:
            _shape_lines(child, lines)
        return
    if getattr(shape, "has_table", False) and shape.has_table:
        for row in shape.table.rows:
            cells = [clean_text(cell.text) for cell in row.cells]
            if any(cells):
                lines.append(" | ".join(cells))
        return
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        for paragraph in shape.text_frame.paragraphs:
            text = clean_text("".join(run.text for run in paragraph.runs) or paragraph.text)
            if text:
                lines.append(text)


def extract_pptx(path: Path, *, settings: Settings, **_) -> Extracted:
    check_archive(path)
    from pptx import Presentation

    try:
        deck = Presentation(str(path))
    except Exception:
        raise IngestError("corrupt_file", "The presentation is damaged or unreadable.")

    slides = list(deck.slides)
    if len(slides) > settings.limits.max_pages:
        raise IngestError(
            "too_many_pages",
            f"The presentation has {len(slides)} slides; the limit is {settings.limits.max_pages}.",
        )

    result = Extracted(slides=len(slides))
    image_only = 0
    for number, slide in enumerate(slides, start=1):
        lines: list = []
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None and slide.shapes.title.has_text_frame else ""
        for shape in slide.shapes:
            _shape_lines(shape, lines)
        if title and lines and lines[0] != clean_text(title):
            lines.insert(0, clean_text(title))
        notes = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            notes = clean_text(slide.notes_slide.notes_text_frame.text)
        if not lines and not notes:
            image_only += 1
            continue
        body = "\n".join(lines)
        if notes:
            body = f"{body}\n\n[Speaker notes] {notes}" if body else f"[Speaker notes] {notes}"
        for piece in split_long(body):
            result.sections.append(Section(ref=f"s{number}", text=piece))

    if image_only:
        result.warnings.append(f"{image_only} slide(s) contain only images or are empty and were skipped")
    if not result.sections:
        raise IngestError("empty_file", "No text could be extracted from the presentation.")
    return result
