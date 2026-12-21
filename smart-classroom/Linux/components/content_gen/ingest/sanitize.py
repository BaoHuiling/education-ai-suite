# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Cleaning of extracted text, display names and archive containers."""

from __future__ import annotations

import re
import unicodedata
import zipfile
from pathlib import Path
from typing import List

from ..errors import IngestError
from ..limits import MAX_ARCHIVE_UNCOMPRESSED_BYTES

# Control characters other than tab/newline, plus zero-width and bidi override marks.
_STRIP_RE = re.compile(
    "[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f\\x7f\\u200b-\\u200f\\u202a-\\u202e\\u2060-\\u206f\\ufeff]"
)
_BLANKS_RE = re.compile(r"\n{3,}")
_SPACES_RE = re.compile(r"[ \t\u00a0]+")

#: Longest section handed on; longer text is split at paragraph or line breaks.
MAX_SECTION_CHARS = 3000


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _STRIP_RE.sub("", text)
    lines = [_SPACES_RE.sub(" ", line).strip() for line in text.split("\n")]
    return _BLANKS_RE.sub("\n\n", "\n".join(lines)).strip()


def display_name(name: str) -> str:
    """The base name only, with control characters removed, for display and exports."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = _STRIP_RE.sub("", base).strip()
    return (base or "untitled")[:120]


def slugify(text: str, default: str = "course") -> str:
    slug = re.sub(r"[^\w]+", "-", unicodedata.normalize("NFKC", text or ""), flags=re.UNICODE).strip("-_")
    return (slug or default)[:60]


def split_long(text: str, max_chars: int = MAX_SECTION_CHARS) -> List[str]:
    """Split `text` into pieces of at most `max_chars`, preferring paragraph breaks."""
    if len(text) <= max_chars:
        return [text]
    pieces: List[str] = []
    current = ""
    for paragraph in re.split(r"\n{2,}", text):
        while len(paragraph) > max_chars:
            cut = paragraph.rfind("\n", 0, max_chars)
            if cut < max_chars // 2:
                cut = paragraph.rfind(" ", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            head, paragraph = paragraph[:cut].strip(), paragraph[cut:].strip()
            if current:
                pieces.append(current)
                current = ""
            if head:
                pieces.append(head)
        if not paragraph:
            continue
        if current and len(current) + len(paragraph) + 2 > max_chars:
            pieces.append(current)
            current = ""
        current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        pieces.append(current)
    return pieces


def check_archive(path: Path, limit: int = MAX_ARCHIVE_UNCOMPRESSED_BYTES) -> None:
    """Reject a pptx/docx container that is corrupt or expands past `limit`."""
    try:
        with zipfile.ZipFile(path) as archive:
            total = 0
            for info in archive.infolist():
                total += info.file_size
                if total > limit:
                    raise IngestError("unsafe_archive", "The file expands to an unsafe size.")
    except zipfile.BadZipFile:
        raise IngestError("corrupt_file", "The file is damaged or is not a valid Office document.")
