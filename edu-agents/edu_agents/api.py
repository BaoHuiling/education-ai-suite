# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""HTTP API under ``/api/v1``: Mission API (contracts §2) and Material API (§3.5)."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import jsonschema
from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from . import __version__
from .errors import ApiError, ImportFailed, NotFound
from .imports import MAX_UPLOAD_BYTES, Upload
from .missions import TERMINAL
from .models import MaterialRef, NewFile
from .runtime.graph import KIND, LABELS
from .runtime.types import MissionRequest
from .services import Services
from .util import loads, new_id, now_iso

API = "/api/v1"
SC_DONE = ("completed", "failed", "cancelled")   # SC session states after which nothing more is written


# --- request bodies ---------------------------------------------------------------------------

class ResumeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interrupt_id: str
    action: str
    payload: dict[str, Any] | None = None
    comment: str | None = Field(default=None, max_length=2000)
    artifact_version: int | None = None


class RouteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
    locale: Literal["zh-CN", "en-US"] | None = None


class ExportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: str
    version: int | None = None


class ScImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sc_session_id: str
    source: str | None = None


def create_app(services: Services, *, start_runner: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):  # noqa: ANN202
        if start_runner:
            services.start()
        yield
        services.close()

    app = FastAPI(title="edu-agents", version=__version__, lifespan=lifespan,
                  description="Mission API and Material API of edu-agents (see M0-contracts.md).")
    app.state.services = services

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse({"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
                            status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [{"loc": [str(x) for x in e["loc"]], "msg": e["msg"]} for e in exc.errors()[:10]]
        return JSONResponse({"error": {"code": "invalid_request", "message": "the request is not valid",
                                       "details": {"errors": errors}}}, status_code=400)

    def auth(authorization: str | None = Header(default=None)) -> str:
        token = services.settings.auth_token
        if token is None:
            return "local"
        if not authorization or not secrets.compare_digest(authorization, f"Bearer {token}"):
            raise ApiError(401, "unauthorized", "a valid bearer token is required")
        return "local"

    r = APIRouter(prefix=API, dependencies=[Depends(auth)])

    # =========================================================================================
    # agents and routing
    # =========================================================================================

    def agent_view(pack: Any) -> dict[str, Any]:
        m = pack.manifest
        why = services.availability(pack)
        code = getattr(why, "code", None)        # e.g. sc_unreachable, see edu_agents.llm.Unavailable
        if m is None:
            return {"id": pack.id, "available": False, "unavailable_reason": why, "unavailable_code": None}
        return {
            "id": m.id, "version": m.version, "title": m.title, "description": m.description, "mode": m.mode,
            "inputs": [i.model_dump() for i in m.inputs], "params_schema": pack.params_schema,
            "plan_schema": pack.plan_schema, "locales": m.locales, "review": m.review.model_dump(),
            "outputs": [o.model_dump() for o in m.outputs], "available": why is None, "unavailable_reason": why,
            "unavailable_code": code,
        }

    @r.get("/agents")
    def list_agents() -> list[dict[str, Any]]:
        return [agent_view(p) for p in services.packs.packs.values()]

    @r.post("/route")
    def route(body: RouteBody) -> list[dict[str, Any]]:
        """Suggestion only; never starts a mission. Keyword overlap with titles and descriptions."""
        words = _terms(body.text)
        out = []
        for p in services.packs.packs.values():
            if p.manifest is None or services.availability(p) is not None:
                continue
            text = " ".join([*p.manifest.title.values(), *p.manifest.description.values()])
            score = len(words & _terms(text)) / max(1, len(words))
            if score > 0:
                out.append({"agent": p.id, "confidence": round(min(1.0, score), 2),
                            "reason": "matches the agent's title or description"})
        return sorted(out, key=lambda x: x["confidence"], reverse=True)

    # =========================================================================================
    # missions
    # =========================================================================================

    def input_titles(row: dict[str, Any]) -> list[str]:
        """What the mission works on, for lists and the review queue: the input materials' titles, or
        the SC session IDs asked for while the inputs are not frozen yet."""
        out: list[str] = []
        for refs in (loads(row["inputs"], {}) or {}).values():
            for ref in refs if isinstance(refs, list) else [refs]:
                try:
                    out.append(services.store.get(MaterialRef(material_id=ref["material_id"], version=ref.get("version"))).title)
                except (NotFound, KeyError, TypeError):
                    continue
        if not out:
            asked = (loads(row["request"]) or {}).get("inputs") or {}
            out = [str(v["sc_session_id"]) for v in asked.values() if isinstance(v, dict) and "sc_session_id" in v]
        return out[:5]

    def mission_view(row: dict[str, Any]) -> dict[str, Any]:
        req = loads(row["request"])
        itr = None
        if row["interrupt_id"]:
            rec = services.missions.interrupt(row["interrupt_id"])
            itr = rec["payload"] if rec and rec["status"] == "open" else None
        events = services.events.after(row["id"], 0, 10000)
        phases: dict[str, str] = {}
        for e in events:
            if e["type"] == "phase.started":
                phases[e["data"]["phase"]] = "active"
            elif e["type"] == "phase.finished":
                phases[e["data"]["phase"]] = "done"
            elif e["type"] == "interrupt.opened" and e["data"].get("phase"):
                phases[e["data"]["phase"]] = "waiting"
            elif e["type"] == "interrupt.resolved" and e["data"].get("phase"):
                phases[e["data"]["phase"]] = "done"
        return {
            "id": row["id"], "agent": {"id": row["agent_id"], "version": row["agent_version"]},
            "status": row["status"], "phase": row["phase"],
            "phases": [{"id": k, "label": LABELS.get(k, {}), "kind": KIND.get(k, "code"), "state": v}
                       for k, v in phases.items()],
            "interrupt": itr, "inputs": loads(row["inputs"], {}), "input_titles": input_titles(row),
            "params": req.get("params", {}),
            "goal": req.get("goal"), "locale": req.get("locale") or services.profile.default_locale,
            "plan_source": row["plan_source"], "round": row["round"],
            "budget": {"llm_calls": {"used": services.missions.scratch_count(row["id"], "llm"),
                                     "limit": row["llm_calls_limit"]},
                       "wall_s": {"used": round(row["wall_s_used"], 1), "limit": row["wall_s_limit"]}},
            "outputs": loads(row["outputs"], []), "outcome": loads(row["outcome"]),
            "created_by": row["created_by"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def get_row(mission_id: str) -> dict[str, Any]:
        row = services.missions.row(mission_id)
        if row is None:
            raise NotFound("mission", {"mission_id": mission_id})
        return row

    @r.post("/missions", status_code=202)
    def start_mission(body: MissionRequest, actor: str = Depends(auth)) -> dict[str, Any]:
        if body.idempotency_key:
            existing = services.missions.by_idempotency(actor, body.idempotency_key)
            if existing:
                return mission_view(get_row(existing))
        pack = services.packs.packs.get(body.agent)
        if pack is None or pack.manifest is None:
            raise ApiError(404, "unknown_agent", "the agent is not installed or not enabled", {"agent": body.agent})
        if (why := services.availability(pack)) is not None:
            raise ApiError(409, "agent_unavailable", "the agent cannot run now", {"reason": why})
        m = pack.manifest
        locale = body.locale or services.profile.default_locale
        if locale not in m.locales or locale not in services.profile.locales:
            raise ApiError(400, "unsupported_locale", "the agent does not support this locale", {"locale": locale})
        params = _with_defaults(pack.params_schema, body.params)
        errs = [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}"
                for e in jsonschema.Draft202012Validator(pack.params_schema).iter_errors(params)]
        if errs:
            raise ApiError(400, "invalid_params", "params do not match the agent's params_schema", {"errors": errs[:10]})
        _check_inputs(services, m, body.inputs)
        req = body.model_copy(update={"params": params, "locale": locale})
        mid = services.missions.create(agent_id=m.id, agent_version=m.version, request=req.model_dump(),
                                       llm_calls_limit=m.budget.llm_calls, wall_s_limit=m.budget.wall_s,
                                       created_by=actor, idempotency_key=body.idempotency_key)
        services.events.emit(mid, "mission.status", {"status": "queued", "phase": None})
        services.runner.submit(mid, "start")
        return mission_view(get_row(mid))

    @r.get("/missions")
    def list_missions(agent: str | None = None, status: str | None = None, cursor: str | None = None,
                      limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        rows = services.missions.list(agent=agent, status=status, cursor=cursor, limit=limit + 1)
        more = len(rows) > limit
        rows = rows[:limit]
        return {"items": [mission_view(x) for x in rows], "next_cursor": rows[-1]["id"] if more and rows else None}

    @r.get("/missions/{mission_id}")
    def get_mission(mission_id: str) -> dict[str, Any]:
        return mission_view(get_row(mission_id))

    @r.get("/missions/{mission_id}/events", response_model=None)
    async def events(mission_id: str, request: Request, after: int = Query(default=0, ge=0),
                     last_event_id: str | None = Header(default=None)) -> Response:
        get_row(mission_id)
        start = int(last_event_id) if last_event_id and last_event_id.isdigit() else after
        if "application/json" in request.headers.get("accept", "") and "text/event-stream" not in request.headers.get("accept", ""):
            page = await run_in_threadpool(services.events.after, mission_id, start, 500)
            return JSONResponse({"events": page, "next_after": page[-1]["seq"] if page else start})

        async def stream():  # noqa: ANN202
            seq, idle = start, 0.0
            while True:
                page = await run_in_threadpool(services.events.after, mission_id, seq, 200)
                for e in page:
                    seq = e["seq"]
                    yield f"id: {seq}\nevent: {e['type']}\ndata: {json.dumps(e['data'], ensure_ascii=False)}\n\n"
                if page:
                    idle = 0.0
                    continue
                row = await run_in_threadpool(services.missions.row, mission_id)
                if row is None or row["status"] in TERMINAL:
                    return
                if await request.is_disconnected():
                    return
                await asyncio.sleep(0.25)
                idle += 0.25
                if idle >= 15:
                    idle = 0.0
                    yield ": keep-alive\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @r.post("/missions/{mission_id}/resume", status_code=202)
    def resume(mission_id: str, body: ResumeBody) -> dict[str, Any]:
        row = get_row(mission_id)
        rec = services.missions.interrupt(body.interrupt_id)
        if rec is None or rec["mission_id"] != mission_id:
            raise NotFound("interrupt", {"interrupt_id": body.interrupt_id})
        if rec["status"] != "open" or row["status"] != "waiting" or row["interrupt_id"] != body.interrupt_id:
            raise ApiError(409, "interrupt_closed", "this interrupt was already answered or closed")
        itr = rec["payload"]
        if body.action not in itr["actions"]:
            raise ApiError(400, "invalid_action", "this action is not allowed here", {"allowed": itr["actions"]})
        if body.action == "approve" and itr["kind"] == "output_review":
            if body.artifact_version != itr["artifact"]["version"]:
                raise ApiError(409, "stale_version", "the draft changed; review the latest version",
                               {"latest_version": itr["artifact"]["version"]})
        schema = (itr.get("payload_schema") or {}).get(body.action)
        if schema is not None:
            try:
                jsonschema.validate(body.payload, schema)
            except jsonschema.ValidationError as exc:
                raise ApiError(400, "invalid_payload", "the payload does not match the action's schema",
                               {"error": exc.message[:300]}) from exc
        if not services.missions.close_interrupt(body.interrupt_id, body.action):
            raise ApiError(409, "interrupt_closed", "this interrupt was already answered or closed")
        services.events.emit(mission_id, "interrupt.resolved", {"interrupt_id": body.interrupt_id, "kind": itr["kind"],
                                                                "action": body.action, "phase": row["phase"]})
        services.runner.resume(mission_id, body.model_dump())
        return mission_view(get_row(mission_id))

    @r.post("/missions/{mission_id}/cancel", status_code=202)
    def cancel(mission_id: str) -> dict[str, Any]:
        get_row(mission_id)
        services.runner.cancel(mission_id)
        return mission_view(get_row(mission_id))

    @r.post("/missions/{mission_id}/retry", status_code=202)
    def retry(mission_id: str) -> dict[str, Any]:
        row = get_row(mission_id)
        out = loads(row["outcome"]) or {}
        if row["status"] != "failed" or not out.get("retryable"):
            raise ApiError(409, "not_retryable", "only failed missions with a retryable outcome can be retried")
        services.missions.update(mission_id, outcome=None)
        services.runner.submit(mission_id, "retry")
        return mission_view(get_row(mission_id))

    @r.get("/reviews")
    def reviews(status: Literal["open"] = "open") -> list[dict[str, Any]]:
        out = []
        for rec in services.missions.open_interrupts():
            row = services.missions.row(rec["mission_id"])
            if row is None:
                continue
            out.append({"mission_id": rec["mission_id"], "agent": {"id": row["agent_id"], "version": row["agent_version"]},
                        "interrupt": rec["payload"], "opened_at": rec["created_at"], "input_titles": input_titles(row)})
        return out

    # =========================================================================================
    # artifacts and exports
    # =========================================================================================

    def artifact_view(ref: MaterialRef) -> dict[str, Any]:
        m = services.store.get(ref)
        if m.source.kind != "agent":
            raise NotFound("artifact", {"artifact_id": ref.material_id})
        content = json.loads(services.store.read_file(m.ref(), "content")) if m.file("content") else None
        return {**m.model_dump(mode="json"), "versions": services.store.versions(m.id), "content": content}

    @r.get("/artifacts/{artifact_id}")
    def get_artifact(artifact_id: str) -> dict[str, Any]:
        return artifact_view(MaterialRef(material_id=artifact_id))

    @r.get("/artifacts/{artifact_id}/versions/{version}")
    def get_artifact_version(artifact_id: str, version: int) -> dict[str, Any]:
        return artifact_view(MaterialRef(material_id=artifact_id, version=version))

    @r.post("/artifacts/{artifact_id}/exports", status_code=202)
    def export(artifact_id: str, body: ExportBody) -> dict[str, Any]:
        m = services.store.get(MaterialRef(material_id=artifact_id, version=body.version))
        if m.source.kind != "agent":
            raise NotFound("artifact", {"artifact_id": artifact_id})
        agent = (m.source.agent or "").split("@")[0]
        pack = services.packs.packs.get(agent)
        formats = {f for o in (pack.manifest.outputs if pack and pack.manifest else []) if o.type == m.type for f in o.exports}
        if body.format not in formats:
            raise ApiError(400, "unsupported_format", "the agent does not export this format", {"formats": sorted(formats)})
        content = json.loads(services.store.read_file(m.ref(), "content"))
        locale = (m.fields or {}).get("locale") or services.profile.default_locale
        eid = new_id("exp")
        try:
            if body.format == "json" and "json" not in pack.exporters:
                data, mime, ext = json.dumps(content, ensure_ascii=False, indent=2).encode(), "application/json", "json"
            else:
                data, mime, ext = pack.exporters[body.format](content, m.model_dump(mode="json"), locale)
        except Exception as exc:  # noqa: BLE001 - exporter bugs become a failed export record
            services.db.execute("INSERT INTO exports(id, artifact_id, version, format, status, error, created_at)"
                                " VALUES (?,?,?,?,?,?,?)", (eid, m.id, m.version, body.format, "failed",
                                                            type(exc).__name__, now_iso()))
            return {"export_id": eid, "status": "failed"}
        path = services.settings.data_root / "exports" / eid / f"{_safe_name(m.title)}-v{m.version}.{ext}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        services.db.execute("INSERT INTO exports(id, artifact_id, version, format, status, path, created_at)"
                            " VALUES (?,?,?,?,?,?,?)", (eid, m.id, m.version, body.format, "done", str(path), now_iso()))
        return {"export_id": eid, "status": "done", "mime": mime}

    @r.get("/exports/{export_id}/file", response_model=None)
    def export_file(export_id: str) -> Response:
        row = services.db.one("SELECT * FROM exports WHERE id=?", (export_id,))
        if row is None or row["status"] != "done":
            raise NotFound("export", {"export_id": export_id})
        services.store.get(MaterialRef(material_id=row["artifact_id"], version=row["version"]))   # access check
        return FileResponse(row["path"], filename=row["path"].replace("\\", "/").rsplit("/", 1)[-1])

    # =========================================================================================
    # materials
    # =========================================================================================

    @r.post("/materials/import/sc-session", status_code=202)
    def import_sc_session(body: ScImportBody) -> dict[str, Any]:
        try:
            mat = services.importer.import_session(body.sc_session_id, body.source)
        except ImportFailed as exc:
            iid = services.importer.last_import_id()
            raise ApiError(502 if exc.retryable else 400, "import_failed", str(exc), {"import_id": iid}) from exc
        iid = services.importer.last_import_id()
        return {"import_id": iid, "status": "done", "material": mat.model_dump(mode="json")}

    @r.get("/sc-sessions")
    def sc_sessions(source: str | None = None, limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        """The SC sessions a source offers, newest first, for the session picker. ``importable`` is a
        hint from the list alone; the import itself checks for the timestamped transcript."""
        try:
            src = services.importer.source(source)
        except ImportFailed as exc:
            raise ApiError(400, "unknown_source", str(exc), {"sources": list(services.importer.sources)}) from exc
        if (why := src.health()) is not None:
            raise ApiError(503, "source_unavailable", why, {"source": src.name})
        try:
            refs = src.list_sessions()
        except ImportFailed as exc:
            raise ApiError(502, "source_unavailable", str(exc), {"source": src.name}) from exc
        refs.sort(key=lambda x: x.started_at or "", reverse=True)
        imported = {m.fields.get("sc_session_id") for m in services.store.query(type="sc.session", limit=500).items}
        return {"source": src.name, "sources": list(services.importer.sources), "items": [{
            "session_id": x.session_id, "started_at": x.started_at, "state": x.state, "stages": x.stages,
            "label": x.label, "imported": x.session_id in imported,
            "importable": x.state == "finalized" or ("transcribe" in x.stages and x.state in SC_DONE),
        } for x in refs[:limit]]}

    @r.get("/imports/{import_id}")
    def get_import(import_id: str) -> dict[str, Any]:
        rec = services.imports.get(import_id)
        if rec is None:
            raise NotFound("import", {"import_id": import_id})
        return rec

    @r.post("/materials", status_code=202, openapi_extra=UPLOAD_OPENAPI)
    async def upload_material(request: Request) -> dict[str, Any]:
        """Upload a material: multipart with ``type`` and one file part per file role (the part's name is
        the role), plus optional ``title``, ``fields`` and ``scope`` (JSON). On this machine, without
        an auth token, JSON ``{type, files: {role: path}, ...}`` makes the backend read the files itself.
        Returns the import ID at once; extraction, registration and indexing follow (``GET /imports/{id}``)."""
        ctype = request.headers.get("content-type", "")
        if ctype.startswith("multipart/form-data"):
            form = await request.form()
            try:
                up = await _form_upload(form)
            finally:
                await form.close()
        elif ctype.startswith("application/json"):
            host = request.client.host if request.client else ""
            if services.settings.auth_token is not None or host not in LOOPBACK:
                raise ApiError(403, "local_only", "uploading by file path is only for a client on this machine")
            try:
                body = PathUploadBody.model_validate(await request.json())
            except (ValueError, ValidationError) as exc:
                raise ApiError(400, "invalid_request", "expected {type, files: {role: path}, title?, fields?, scope?}",
                               {"error": str(exc)[:300]}) from exc
            up = await run_in_threadpool(_path_upload, body)
        else:
            raise ApiError(415, "unsupported_media_type", "send multipart/form-data, or JSON with file paths")
        iid = await run_in_threadpool(services.uploads.submit, up)
        return {"import_id": iid, "status": "running"}

    @r.get("/materials")
    def list_materials(type: str | None = None, q: str | None = None, cursor: str | None = None,
                       limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        """Newest first. With ``q``: materials whose title or text matches, title matches first, then by
        keyword rank; one page only (``next_cursor`` is null)."""
        if not q:
            page = services.store.query(type, cursor=cursor, limit=limit)
            return {"items": [m.model_dump(mode="json") for m in page.items], "next_cursor": page.next_cursor}
        found = {m.id: m for m in services.store.query(type, q=q, limit=limit).items}
        for mid in services.retrieval.match_materials(q, type=type, limit=limit):
            if mid not in found and len(found) < limit:
                found[mid] = services.store.get(mid)
        return {"items": [m.model_dump(mode="json") for m in found.values()], "next_cursor": None}

    @r.get("/materials/{material_id}")
    def get_material(material_id: str) -> dict[str, Any]:
        return services.store.get(material_id).model_dump(mode="json")

    @r.get("/materials/{material_id}/versions/{version}")
    def get_material_version(material_id: str, version: int) -> dict[str, Any]:
        return services.store.get(MaterialRef(material_id=material_id, version=version)).model_dump(mode="json")

    @r.delete("/materials/{material_id}", status_code=204, response_model=None)
    def delete_material(material_id: str) -> Response:
        services.store.delete(material_id)
        services.retrieval.remove(material_id)
        return Response(status_code=204)

    @r.get("/blobs/{sha}", response_model=None)
    def get_blob(sha: str) -> Response:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", sha):
            raise NotFound("blob")
        return Response(services.store.blob_owner_check(sha), media_type="application/octet-stream")

    @r.get("/types")
    def list_types() -> list[dict[str, Any]]:
        return [t.public() for t in services.types.types.values()]

    @r.get("/health")
    def health() -> dict[str, Any]:
        return {**services.health(), "version": __version__}

    app.include_router(r)
    ui = services.settings.ui_dir
    if ui is not None and (ui / "index.html").is_file():   # the reference UI, same origin as the API
        app.mount("/", StaticFiles(directory=ui, html=True), name="ui")
    return app


# --- helpers ----------------------------------------------------------------------------------

def _terms(text: str) -> set[str]:
    text = text.lower()
    cjk = re.sub(r"[^一-鿿]", "", text)
    return set(re.findall(r"[a-z0-9]{3,}", text)) | {cjk[i:i + 2] for i in range(len(cjk) - 1)}


def _with_defaults(schema: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    out = dict(params)
    for key, prop in (schema.get("properties") or {}).items():
        if key not in out and isinstance(prop, dict) and "default" in prop:
            out[key] = prop["default"]
    return out


def _check_inputs(services: Services, manifest: Any, inputs: dict[str, Any]) -> None:
    slots = {s.name: s for s in manifest.inputs}
    unknown = sorted(set(inputs) - set(slots))
    if unknown:
        raise ApiError(400, "invalid_inputs", "unknown input slots", {"slots": unknown})
    for name, slot in slots.items():
        value = inputs.get(name)
        values = value if isinstance(value, list) else ([value] if value else [])
        if slot.required and not values:
            raise ApiError(400, "invalid_inputs", "a required input is missing", {"slot": name})
        if len(values) > 1 and not slot.multiple:
            raise ApiError(400, "invalid_inputs", "this input takes one material", {"slot": name})
        for v in values:
            if not isinstance(v, dict):
                raise ApiError(400, "invalid_inputs", "an input must be a material ref", {"slot": name})
            if "sc_session_id" in v:
                if slot.type != "sc.session" or set(v) - {"sc_session_id", "source"}:
                    raise ApiError(400, "invalid_inputs", "sc_session_id is accepted only for sc.session slots",
                                   {"slot": name})
                continue
            try:
                m = services.store.get(MaterialRef.model_validate(v), include_deleted=False)
            except (NotFound, ValueError) as exc:
                raise ApiError(400, "invalid_inputs", "an input material was not found", {"slot": name}) from exc
            if m.type != slot.type:
                raise ApiError(400, "invalid_inputs", f"input {name} expects type {slot.type}", {"slot": name})


class PathUploadBody(BaseModel):
    """``POST /materials`` from a client on this machine: the backend reads the files."""

    model_config = ConfigDict(extra="forbid")
    type: str
    files: dict[str, str] = Field(default_factory=dict, max_length=20)     # role -> absolute path
    title: str | None = Field(default=None, max_length=200)
    fields: dict[str, Any] = Field(default_factory=dict)
    scope: dict[str, Any] = Field(default_factory=dict)


LOOPBACK = ("127.0.0.1", "::1", "localhost", "testclient")   # testclient: FastAPI's TestClient
UPLOAD_OPENAPI: dict[str, Any] = {"requestBody": {"required": True, "content": {
    "multipart/form-data": {"schema": {
        "type": "object", "required": ["type"],
        "properties": {
            "type": {"type": "string", "description": "material type, e.g. core.item"},
            "title": {"type": "string"},
            "fields": {"type": "string", "description": "JSON object: the type's fields"},
            "scope": {"type": "string", "description": "JSON object: extra scope keys, e.g. class"},
        },
        "additionalProperties": {"type": "string", "format": "binary",
                                 "description": "one file part per file role; the part name is the role"},
    }},
    "application/json": {"schema": PathUploadBody.model_json_schema()},
}}}


def _json_part(form: Any, name: str) -> dict[str, Any]:
    raw = form.get(name)
    if raw is None or raw == "":
        return {}
    try:
        value = json.loads(str(raw))
    except ValueError as exc:
        raise ApiError(400, "invalid_request", f"{name} must be a JSON object") from exc
    if not isinstance(value, dict):
        raise ApiError(400, "invalid_request", f"{name} must be a JSON object")
    return value


async def _form_upload(form: Any) -> Upload:
    mtype = form.get("type")
    if not isinstance(mtype, str) or not mtype:
        raise ApiError(400, "invalid_request", "type is required")
    title = form.get("title")
    files = []
    for role, part in form.multi_items():
        if isinstance(part, str):
            if role not in ("type", "title", "fields", "scope"):
                raise ApiError(400, "invalid_request", f"unknown form field {role}")
            continue
        data = await part.read(MAX_UPLOAD_BYTES + 1)
        files.append(NewFile(role=role, name=part.filename or role, mime=part.content_type or "", data=data))
    return Upload(type=mtype, files=files, fields=_json_part(form, "fields"), scope=_json_part(form, "scope"),
                  title=title if isinstance(title, str) and title else None)


def _path_upload(body: PathUploadBody) -> Upload:
    files = []
    for role, raw in body.files.items():
        path = Path(raw)
        if not path.is_absolute() or not path.is_file():
            raise ApiError(400, "invalid_files", f"{role}: not a file: {raw}", {"role": role})
        if path.stat().st_size > MAX_UPLOAD_BYTES:
            raise ApiError(413, "file_too_large", f"{role} is larger than {MAX_UPLOAD_BYTES >> 20} MB", {"role": role})
        files.append(NewFile(role=role, name=path.name, mime="", data=path.read_bytes()))
    return Upload(type=body.type, files=files, fields=body.fields, scope=body.scope, title=body.title)


def _safe_name(title: str) -> str:
    name = re.sub(r"[^\w一-鿿-]+", "_", title).strip("_")
    return name[:60] or "artifact"


__all__ = ["create_app"]
