# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Translate engine and store errors into HTTP errors with a stable `code`."""

from __future__ import annotations

from typing import NoReturn

from fastapi import HTTPException

from components.content_gen.errors import ContentGenError
from components.content_gen.store import InvalidId, NotFound, RevisionConflict


def fail(exc: Exception) -> NoReturn:
    """Raise the HTTPException for `exc`; detail is `{"code", "message"}`."""
    if isinstance(exc, ContentGenError):
        raise HTTPException(exc.status, {"code": exc.code, "message": exc.message})
    if isinstance(exc, (NotFound, InvalidId)):
        raise HTTPException(404, {"code": "not_found", "message": str(exc)})
    if isinstance(exc, RevisionConflict):
        raise HTTPException(409, {"code": "stale_revision", "message": str(exc)})
    raise exc