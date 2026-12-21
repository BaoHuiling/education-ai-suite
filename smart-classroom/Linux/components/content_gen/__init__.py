# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""Before-class content generation: ingest -> topics -> drafts.

Plain Python, with no FastAPI or UI dependency, so other workflows can import it directly.
"""

from .models import OUTPUT_ORDER, GenOptions, Material, Outline  # noqa: F401
