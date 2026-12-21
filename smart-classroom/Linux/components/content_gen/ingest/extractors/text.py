# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from ...errors import IngestError
from ...models import Section
from ..sanitize import clean_text, split_long

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")


@dataclass
class Extracted:
    sections: List[Section] = field(default_factory=list)
    pages: int | None = None
    slides: int | None = None
    warnings: List[str] = field(default_factory=list)


def decode_bytes(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    try:
        text = data.decode("gb18030")
        if _CJK_RE.search(text):
            return text
    except UnicodeDecodeError:
        pass
    return data.decode("cp1252", errors="replace")


def sections_from_text(text: str, prefix: str = "para") -> List[Section]:
    """Group paragraphs into sections; a markdown heading starts a new one."""
    blocks: List[str] = []
    current: List[str] = []
    size = 0
    for paragraph in re.split(r"\n{2,}", clean_text(text)):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        starts_heading = bool(_HEADING_RE.match(paragraph))
        if current and (starts_heading or size + len(paragraph) > 1500):
            blocks.append("\n\n".join(current))
            current, size = [], 0
        current.append(paragraph)
        size += len(paragraph)
    if current:
        blocks.append("\n\n".join(current))

    sections: List[Section] = []
    for block in blocks:
        for piece in split_long(block):
            sections.append(Section(ref=f"{prefix}-{len(sections) + 1}", text=piece))
    return sections


def extract_text_file(path: Path, **_) -> Extracted:
    data = path.read_bytes()
    if b"\x00" in data[:8192] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise IngestError("corrupt_file", "The file is not a text file.")
    sections = sections_from_text(decode_bytes(data))
    if not sections:
        raise IngestError("empty_file", "The file contains no text.")
    return Extracted(sections=sections)
