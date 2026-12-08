"""Signed-in user API: state, voices, quick synthesis, history, takes and the pronunciation dictionary."""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import audio
from .core import Studio, StudioError
from .db import now
from .deps import current_user, studio
from .routes_auth import public_user
from .text import apply_dictionary, preview_text

router = APIRouter(prefix="/api", tags=["studio"])

INSTRUCT_PRESETS = ["тепло и нежно", "радостно", "спокойно, неторопливо", "грустно", "взволнованно", "шёпотом",
                    "торжественно", "с улыбкой", "уверенно, деловым тоном", "как сказку на ночь"]


def err(e: StudioError) -> HTTPException:
    return HTTPException(e.status, str(e))


# ---------- me & state ----------

@router.get("/me")
def me(user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    return {
        "user": public_user(user),
        "instruct_presets": INSTRUCT_PRESETS,
        "param_limits": s.param_limits(),
        "codex": {"enabled": bool(s.settings.codex_enabled and user["codex_enabled"])},
        "ffmpeg": bool(audio.ffmpeg_path(s.settings.ffmpeg)),
        "max_chunk_chars": s.settings.max_chunk_chars,
    }


def request_view(s: Studio, r: sqlite3.Row, positions: dict[int, int] | None = None) -> dict[str, Any]:
    d = {k: r[k] for k in ("id", "purpose", "project_id", "line_id", "voice_id", "mood", "status", "chunk_count", "take_id",
                           "error", "created_at", "finished_at")}
    d["text"] = r["text_original"][:300]
    d["text_len"] = len(r["text_original"])
    d["params"] = json.loads(r["params_json"] or "{}")
    if r["status"] in ("queued", "running"):
        jobs = s.db.all("select status, progress, stage from jobs where request_id=?", (r["id"],))
        done = sum(1 for j in jobs if j["status"] == "done")
        running = [j for j in jobs if j["status"] == "leased"]
        partial = sum((j["progress"] or 0) for j in running)
        d["progress"] = (done + partial) / max(1, len(jobs))
        d["stage"] = running[0]["stage"] if running else ("queued" if not done else "running")
        if positions is not None:
            d["queue_position"] = positions.get(r["id"])
    return d


def queue_positions(s: Studio) -> dict[int, int]:
    rows = s.db.all("select request_id from jobs where status in ('queued','leased') and request_id is not null order by status='leased' desc, priority desc, id")
    out: dict[int, int] = {}
    for n, r in enumerate(rows, 1):
        out.setdefault(r["request_id"], n)
    return out


@router.get("/state")
def state(user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    active = s.db.all("select * from synth_requests where user_id=? and status in ('queued','running') order by id", (user["id"],))
    recent = s.db.all("select * from synth_requests where user_id=? and finished_at>? order by id desc limit 20", (user["id"], now() - 120))
    pos = queue_positions(s) if active else {}
    pending_voices = s.db.all("select id from voices where owner_id=? and status='processing' and deleted_at is null", (user["id"],))
    return {
        "pc": s.pc_status(),
        "active": [request_view(s, r, pos) for r in active],
        "recent": [request_view(s, r) for r in recent],
        "voices_processing": [v["id"] for v in pending_voices],
        "server_time": now(),
    }


# ---------- voices ----------

def voice_view(v: sqlite3.Row, user: sqlite3.Row) -> dict[str, Any]:
    preset = v["owner_id"] is None
    mine = v["owner_id"] == user["id"]
    return {
        "id": v["id"], "kind": v["kind"], "name": v["name"], "language": v["language"], "description": v["description"],
        "shared": bool(v["shared"]), "mine": mine, "preset": preset, "editable": mine or (preset and user["role"] == "admin"),
        "transcript": v["transcript"],
        "duration_ms": v["duration_ms"], "status": v["status"], "created_at": v["created_at"],
        "has_sample": bool(v["sample_path"]),
    }


def _voice_for(s: Studio, user: sqlite3.Row, voice_id: int, own: bool = False) -> sqlite3.Row:
    """own=True: the caller may change the voice — its owner, or the admin for a ready-made voice."""
    v = s.db.one("select * from voices where id=?", (voice_id,))
    if not s.voice_visible(user, v):
        raise HTTPException(404, "Голос не найден")
    if own and v["owner_id"] != user["id"] and not (v["owner_id"] is None and user["role"] == "admin"):
        raise HTTPException(404, "Голос не найден")
    return v


@router.get("/voices")
def list_voices(user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    rows = s.db.all("select v.*, u.display_name owner_name from voices v left join users u on u.id=v.owner_id"
                    " where v.deleted_at is null and (? or v.owner_id=? or v.shared=1)"
                    " order by case when v.owner_id=? then 0 when v.owner_id is null then 1 else 2 end,"
                    " case when v.owner_id is null then v.id else 0 end, v.name collate nocase",
                    (1 if user["role"] == "admin" else 0, user["id"], user["id"]))
    return {"voices": [dict(voice_view(v, user), owner_name=v["owner_name"]) for v in rows]}


@router.post("/voices")
async def create_voice(
    request: Request,
    name: str = Form(..., min_length=1, max_length=80),
    kind: str = Form("sample"),
    language: str = Form("ru"),
    description: str = Form(""),
    transcript: str = Form(""),
    consent: bool = Form(False),
    shared: bool = Form(False),
    file: UploadFile | None = None,
    user: sqlite3.Row = Depends(current_user),
    s: Studio = Depends(studio),
):
    if kind not in ("sample", "design"):
        raise HTTPException(400, "Неизвестный тип голоса")
    if kind == "design":
        if not description.strip():
            raise HTTPException(400, "Опишите голос словами")
        vid = s.db.run("insert into voices(owner_id,kind,name,language,description,shared,consent,status,created_at) values(?,?,?,?,?,?,1,'ready',?)",
                       (user["id"], "design", name.strip(), language, description.strip()[:400], int(shared), now()))
        return {"voice": voice_view(s.db.one("select * from voices where id=?", (vid,)), user)}
    if file is None:
        raise HTTPException(400, "Добавьте запись образца")
    try:
        s.ensure_space()
    except StudioError as e:
        raise err(e)
    incoming = s.settings.audio_dir / "incoming" / f"sample-{uuid.uuid4().hex}"
    size = 0
    with open(incoming, "wb") as f:
        while chunk := await file.read(1 << 20):
            size += len(chunk)
            if size > 30 * 1024**2:
                f.close()
                incoming.unlink(missing_ok=True)
                raise HTTPException(413, "Файл образца больше 30 МБ")
            f.write(chunk)
    vid = s.db.run("insert into voices(owner_id,kind,name,language,description,shared,consent,status,transcript,created_at) values(?,?,?,?,?,?,1,'processing',?,?)",
                   (user["id"], "sample", name.strip(), language, description.strip()[:400] or None, int(shared), transcript.strip() or None, now()))
    vdir = s.settings.audio_dir / "samples" / str(vid)
    vdir.mkdir(parents=True, exist_ok=True)
    ext = Path(file.filename or "").suffix.lower()[:6] or ".bin"
    original = vdir / f"original{ext}"
    shutil.move(incoming, original)
    prepared = vdir / "sample.tmp.wav"
    try:
        info = await run_in_threadpool(audio.prepare_sample, s.settings.ffmpeg, original, prepared)
    except (audio.AudioError, Exception) as e:  # noqa: BLE001 — any decoder failure is a bad upload
        shutil.rmtree(vdir, ignore_errors=True)
        s.db.run("delete from voices where id=?", (vid,))
        hint = "" if audio.ffmpeg_path(s.settings.ffmpeg) else " Пока на сервере нет ffmpeg, принимается только WAV."
        raise HTTPException(400, f"Не удалось прочитать запись.{hint}") from e
    if info.duration_ms < 2000:
        shutil.rmtree(vdir, ignore_errors=True)
        s.db.run("delete from voices where id=?", (vid,))
        raise HTTPException(400, "Образец короче 2 секунд — запишите 5–20 секунд чистой речи")
    if info.duration_ms > 60000:
        shutil.rmtree(vdir, ignore_errors=True)
        s.db.run("delete from voices where id=?", (vid,))
        raise HTTPException(400, "Образец длиннее минуты — оставьте 5–20 секунд чистой речи")
    sha = audio.sha256_file(prepared)
    final = vdir / f"{sha}.wav"
    prepared.rename(final)
    status = "ready" if transcript.strip() else "processing"
    s.db.run("update voices set sample_path=?, sample_sha256=?, sample_bytes=?, original_path=?, original_bytes=?, duration_ms=?, status=? where id=?",
             (s.rel(final), sha, final.stat().st_size, s.rel(original), original.stat().st_size, info.duration_ms, status, vid))
    v = s.db.one("select * from voices where id=?", (vid,))
    if status == "processing":
        s.create_transcribe_job(user["id"], v)
    return {"voice": voice_view(v, user), "warning": None if info.duration_ms <= 30000 else "Лучше 5–20 секунд: длинный образец замедляет синтез"}


class VoicePatch(BaseModel):
    name: str | None = Field(None, max_length=80)
    language: str | None = Field(None, max_length=10)
    description: str | None = Field(None, max_length=400)
    transcript: str | None = Field(None, max_length=5000)
    shared: bool | None = None


@router.patch("/voices/{voice_id}")
def patch_voice(voice_id: int, body: VoicePatch, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    v = _voice_for(s, user, voice_id, own=True)
    with s.db.tx() as c:
        for field in ("name", "language", "description"):
            value = getattr(body, field)
            if value is not None:
                c.execute(f"update voices set {field}=? where id=?", (value.strip(), voice_id))
        if body.transcript is not None:
            c.execute("update voices set transcript=?, status='ready' where id=?", (body.transcript.strip() or None, voice_id))
        if body.shared is not None and v["owner_id"] is not None:  # ready-made voices stay shared
            c.execute("update voices set shared=? where id=?", (int(body.shared), voice_id))
    return {"voice": voice_view(s.db.one("select * from voices where id=?", (v["id"],)), user)}


@router.post("/voices/{voice_id}/transcribe")
def retranscribe(voice_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    v = _voice_for(s, user, voice_id, own=True)
    if v["kind"] != "sample":
        raise HTTPException(400, "У голоса по описанию нет записи")
    s.db.run("update voices set transcript=null, status='processing' where id=?", (voice_id,))
    s.create_transcribe_job(user["id"], s.db.one("select * from voices where id=?", (voice_id,)))
    return {"ok": True}


@router.delete("/voices/{voice_id}")
def delete_voice(voice_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    v = _voice_for(s, user, voice_id, own=True)
    s.db.run("update voices set deleted_at=?, sample_path=null, original_path=null, sample_sha256=null where id=?", (now(), voice_id))
    shutil.rmtree(s.settings.audio_dir / "samples" / str(v["id"]), ignore_errors=True)
    return {"ok": True}


@router.get("/voices/{voice_id}/sample")
def voice_sample(voice_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    v = _voice_for(s, user, voice_id)
    if not v["sample_path"]:
        raise HTTPException(404, "Нет записи")
    return FileResponse(s.path(v["sample_path"]), media_type="audio/wav")


# ---------- quick synthesis ----------

class SynthIn(BaseModel):
    text: str = Field(min_length=1, max_length=50_000)
    voice_id: int
    mood: str | None = Field(None, max_length=300)
    params: dict[str, Any] = {}
    preview: bool = False


@router.post("/synth")
def synth(body: SynthIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    text = preview_text(body.text) if body.preview else body.text
    try:
        rid = s.create_request(user, "preview" if body.preview else "quick", text, body.voice_id, body.mood, body.params)
    except StudioError as e:
        raise err(e)
    return {"request": request_view(s, s.db.one("select * from synth_requests where id=?", (rid,)), queue_positions(s))}


@router.get("/requests")
def history(before: int | None = Query(None), limit: int = Query(30, le=100), purpose: str | None = None,
            user_id: str | None = Query(None, description="admin only: a user id or 'all'"),
            user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    sql = "select * from synth_requests where 1=1"
    args: list[Any] = []
    if user["role"] == "admin" and user_id == "all":
        pass
    elif user["role"] == "admin" and user_id and user_id.isdigit():
        sql += " and user_id=?"
        args.append(int(user_id))
    else:
        sql += " and user_id=?"
        args.append(user["id"])
    if before:
        sql += " and id<?"
        args.append(before)
    if purpose:
        sql += " and purpose=?"
        args.append(purpose)
    rows = s.db.all(sql + " order by id desc limit ?", tuple(args + [limit]))
    takes = {}
    ids = [r["take_id"] for r in rows if r["take_id"]]
    if ids:
        for t in s.db.all(f"select * from takes where id in ({','.join('?' * len(ids))})", tuple(ids)):
            takes[t["id"]] = take_view(t)
    voices = {v["id"]: v["name"] for v in s.db.all("select id, name from voices")}
    people = {u["id"]: u["display_name"] for u in s.db.all("select id, display_name from users")}
    out = []
    for r in rows:
        d = request_view(s, r)
        d["take"] = takes.get(r["take_id"])
        d["voice_name"] = voices.get(r["voice_id"])
        d["user_id"] = r["user_id"]
        d["user_name"] = people.get(r["user_id"])
        out.append(d)
    return {"requests": out}


@router.get("/requests/{request_id}")
def get_request(request_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    r = s.db.one("select * from synth_requests where id=? and user_id=?", (request_id, user["id"]))
    if r is None:
        raise HTTPException(404, "Не найдено")
    d = request_view(s, r, queue_positions(s))
    if r["take_id"]:
        d["take"] = take_view(s.db.one("select * from takes where id=?", (r["take_id"],)))
    return {"request": d}


@router.post("/requests/{request_id}/cancel")
def cancel(request_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    try:
        s.cancel_request(user, request_id)
    except StudioError as e:
        raise err(e)
    return {"ok": True}


# ---------- takes ----------

def take_view(t: sqlite3.Row | None) -> dict[str, Any] | None:
    if t is None:
        return None
    return {"id": t["id"], "kind": t["kind"], "duration_ms": t["duration_ms"], "created_at": t["created_at"], "text": t["text"][:300],
            "voice_id": t["voice_id"], "mood": t["mood"], "params": json.loads(t["params_json"] or "{}"), "keep": bool(t["keep"]),
            "deleted": t["deleted_at"] is not None, "line_id": t["line_id"]}


class PinIn(BaseModel):
    name: str | None = Field(None, max_length=80)


@router.post("/takes/{take_id}/pin")
def pin_take(take_id: int, body: PinIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    """Turn a take into a sample voice. A voice described in words sounds different on every run;
    cloning from one take the user liked keeps it the same. The take's text is known exactly, so the
    new voice gets a precise transcript and can use VoxCPM2's Hi-Fi cloning."""
    t = s.db.one("select * from takes where id=?", (take_id,))
    if not can_access_take(s, user, t):
        raise HTTPException(404, "Запись не найдена")
    jobs = s.db.all("select payload_json, result_json from jobs where request_id=? and kind='synth' order by chunk_index",
                    (t["request_id"],)) if t["request_id"] else []
    if not jobs:
        raise HTTPException(400, "Для этой записи не сохранилось, какой текст звучал. Озвучьте фразу ещё раз и закрепите новую запись")
    spoken = json.loads(jobs[0]["payload_json"])["text"]
    # A long take was voiced in parts; the first part alone, with its exact text, makes the sample.
    first_ms = (json.loads(jobs[0]["result_json"] or "{}").get("duration_ms") if len(jobs) > 1 else None)
    try:
        s.ensure_space()
    except StudioError as e:
        raise err(e)
    tmp = s.settings.audio_dir / "incoming" / f"pin-{uuid.uuid4().hex}.wav"
    try:
        info = audio.cut_wav(s.path(t["audio_path"]), tmp, first_ms)
    except (audio.AudioError, OSError) as e:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, "Не удалось прочитать запись") from e
    if info.duration_ms < 3000:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, "Запись короче 3 секунд. Для образца озвучьте фразу на 5–20 секунд и закрепите её")
    if info.duration_ms > 60000:
        tmp.unlink(missing_ok=True)
        raise HTTPException(400, "Первая часть записи длиннее минуты. Для образца озвучьте фразу на 5–20 секунд")
    source = s.db.one("select * from voices where id=?", (t["voice_id"],)) if t["voice_id"] else None
    name = (body.name or "").strip() or f"{source['name'] if source else 'Голос'} · закреплён"
    description = (source["description"] if source and source["kind"] == "design" else None)
    vid = s.db.run("insert into voices(owner_id,kind,name,language,description,shared,consent,status,transcript,created_at)"
                   " values(?,'sample',?,?,?,0,1,'ready',?,?)",
                   (user["id"], name[:80], (source["language"] if source else None) or "ru", description, spoken, now()))
    vdir = s.settings.audio_dir / "samples" / str(vid)
    vdir.mkdir(parents=True, exist_ok=True)
    sha = audio.sha256_file(tmp)
    final = vdir / f"{sha}.wav"
    shutil.move(tmp, final)
    s.db.run("update voices set sample_path=?, sample_sha256=?, sample_bytes=?, duration_ms=? where id=?",
             (s.rel(final), sha, final.stat().st_size, info.duration_ms, vid))
    return {"voice": voice_view(s.db.one("select * from voices where id=?", (vid,)), user)}


def can_access_take(s: Studio, user: sqlite3.Row, t: sqlite3.Row | None) -> bool:
    if t is None or t["deleted_at"] is not None:
        return False
    if t["user_id"] == user["id"] or user["role"] == "admin":
        return True
    if t["project_id"]:
        from .routes_projects import project_role
        return project_role(s, user, t["project_id"]) is not None
    return False


def audio_response(s: Studio, rel: str, fmt: str, download: bool, name: str):
    wav = s.path(rel)
    if not wav.exists():
        raise HTTPException(404, "Файл не найден")
    disposition = "attachment" if download else "inline"
    if fmt == "mp3":
        mp3 = wav.with_suffix(".mp3")
        if not mp3.exists():
            try:
                audio.to_mp3(s.settings.ffmpeg, wav, mp3)
            except audio.AudioError as e:
                raise HTTPException(503, f"MP3 недоступен: {e}")
        return FileResponse(mp3, media_type="audio/mpeg", filename=f"{name}.mp3", content_disposition_type=disposition)
    return FileResponse(wav, media_type="audio/wav", filename=f"{name}.wav", content_disposition_type=disposition)


@router.get("/takes/{take_id}/audio")
async def take_audio(take_id: int, format: str = Query("wav", pattern="^(wav|mp3)$"), download: bool = False,
                     user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    t = s.db.one("select * from takes where id=?", (take_id,))
    if not can_access_take(s, user, t):
        raise HTTPException(404, "Запись не найдена")
    return await run_in_threadpool(audio_response, s, t["audio_path"], format, download, f"ozvuchka-{take_id}")


class TakePatch(BaseModel):
    keep: bool | None = None


@router.patch("/takes/{take_id}")
def patch_take(take_id: int, body: TakePatch, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    t = s.db.one("select * from takes where id=?", (take_id,))
    if not can_access_take(s, user, t):
        raise HTTPException(404, "Запись не найдена")
    if body.keep is not None:
        s.db.run("update takes set keep=? where id=?", (int(body.keep), take_id))
    return {"take": take_view(s.db.one("select * from takes where id=?", (take_id,)))}


@router.delete("/takes/{take_id}")
def delete_take(take_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    t = s.db.one("select * from takes where id=?", (take_id,))
    if not can_access_take(s, user, t):
        raise HTTPException(404, "Запись не найдена")
    with s.db.tx() as c:
        c.execute("update takes set deleted_at=? where id=?", (now(), take_id))
        c.execute("update lines set selected_take_id=(select id from takes where line_id=lines.id and deleted_at is null order by id desc limit 1) where selected_take_id=?", (take_id,))
    s.remove_file(t["audio_path"])
    return {"ok": True}


# ---------- dictionary ----------

class DictIn(BaseModel):
    word: str = Field(min_length=1, max_length=100)
    replacement: str = Field(min_length=1, max_length=200)
    note: str | None = Field(None, max_length=200)
    project_id: int | None = None


def _dict_view(r: sqlite3.Row) -> dict[str, Any]:
    return {k: r[k] for k in ("id", "word", "replacement", "note", "project_id", "created_at")}


def _check_dict_project(s: Studio, user: sqlite3.Row, project_id: int | None, write: bool) -> None:
    if project_id is None:
        return
    from .routes_projects import project_role
    role = project_role(s, user, project_id)
    if role is None or (write and role == "listener"):
        raise HTTPException(404, "Проект не найден")


@router.get("/dictionary")
def list_dictionary(project_id: int | None = None, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    personal = s.db.all("select * from dictionary where owner_id=? and project_id is null order by word collate nocase", (user["id"],))
    project = []
    if project_id is not None:
        _check_dict_project(s, user, project_id, False)
        project = s.db.all("select * from dictionary where project_id=? order by word collate nocase", (project_id,))
    return {"personal": [_dict_view(r) for r in personal], "project": [_dict_view(r) for r in project]}


@router.post("/dictionary")
def add_dictionary(body: DictIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    _check_dict_project(s, user, body.project_id, True)
    did = s.db.run("insert into dictionary(owner_id,project_id,word,replacement,note,created_at) values(?,?,?,?,?,?)",
                   (user["id"], body.project_id, body.word.strip(), body.replacement.strip(), body.note, now()))
    return {"entry": _dict_view(s.db.one("select * from dictionary where id=?", (did,)))}


def _dict_entry(s: Studio, user: sqlite3.Row, entry_id: int) -> sqlite3.Row:
    r = s.db.one("select * from dictionary where id=?", (entry_id,))
    if r is None:
        raise HTTPException(404, "Нет такой записи")
    if r["project_id"] is None:
        if r["owner_id"] != user["id"]:
            raise HTTPException(404, "Нет такой записи")
    else:
        _check_dict_project(s, user, r["project_id"], True)
    return r


@router.patch("/dictionary/{entry_id}")
def patch_dictionary(entry_id: int, body: DictIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    _dict_entry(s, user, entry_id)
    s.db.run("update dictionary set word=?, replacement=?, note=? where id=?", (body.word.strip(), body.replacement.strip(), body.note, entry_id))
    return {"entry": _dict_view(s.db.one("select * from dictionary where id=?", (entry_id,)))}


@router.delete("/dictionary/{entry_id}")
def delete_dictionary(entry_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    _dict_entry(s, user, entry_id)
    s.db.run("delete from dictionary where id=?", (entry_id,))
    return {"ok": True}


class PreviewIn(BaseModel):
    text: str = Field(max_length=50_000)
    project_id: int | None = None


@router.post("/dictionary/preview")
def dictionary_preview(body: PreviewIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    if body.project_id is not None:
        _check_dict_project(s, user, body.project_id, False)
    with s.db.conn() as c:
        entries = s.dictionary_entries(c, user["id"], body.project_id)
    return {"text": apply_dictionary(body.text, entries)}
