# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Office documents for pack exporters (contracts §5.1 ``outputs``).

The core ships the Word writer so that a pack exporting docx needs no dependency of its own: packs
share the backend's environment and its pinned requirements.txt.
"""

from __future__ import annotations

import io

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
EAST_ASIAN_FONT = "Microsoft YaHei"


class DocxWriter:
    """A Word document built from headings, paragraphs and list items.

    ``locale`` zh-*: East Asian text gets its own font name, or Word falls back to a Latin face.
    """

    def __init__(self, locale: str = "en-US") -> None:
        import docx
        from docx.shared import Pt

        self._doc = docx.Document()
        normal = self._doc.styles["Normal"]
        normal.font.size = Pt(11)
        if locale.lower().startswith("zh"):
            normal.font.name = normal.font.name or "Calibri"
            normal.element.rPr.rFonts.set(f"{_W_NS}eastAsia", EAST_ASIAN_FONT)

    def heading(self, text: str, level: int = 1) -> None:
        """``level`` 0 is the document title, 1-3 section headings."""
        self._doc.add_heading(text, level=max(0, min(level, 3)))

    def paragraph(self, text: str = "", *, lead: str | None = None, italic: bool = False, indent: bool = False) -> None:
        """A paragraph; ``lead`` is printed bold before the text, e.g. a question number."""
        p = self._doc.add_paragraph()
        if lead:
            p.add_run(lead).bold = True
            if text:
                p.add_run(" ")
        if text:
            p.add_run(text).italic = italic
        if indent:
            from docx.shared import Cm
            p.paragraph_format.left_indent = Cm(0.75)

    def bullet(self, text: str) -> None:
        self._doc.add_paragraph(text, style="List Bullet")

    def to_bytes(self) -> bytes:
        buf = io.BytesIO()
        self._doc.save(buf)
        return buf.getvalue()
