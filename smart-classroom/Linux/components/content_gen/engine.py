# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""The reusable generation engine: ingest -> key topics -> drafts.

    engine = ContentGenEngine(ModelManager.instance().text_gen())
    materials = engine.ingest([Path("lesson.pptx")])
    outline, _ = engine.extract_topics(materials, options)
    content, warnings = engine.generate("lesson_plan", outline, materials, options)

No FastAPI, no UI: the end-of-class homework workflow can import and call it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from . import generators, topics
from .context import Budget, resolve_budget
from .ingest import check_course_totals, ingest_file
from .limits import Settings, load_settings
from .llm import JsonLLM
from .models import GenOptions, Material, Outline
from .store import new_id


class ContentGenEngine:
    def __init__(
        self,
        text_gen,
        *,
        settings: Optional[Settings] = None,
        budget: Optional[Budget] = None,
        cancel_check: Optional[Callable[[], None]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        ocr_fn: Optional[Callable[[Path], str]] = None,
    ) -> None:
        self.settings = settings or load_settings()
        self._budget = budget
        self._ocr_fn = ocr_fn
        kwargs = {"cancel_check": cancel_check}
        if sleep is not None:
            kwargs["sleep"] = sleep
        self.llm = JsonLLM(text_gen, **kwargs)

    @property
    def budget(self) -> Budget:
        if self._budget is None:
            self._budget = resolve_budget()
        return self._budget

    def language(self, options: GenOptions, course_language: Optional[str] = None) -> str:
        return options.language or course_language or self.settings.language

    def ingest(self, files: Sequence[Path]) -> List[Material]:
        """Extract text from files already on disk. Raises `IngestError`."""
        materials = [
            ingest_file(Path(f), Path(f).name, new_id(), self.settings, self._ocr_fn) for f in files
        ]
        check_course_totals(materials, self.settings, total_bytes=sum(Path(f).stat().st_size for f in files))
        return materials

    def extract_topics(
        self,
        materials: Sequence[Material],
        options: Optional[GenOptions] = None,
        *,
        course_language: Optional[str] = None,
        on_progress: Optional[Callable[..., None]] = None,
    ) -> Tuple[Outline, List[str]]:
        options = options or GenOptions()
        return topics.extract_outline(
            self.llm,
            materials,
            language=self.language(options, course_language),
            budget=self.budget,
            audience=options.audience,
            on_progress=on_progress,
        )

    def generate(
        self,
        kind: str,
        outline: Outline,
        materials: Sequence[Material],
        options: Optional[GenOptions] = None,
        *,
        instructions: Optional[str] = None,
        course_language: Optional[str] = None,
    ) -> Tuple[dict, List[str]]:
        """`(content, warnings)` for one output type. Raises `GenerationError`."""
        options = options or GenOptions()
        generator = generators.GENERATORS.get(kind)
        if generator is None:
            raise ValueError(f"unknown output type {kind!r}")
        ctx = generators.GenContext(
            llm=self.llm,
            outline=outline,
            materials=materials,
            options=options,
            language=self.language(options, course_language),
            budget=self.budget,
            instructions=instructions,
        )
        return generator(ctx)
