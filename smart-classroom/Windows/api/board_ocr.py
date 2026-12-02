# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from components.board_ocr.board_ocr_service import (
    board_records_in_range,
    board_summary_system_prompt,
    combined_board_text,
    read_board_ocr,
)
from utils.config_loader import config
from utils.processing_stats import stage_scope
from utils.session_manager import PATH_SAFE_SESSION_ID

logger = logging.getLogger(__name__)

board_ocr_router = APIRouter()


def summarize_board_ocr(session_id: Optional[str]) -> dict:
    """Summarize the board OCR text via the text_gen (VLM) capability."""
    from model_manager import ModelManager

    board = read_board_ocr(session_id)
    board_text = combined_board_text(board)

    if not board_text:
        logger.info(
            f"Board OCR summary requested for session {board['session_id']} — "
            f"no board text available, returning empty summary"
        )
        return {
            "session_id": board["session_id"],
            "status": "no_board_text",
            "board_ocr_status": board["status"],
            "frames": board["count"],
            "board_text_chars": 0,
            "summary": None,
        }

    tg = ModelManager.instance().text_gen()

    messages = [
        {"role": "system", "content": board_summary_system_prompt(config.app.language)},
        {"role": "user", "content": board_text},
    ]
    with stage_scope(board["session_id"], "board_summary"):
        raw = tg.generate(messages=messages, stream=False, enable_thinking=False)
    summary = raw if isinstance(raw, str) else "".join(raw)

    logger.info(
        f"Board OCR summary generated for session {board['session_id']} "
        f"({board['count']} frames, {len(board_text)} chars -> {len(summary)} chars)"
    )

    return {
        "session_id": board["session_id"],
        "status": "done",
        "board_ocr_status": board["status"],
        "frames": board["count"],
        "board_text_chars": len(board_text),
        "summary": summary,
    }


@board_ocr_router.get("/board-ocr/ocr")
def get_board_ocr_endpoint(x_session_id: Optional[str] = Header(None)):
    """Return the board (content-screen) OCR extraction + status."""
    return JSONResponse(content=read_board_ocr(x_session_id), status_code=200)


@board_ocr_router.get("/board-ocr/ocr/by-time")
def get_board_ocr_by_time_endpoint(
    start: float = Query(
        ..., ge=0, description="Video time in seconds; alone, the moment to look up"
    ),
    end: Optional[float] = Query(
        None, ge=0, description="End of the range in seconds, inclusive; omit to look up a moment"
    ),
    x_session_id: Optional[str] = Header(None, pattern=PATH_SAFE_SESSION_ID),
):
    """The board OCR records on screen at a moment, or during a time range.

    Times are seconds of video time from the source's first frame. Each record
    covers ``[start, end)``, and spans never overlap.

    - ``?start=t``: the record with ``start <= t < end``. At most one; none
      while the board was blank, before the first record or past the video.
    - ``?start=s&end=e``: every record with ``start <= e`` and ``end > s``,
      i.e. on screen at any moment of the range, including one that began
      before ``s``. Records are returned whole, in time order.

    While status is not "done" the later part of the video may not be OCR'd
    yet, and the latest record has ``end`` null: it is still on screen.
    See docs/dev-guide/board-ocr/board-ocr-api.md.
    """
    if end is not None and end < start:
        raise HTTPException(status_code=400, detail="end must not be before start")
    board = read_board_ocr(x_session_id)
    results = board_records_in_range(board, start, end)
    return JSONResponse(
        content={
            "session_id": board["session_id"],
            "status": board["status"],
            "start": start,
            "end": start if end is None else end,
            "count": len(results),
            "results": results,
            "text": "\n\n".join(r["text"] for r in results),
        },
        status_code=200,
    )


@board_ocr_router.post("/board-ocr/summary")
def board_ocr_summary_endpoint(
    x_session_id: Optional[str] = Header(None, pattern=PATH_SAFE_SESSION_ID),
):
    # The session id names the directory its model-call record is written to.
    """Summarize the board OCR text via the text_gen (VLM) capability."""
    return JSONResponse(content=summarize_board_ocr(x_session_id), status_code=200)
