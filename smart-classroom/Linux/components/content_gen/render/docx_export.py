# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Word export for the summary and the lesson plan."""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional

from .markdown import labels, lesson_blocks, notice


def export_docx(kind: str, content: dict, path: Path, *, language: str = "en",
                source_labels: Optional[Dict[str, str]] = None) -> Path:
    import docx
    from docx.shared import Pt, RGBColor

    L = labels(language)
    doc = docx.Document()
    normal = doc.styles["Normal"]
    normal.font.size = Pt(11)
    if language == "zh":
        # East Asian text needs its own font name or Word falls back to a Latin face.
        normal.font.name = normal.font.name or "Calibri"
        normal.element.rPr.rFonts.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}eastAsia",
                                      "Microsoft YaHei")

    banner = doc.add_paragraph()
    run = banner.add_run(notice(language))
    run.italic = True
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

    def bullets(items) -> None:
        for item in items:
            doc.add_paragraph(str(item), style="List Bullet")

    if kind == "summary":
        doc.add_heading(L["overview"], level=1)
        doc.add_paragraph(content.get("overview", ""))
        if content.get("key_points"):
            doc.add_heading(L["key_points"], level=1)
            bullets(content["key_points"])
        if content.get("glossary"):
            doc.add_heading(L["glossary"], level=1)
            for g in content["glossary"]:
                p = doc.add_paragraph()
                p.add_run(g["term"]).bold = True
                p.add_run(f": {g['definition']}")

    elif kind == "lesson_plan":
        for block in lesson_blocks(content, language, source_labels):
            tag = block[0]
            if tag == "h1":
                doc.add_heading(block[1], level=0)
            elif tag in ("h2", "h3"):
                doc.add_heading(block[1], level=int(tag[1]) - 1)
            elif tag == "para":
                doc.add_paragraph(block[1])
            elif tag == "field":
                p = doc.add_paragraph()
                p.add_run(f"{block[1]}: ").bold = True
                p.add_run(block[2])
            elif tag in ("list", "numbered"):
                style = "List Bullet" if tag == "list" else "List Number"
                for label, text in block[1]:
                    p = doc.add_paragraph(style=style)
                    if label:
                        p.add_run(f"{label}: ").bold = True
                    p.add_run(text)
            elif tag == "table":
                table = doc.add_table(rows=1, cols=len(block[1]))
                table.style = "Light Grid Accent 1"
                for cell, text in zip(table.rows[0].cells, block[1]):
                    cell.text = text
                for row in block[2]:
                    for cell, text in zip(table.add_row().cells, row):
                        cell.text = str(text)
    else:
        raise ValueError(f"no Word export for {kind!r}")

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path
