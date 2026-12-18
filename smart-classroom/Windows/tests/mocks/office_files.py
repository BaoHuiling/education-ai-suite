# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Builders for small office/PDF files used by the content-generation tests."""

from __future__ import annotations

from pathlib import Path


def make_pptx(path: Path, slides, *, notes=None, image_only=0) -> Path:
    from pptx import Presentation

    prs = Presentation()
    for index, (title, bullets) in enumerate(slides):
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = title
        slide.placeholders[1].text = "\n".join(bullets)
        if notes and index in notes:
            slide.notes_slide.notes_text_frame.text = notes[index]
    for _ in range(image_only):
        prs.slides.add_slide(prs.slide_layouts[6])
    prs.save(str(path))
    return path


def make_pdf(path: Path, pages, *, empty_pages=0, password=None) -> Path:
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz

    doc = fitz.open()
    for text in pages:
        doc.new_page().insert_text((72, 72), text)
    for _ in range(empty_pages):
        doc.new_page()
    if password:
        doc.save(str(path), encryption=fitz.PDF_ENCRYPT_AES_256, owner_pw=password, user_pw=password)
    else:
        doc.save(str(path))
    doc.close()
    return path


def make_docx(path: Path, paragraphs, headings=()) -> Path:
    import docx

    document = docx.Document()
    for text in headings:
        document.add_heading(text, level=1)
    for text in paragraphs:
        document.add_paragraph(text)
    document.save(str(path))
    return path
