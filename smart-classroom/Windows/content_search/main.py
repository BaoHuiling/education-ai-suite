#
# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
#

# main.py
from fastapi import FastAPI

from utils.database import engine, Base, SessionLocal
from api.v1.api import api_router
from utils.core_exceptions import setup_exception_handlers
from utils import session_artifact_service

Base.metadata.create_all(bind=engine)
with SessionLocal() as _db:
    session_artifact_service.fail_interrupted_tasks(_db)
app = FastAPI(title="Edu-AI Orchestrator")
setup_exception_handlers(app)
# app.include_router(api_router, prefix="/api")
app.include_router(api_router, prefix="/api/v1", tags=["Content Search"])
