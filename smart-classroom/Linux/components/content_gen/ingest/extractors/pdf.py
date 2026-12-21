# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Callable, Optional

from ...errors import IngestError
from ...limits import Settings
from ...models import Section
from ..sanitize import clean_text, split_long
from .text import Extracted

logger = logging.getLogger(__name__)

# A page with fewer characters than this is treated as image-only.
_MIN_PAGE_CHARS = 20
_OCR_DPI = 200


def extract_pdf(
    path: Path,
    *,
    settings: Settings,
    ocr_fn: Optional[Callable[[Path], str]] = None,
    **_,
) -> Extracted:
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz  # PyMuPDF before 1.24.3

    try:
        doc = fitz.open(str(path))
    except Exception:
        raise IngestError("corrupt_file", "The PDF is damaged or unreadable.")

    with doc:
        if doc.is_encrypted or doc.needs_pass:
            raise IngestError("encrypted_pdf", "Password-protected PDFs are not supported.")
        if doc.page_count > settings.limits.max_pages:
            raise IngestError(
                "too_many_pages",
                f"The PDF has {doc.page_count} pages; the limit is {settings.limits.max_pages}.",
            )

        result = Extracted(pages=doc.page_count)
        skipped = ocred = 0
        for number, page in enumerate(doc, start=1):
            text = clean_text(page.get_text("text", sort=True))
            if len(text) < _MIN_PAGE_CHARS and ocr_fn is not None:
                text = _ocr_page(page, ocr_fn) or text
                ocred += 1 if len(text) >= _MIN_PAGE_CHARS else 0
            if len(text) < _MIN_PAGE_CHARS:
                if not text:
                    skipped += 1
                    continue
            for piece in split_long(text):
                result.sections.append(Section(ref=f"p{number}", text=piece))

    if skipped:
        result.warnings.append(
            f"{skipped} page(s) have no extractable text and were skipped"
            + ("" if ocr_fn else " (scanned pages need OCR, which is not available)")
        )
    if ocred:
        result.warnings.append(f"{ocred} scanned page(s) were read with OCR")
    if not result.sections:
        raise IngestError("empty_file", "No text could be extracted from the PDF.")
    return result


def _ocr_page(page, ocr_fn: Callable[[Path], str]) -> str:
    try:
        with tempfile.TemporaryDirectory(prefix="cp_ocr_") as tmp:
            image = Path(tmp) / "page.png"
            page.get_pixmap(dpi=_OCR_DPI).save(str(image))
            return clean_text(ocr_fn(image) or "")
    except Exception:
        logger.warning("OCR failed for a PDF page", exc_info=True)
        return ""
