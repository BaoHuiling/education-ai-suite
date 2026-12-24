#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

"""The search API's `filter` object applied to a metadata dict in Python.

The vector store turns the same object into SQL (lance_client._filter_sql).
This is its equality part, for metadata kept outside the vector store (task
payloads): different keys must all match, a list value matches if any of its
values matches, a list-valued field (tags) matches if it contains the value,
and a missing key never matches.
"""

from typing import Optional

RANGE_KEYS = ("timestamp_start", "timestamp_end")


def _scalar(value) -> bool:
    return isinstance(value, (str, bool, int, float))


def problem(filters) -> Optional[str]:
    """Why `filters` cannot select what an app deletes, or None if it can.

    It must name the app (`app`), so one app never deletes another's content or
    content that Smart Classroom indexed itself, and every value must be usable.
    """
    if not isinstance(filters, dict):
        return "'filter' must be an object"
    for key, value in filters.items():
        if key in RANGE_KEYS:
            return f"'{key}' is not supported here, only equality conditions"
        values = value if isinstance(value, list) else [value]
        if not values or not all(_scalar(v) for v in values):
            return f"'{key}' must be a string, number or boolean, or a non-empty list of them"
    if "app" not in filters:
        return "'filter' must include 'app', the key an app tags its content with"
    return None


def _equal(have, want) -> bool:
    if isinstance(have, bool) or isinstance(want, bool):
        return isinstance(have, bool) and isinstance(want, bool) and have == want
    if isinstance(have, (int, float)) and isinstance(want, (int, float)):
        return float(have) == float(want)
    return isinstance(have, str) and isinstance(want, str) and have == want


def matches(meta, filters: dict) -> bool:
    if not isinstance(meta, dict):
        return False
    for key, value in filters.items():
        values = value if isinstance(value, list) else [value]
        if not values:
            continue
        if key not in meta:
            return False
        have = meta[key] if isinstance(meta[key], list) else [meta[key]]
        if not any(_equal(h, v) for h in have for v in values):
            return False
    return True
