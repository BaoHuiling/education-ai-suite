import logging
from typing import Dict, List

from fastapi import APIRouter

from api.v1.endpoints.course_prep import router
from components.content_gen.limits import load_settings

logger = logging.getLogger(__name__)


class CoursePrepFeature:
    """Before-class workspace: materials, drafts, edits and export."""

    id: str = "course_prep"
    requires: List[str] = ["text_gen"]
    # label / depends_on / stage: utils/pipeline_catalog.py
    router: APIRouter = router

    def __init__(self) -> None:
        # Scanned or handwritten pages need OCR, and the teacher's files are not known in advance.
        if load_settings().ocr_enabled:
            self.requires = ["text_gen", "ocr"]

    def build(self) -> None:
        from components.content_gen.store import CourseStore

        CourseStore.instance().ensure_root()
        logger.info("CoursePrepFeature built.")

    def teardown(self) -> None:
        logger.info("CoursePrepFeature torn down.")

    def ui_descriptor(self) -> Dict:
        return {
            "id": self.id,
            "endpoints": {"base": "/api/v1/course-prep"},
        }
