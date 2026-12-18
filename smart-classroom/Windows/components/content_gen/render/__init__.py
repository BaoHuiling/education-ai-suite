# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Export of a draft to one of the documented formats."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Optional

from ..errors import ContentGenError
from ..ingest.sanitize import slugify
from .docx_export import export_docx
from .markdown import to_markdown

#: Formats each output type can be exported to; the first is the primary one.
EXPORT_FORMATS: Dict[str, tuple] = {
    "summary": ("docx", "md", "pdf"),
    "lesson_plan": ("docx", "md", "pdf"),
}

MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "md": "text/markdown; charset=utf-8",
    "pdf": "application/pdf",
}

_PDF_TIMEOUT_S = 120


def _find_soffice() -> Optional[str]:
    """`soffice` from PATH, else the default Windows install folders (the installer does not add it to PATH)."""
    found = shutil.which("soffice")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if base:
            candidate = Path(base) / "LibreOffice" / "program" / "soffice.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def _export_pdf(kind: str, content: dict, target: Path, *, language: str,
                source_labels: Optional[Dict[str, str]]) -> Path:
    """PDF made by converting the Word export with LibreOffice, which must be on PATH."""
    soffice = _find_soffice()
    if not soffice:
        raise ContentGenError(
            "pdf_unavailable",
            "PDF export needs LibreOffice. Install it and add 'soffice' to PATH, or export as Word or Markdown.",
            501,
        )
    with tempfile.TemporaryDirectory(prefix="cp_pdf_") as tmp:
        docx_path = export_docx(kind, content, Path(tmp) / target.with_suffix(".docx").name,
                                language=language, source_labels=source_labels)
        try:
            subprocess.run(
                [soffice, "--headless", "--norestore", "--nolockcheck", "--convert-to", "pdf",
                 "--outdir", tmp, str(docx_path)],
                check=True, capture_output=True, timeout=_PDF_TIMEOUT_S,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise ContentGenError("pdf_failed", "The PDF could not be created.", 500) from exc
        produced = docx_path.with_suffix(".pdf")
        if not produced.exists():
            raise ContentGenError("pdf_failed", "The PDF could not be created.", 500)
        shutil.move(str(produced), target)
    return target


def export_file(kind: str, content: dict, fmt: str, directory: Path, *, course_title: str = "",
                language: str = "en", source_labels: Optional[Dict[str, str]] = None) -> Path:
    """Write the draft to `directory` under a generated file name and return its path."""
    if fmt not in EXPORT_FORMATS.get(kind, ()):
        allowed = ", ".join(EXPORT_FORMATS.get(kind, ()))
        raise ContentGenError("bad_format", f"{kind} can be exported as: {allowed}.")
    target = directory / f"{slugify(course_title or kind)}_{kind}.{fmt}"
    directory.mkdir(parents=True, exist_ok=True)

    if fmt == "docx":
        return export_docx(kind, content, target, language=language, source_labels=source_labels)
    if fmt == "md":
        target.write_text(to_markdown(kind, content, language=language, source_labels=source_labels),
                          encoding="utf-8")
        return target
    return _export_pdf(kind, content, target, language=language, source_labels=source_labels)
