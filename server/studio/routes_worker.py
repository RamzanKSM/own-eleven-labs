"""Worker API v1 — see docs/WORKER_CONTRACT.md. Only the Windows node calls these."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.datastructures import UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from .core import Studio, StudioError
from .db import now
from .deps import studio, worker

router = APIRouter(prefix="/api/worker/v1", tags=["worker"])


def _err(e: StudioError) -> HTTPException:
    return HTTPException(e.status, str(e))


class StatusIn(BaseModel):
    model_config = {"extra": "allow"}
    worker_version: str | None = None
    state: str = "idle"
    message: str | None = None
    active_job_id: int | None = None
    gpu: dict[str, Any] | None = None
    models: dict[str, Any] | None = None
    capabilities: dict[str, Any] | None = None


@router.post("/status")
def post_status(body: StatusIn, w: sqlite3.Row = Depends(worker), s: Studio = Depends(studio)) -> dict[str, Any]:
    s.update_worker_status(w["id"], body.model_dump(exclude_none=False))
    return {"server_time": now(), "voices_version": s.voices_version(), "status_poll_s": 15}


@router.get("/voices")
def get_voices(w: sqlite3.Row = Depends(worker), s: Studio = Depends(studio)) -> dict[str, Any]:
    s.touch_worker(w["id"])
    return s.voice_manifest()


@router.get("/voices/{voice_id}/sample")
def get_sample(voice_id: int, sha256: str | None = Query(None), w: sqlite3.Row = Depends(worker), s: Studio = Depends(studio)):
    v = s.db.one("select * from voices where id=? and kind='sample' and deleted_at is null", (voice_id,))
    if v is None or not v["sample_path"]:
        raise HTTPException(404, "voice not found")
    if sha256 and sha256.lower() != v["sample_sha256"]:
        raise HTTPException(409, "sample version changed")
    return FileResponse(s.path(v["sample_path"]), media_type="audio/wav", headers={"ETag": v["sample_sha256"], "X-Sample-Sha256": v["sample_sha256"]})


class LeaseIn(BaseModel):
    wait_s: float = Field(25, ge=0, le=25)
    kinds: list[str] = ["synth", "transcribe"]


@router.post("/lease")
async def lease(body: LeaseIn, w: sqlite3.Row = Depends(worker), s: Studio = Depends(studio)):
    deadline = time.monotonic() + body.wait_s
    await run_in_threadpool(s.touch_worker, w["id"])
    while True:
        job = await run_in_threadpool(s.lease, w["id"], body.kinds)
        if job is not None:
            return job
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return Response(status_code=204)
        await s.notifier.wait(min(remaining, 5.0))


class HeartbeatIn(BaseModel):
    lease_id: str
    progress: float | None = None
    stage: str | None = None


@router.post("/jobs/{job_id}/heartbeat")
def heartbeat(job_id: int, body: HeartbeatIn, w: sqlite3.Row = Depends(worker), s: Studio = Depends(studio)):
    s.touch_worker(w["id"])
    try:
        return s.heartbeat(w["id"], job_id, body.lease_id, body.progress, body.stage)
    except StudioError as e:
        if e.status == 409:
            return JSONResponse({"detail": "lease_lost", "cancel": False}, status_code=409)
        raise _err(e)


@router.post("/jobs/{job_id}/result")
async def result(job_id: int, request: Request, w: sqlite3.Row = Depends(worker), s: Studio = Depends(studio)):
    form = await request.form(max_part_size=s.settings.max_upload_bytes)
    meta_raw = form.get("meta")
    upload = form.get("audio")
    if not isinstance(meta_raw, str) or not isinstance(upload, UploadFile):
        raise HTTPException(400, "multipart fields meta (JSON) and audio (file) are required")
    try:
        meta = json.loads(meta_raw)
    except ValueError:
        raise HTTPException(400, "meta is not JSON")
    if not isinstance(meta, dict) or not meta.get("sha256") or not meta.get("lease_id"):
        raise HTTPException(400, "meta.sha256 and meta.lease_id are required")
    tmp = s.settings.audio_dir / "incoming" / f"{job_id}-{uuid.uuid4().hex}.wav"
    size = 0
    with open(tmp, "wb") as f:
        while chunk := await upload.read(1 << 20):
            size += len(chunk)
            if size > s.settings.max_upload_bytes:
                f.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(413, "audio too large")
            f.write(chunk)
    await run_in_threadpool(s.touch_worker, w["id"])
    try:
        return await run_in_threadpool(s.store_result, w["id"], job_id, str(meta["lease_id"]), str(meta["sha256"]), tmp, meta)
    except StudioError as e:
        tmp.unlink(missing_ok=True)
        raise _err(e)


class TranscriptIn(BaseModel):
    lease_id: str
    text: str
    language: str | None = None
    elapsed_ms: int | None = None


@router.post("/jobs/{job_id}/transcript")
def transcript(job_id: int, body: TranscriptIn, w: sqlite3.Row = Depends(worker), s: Studio = Depends(studio)):
    s.touch_worker(w["id"])
    try:
        return s.store_transcript(w["id"], job_id, body.lease_id, body.text, {"elapsed_ms": body.elapsed_ms})
    except StudioError as e:
        raise _err(e)


class FailIn(BaseModel):
    lease_id: str
    error: str = "error"
    retryable: bool = True


@router.post("/jobs/{job_id}/fail")
def fail(job_id: int, body: FailIn, w: sqlite3.Row = Depends(worker), s: Studio = Depends(studio)):
    s.touch_worker(w["id"])
    try:
        return s.fail(w["id"], job_id, body.lease_id, body.error, body.retryable)
    except StudioError as e:
        raise _err(e)
