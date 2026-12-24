# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Small helpers shared by the core: IDs, time, hashing, canonical JSON."""

from __future__ import annotations

import hashlib
import json
import os
import time
from datetime import UTC, datetime
from typing import Any

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32, as in ULID


def new_id(prefix: str) -> str:
    """Opaque, time-sortable ID with a type prefix, e.g. ``msn_01J...``. Clients must not parse it."""
    ms = int(time.time() * 1000)
    head = ""
    for _ in range(10):
        head = _ALPHABET[ms & 31] + head
        ms >>= 5
    tail = "".join(_ALPHABET[b & 31] for b in os.urandom(16))
    return f"{prefix}_{head}{tail}"


def now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def canonical_json(value: Any) -> bytes:
    """Stable JSON bytes: sorted keys, no whitespace, UTF-8. Used for digests and stored content."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()[:32]


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(text: str | None, default: Any = None) -> Any:
    if text is None or text == "":
        return default
    return json.loads(text)


_SIZE = {"maxItems": ("at most", "items"), "minItems": ("at least", "items"),
         "maxLength": ("at most", "characters"), "minLength": ("at least", "characters")}


def schema_error(e: Any) -> str:
    """One jsonschema error as ``path: problem``, naming the broken size limit ("is too long" names none)."""
    from .steplog import say
    where = "/".join(map(str, e.absolute_path)) or "<root>"
    if e.validator in _SIZE:
        word, unit = _SIZE[e.validator]
        return say(f"schema.{e.validator}", f"{where}: {word} {e.validator_value} {unit}, not {len(e.instance)}",
                   path=where, limit=e.validator_value, actual=len(e.instance))
    return say("schema.other", f"{where}: {e.message}", path=where)
