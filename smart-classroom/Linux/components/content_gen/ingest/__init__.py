# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Teacher material -> `Material` with referenced text sections."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterable, List, Optional, Tuple

from ..errors import IngestError
from ..limits import SUPPORTED_EXTENSIONS, Settings
from ..models import Material, MaterialStats
from .extractors.docx import extract_docx
from .extractors.pdf import extract_pdf
from .extractors.pptx import extract_pptx
from .extractors.text import extract_text_file
from .sanitize import display_name

_EXTRACTORS = {
    "text": extract_text_file,
    "pdf": extract_pdf,
    "pptx": extract_pptx,
    "docx": extract_docx,
}

_ZIP_MAGIC = b"PK\x03\x04"


def estimate_tokens(text: str) -> int:
    try:
        from utils.text_chunker import estimate_tokens as _estimate
    except Exception:
        return len(text) // 4 + 1
    return _estimate(text)


def classify(filename: str) -> Tuple[str, str]:
    """`(extension, kind)` for an upload name, or an `unsupported_type` error."""
    ext = Path(display_name(filename)).suffix.lower()
    kind = SUPPORTED_EXTENSIONS.get(ext)
    if kind is None:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise IngestError(
            "unsupported_type",
            f"{ext or 'This file type'} is not supported. Supported types: {supported}.",
            status=415,
        )
    return ext, kind


def _check_signature(path: Path, kind: str) -> None:
    with open(path, "rb") as f:
        head = f.read(8)
    if kind == "pdf" and not head.startswith(b"%PDF"):
        raise IngestError("corrupt_file", "The file is not a PDF.", status=415)
    if kind in ("pptx", "docx") and not head.startswith(_ZIP_MAGIC):
        raise IngestError("corrupt_file", "The file is not a valid Office document.", status=415)


def ingest_file(
    path: Path,
    original_name: str,
    material_id: str,
    settings: Settings,
    ocr_fn: Optional[Callable[[Path], str]] = None,
) -> Material:
    """Validate and extract one stored file. Raises `IngestError`."""
    _, kind = classify(original_name)
    size = path.stat().st_size
    if size == 0:
        raise IngestError("empty_file", "The file is empty.")
    if size > settings.limits.max_file_bytes:
        raise IngestError(
            "file_too_large",
            f"The file is larger than {settings.limits.max_file_mb} MB.",
            status=413,
        )
    _check_signature(path, kind)

    extracted = _EXTRACTORS[kind](path, settings=settings, ocr_fn=ocr_fn if settings.ocr_enabled else None)
    chars = sum(len(s.text) for s in extracted.sections)
    if chars > settings.limits.max_chars:
        raise IngestError(
            "too_much_text",
            f"The file holds {chars:,} characters; the limit is {settings.limits.max_chars:,}.",
        )
    return Material(
        material_id=material_id,
        filename=display_name(original_name),
        kind=kind,
        sections=extracted.sections,
        stats=MaterialStats(
            pages=extracted.pages,
            slides=extracted.slides,
            chars=chars,
            est_tokens=sum(estimate_tokens(s.text) for s in extracted.sections),
        ),
        warnings=extracted.warnings,
    )


def ingest_text(text: str, name: str, material_id: str, settings: Settings) -> Material:
    """Pasted text as a material."""
    from .extractors.text import sections_from_text

    sections = sections_from_text(text)
    if not sections:
        raise IngestError("empty_file", "The pasted text is empty.")
    chars = sum(len(s.text) for s in sections)
    if chars > settings.limits.max_chars:
        raise IngestError(
            "too_much_text",
            f"The text holds {chars:,} characters; the limit is {settings.limits.max_chars:,}.",
        )
    return Material(
        material_id=material_id,
        filename=display_name(name or "pasted-text.txt"),
        kind="text",
        sections=sections,
        stats=MaterialStats(chars=chars, est_tokens=sum(estimate_tokens(s.text) for s in sections)),
    )


def check_course_totals(materials: Iterable[Material], settings: Settings, *, total_bytes: int = 0) -> None:
    """Enforce the per-course limits over every material the course would hold."""
    items: List[Material] = list(materials)
    limits = settings.limits
    if len(items) > limits.max_files:
        raise IngestError("too_many_files", f"A course holds at most {limits.max_files} files.")
    if total_bytes > limits.max_total_bytes:
        raise IngestError("course_too_large", f"A course holds at most {limits.max_total_mb} MB of files.", status=413)
    pages = sum((m.stats.pages or 0) + (m.stats.slides or 0) for m in items)
    if pages > limits.max_pages:
        raise IngestError("too_many_pages", f"A course holds at most {limits.max_pages} pages and slides.")
    chars = sum(m.stats.chars for m in items)
    if chars > limits.max_chars:
        raise IngestError("too_much_text", f"A course holds at most {limits.max_chars:,} characters of text.")
