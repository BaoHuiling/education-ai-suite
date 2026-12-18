# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""One constrained JSON call to the local model, with repair, validation and retry."""

from __future__ import annotations

import json
import logging
import time
from typing import Callable, Optional, TypeVar

from .errors import GenerationError, JobCancelled

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Retry-After the API layer attaches to these (main.py); the same pause is used here.
_TRANSIENT = {"QueueFullError": 2.0, "OomError": 5.0}
_TRANSIENT_ATTEMPTS = 3


def parse_json(raw: str):
    """The JSON object in `raw`, repaired when the model's text is slightly broken."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):] if "{" in text else text
    try:
        return json.loads(text)
    except ValueError:
        pass
    try:
        import json_repair

        repaired = json_repair.loads(text)
    except Exception:
        repaired = None
    if isinstance(repaired, dict) and repaired:
        return repaired
    raise ValueError("the reply is not valid JSON")


class JsonLLM:
    """Wraps a `TextGenHandler`-like object (anything with `generate`)."""

    def __init__(
        self,
        text_gen,
        *,
        cancel_check: Optional[Callable[[], None]] = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._text_gen = text_gen
        self._cancel_check = cancel_check or (lambda: None)
        self._sleep = sleep

    def call(
        self,
        system: str,
        user: str,
        schema: str,
        validate: Callable[[dict], T],
        *,
        what: str,
        max_new_tokens: Optional[int] = None,
        retries: int = 1,
    ) -> T:
        """`validate(obj)` returns the result or raises ValueError / pydantic ValidationError."""
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        last_error = "no attempt made"
        for attempt in range(retries + 1):
            raw, truncated = self._generate(messages, schema, max_new_tokens, what)
            try:
                return validate(parse_json(raw))
            except Exception as exc:  # noqa: BLE001 - ValueError and ValidationError alike
                last_error = _short(exc)
                logger.warning("%s: attempt %d rejected (%s)%s", what, attempt + 1, last_error,
                               " [output truncated]" if truncated else "")
                messages = messages[:2] + [
                    {"role": "assistant", "content": raw[:6000]},
                    {"role": "user", "content": (
                        f"That answer was rejected: {last_error}. "
                        "Return the corrected JSON only, following every rule."
                    )},
                ]
        raise GenerationError("generation_failed", f"{what}: the model did not return a usable result ({last_error}).")

    def _generate(self, messages: list, schema: str, max_new_tokens: Optional[int], what: str):
        for attempt in range(_TRANSIENT_ATTEMPTS):
            self._cancel_check()
            finish: dict = {}
            try:
                return self._call_model(messages, schema, max_new_tokens, finish), bool(finish.get("truncated"))
            except Exception as exc:  # noqa: BLE001
                pause = _TRANSIENT.get(type(exc).__name__)
                if pause is None or attempt == _TRANSIENT_ATTEMPTS - 1:
                    if pause is not None:
                        raise GenerationError("model_busy", f"{what}: the language model is busy; try again shortly.", 503)
                    raise
                logger.info("%s: model busy (%s); retrying in %.0fs", what, type(exc).__name__, pause)
                self._sleep(pause)
        raise AssertionError("unreachable")

    def _call_model(self, messages: list, schema: str, max_new_tokens: Optional[int], finish: dict) -> str:
        # Streamed so a cancel is seen between tokens, not only after the whole answer.
        kwargs = dict(messages=messages, stream=True, enable_thinking=False, finish_info=finish)
        if max_new_tokens:
            kwargs["max_new_tokens"] = max_new_tokens
        try:
            result = self._text_gen.generate(json_schema=schema, **kwargs)
        except TypeError:
            logger.info("Backend does not accept json_schema; generating unconstrained.")
            finish.clear()
            result = self._text_gen.generate(**kwargs)
        return self._collect(result)

    def _collect(self, result) -> str:
        if isinstance(result, str):
            return result
        parts: list = []
        try:
            for chunk in result:
                self._cancel_check()
                parts.append(chunk)
        except BaseException:
            close = getattr(result, "close", None)
            if close is not None:
                close()   # stops native generation and frees the model for the next job
            raise
        return "".join(parts)


def _short(exc: Exception) -> str:
    text = str(exc).strip().replace("\n", " ")
    return text[:300] or type(exc).__name__


__all__ = ["JsonLLM", "parse_json", "JobCancelled"]
