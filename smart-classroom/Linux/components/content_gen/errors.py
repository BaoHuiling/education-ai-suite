# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations


class ContentGenError(Exception):
    """A failure with a stable machine-readable `code` and an HTTP status for the API layer."""

    status = 400

    def __init__(self, code: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        if status is not None:
            self.status = status


class IngestError(ContentGenError):
    pass


class GenerationError(ContentGenError):
    """The model did not produce a usable result."""

    status = 502


class SourceError(ContentGenError):
    """The material a job was asked to work from is missing or empty."""


class JobBusy(ContentGenError):
    status = 429


class JobConflict(ContentGenError):
    status = 409


class JobCancelled(Exception):
    pass