import logging
from typing import Dict, List

from fastapi import APIRouter

from api.v1.endpoints.content_gen import router

logger = logging.getLogger(__name__)


class ContentGenFeature:
    """Reusable content-generation engine (components/content_gen) and its REST API."""

    id: str = "content_gen"
    # No "ocr": jobs take extracted text; file OCR happens at upload in course_prep.
    requires: List[str] = ["text_gen"]
    # label / depends_on / stage: utils/pipeline_catalog.py
    router: APIRouter = router

    def build(self) -> None:
        from components.content_gen.jobs import JobRunner

        JobRunner.instance().recover_after_restart()
        logger.info("ContentGenFeature built.")

    def teardown(self) -> None:
        from components.content_gen.jobs import JobRunner

        JobRunner.instance().shutdown()
        logger.info("ContentGenFeature torn down.")

    def ui_descriptor(self) -> Dict:
        return {
            "id": self.id,
            "endpoints": {"base": "/api/v1/content-gen"},
        }
