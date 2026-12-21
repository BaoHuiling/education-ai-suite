# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

from pathlib import Path
from typing import List

from ...errors import IngestError
from ...models import Section
from ..sanitize import check_archive, clean_text, split_long
from .text import Extracted


def extract_docx(path: Path, **_) -> Extracted:
    check_archive(path)
    import docx

    try:
        document = docx.Document(str(path))
    except Exception:
        raise IngestError("corrupt_file", "The document is damaged or unreadable.")

    blocks: List[str] = []
    current: List[str] = []

    def flush() -> None:
        if current:
            blocks.append("\n".join(current))
            current.clear()

    for paragraph in document.paragraphs:
        text = clean_text(paragraph.text)
        if not text:
            continue
        style = (paragraph.style.name or "") if paragraph.style is not None else ""
        if style.lower().startswith("heading") or style.lower() == "title":
            flush()
        current.append(text)
        if sum(len(line) for line in current) > 1500:
            flush()
    for table in document.tables:
        flush()
        for row in table.rows:
            cells = [clean_text(cell.text) for cell in row.cells]
            if any(cells):
                current.append(" | ".join(cells))
    flush()

    result = Extracted()
    for block in blocks:
        for piece in split_long(block):
            result.sections.append(Section(ref=f"para-{len(result.sections) + 1}", text=piece))
    if not result.sections:
        raise IngestError("empty_file", "The document contains no text.")
    return result
