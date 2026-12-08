"""Projects: lines, versions (takes), joining the whole record, sharing and the Codex assistant."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import audio
from .codex import CodexError, CodexService
from .core import Studio, StudioError, clean_params
from .db import now
from .deps import admin_user, current_user, studio
from .routes_studio import audio_response, err, request_view, take_view

router = APIRouter(prefix="/api", tags=["projects"])
log = logging.getLogger("studio.projects")


def project_role(s: Studio, user: sqlite3.Row, project_id: int) -> str | None:
    p = s.db.one("select owner_id from projects where id=? and deleted_at is null", (project_id,))
    if p is None:
        return None
    if p["owner_id"] == user["id"]:
        return "owner"
    m = s.db.one("select role from project_members where project_id=? and user_id=?", (project_id, user["id"]))
    if m:
        return m["role"]
    # The admin can open and listen to every project.
    return "listener" if user["role"] == "admin" else None


def require_role(s: Studio, user: sqlite3.Row, project_id: int, need: str = "listener") -> str:
    role = project_role(s, user, project_id)
    order = {"listener": 0, "editor": 1, "owner": 2}
    if role is None:
        raise HTTPException(404, "Проект не найден")
    if order[role] < order[need]:
        raise HTTPException(403, "Недостаточно прав в этом проекте")
    return role


def project_view(p: sqlite3.Row) -> dict[str, Any]:
    return {"id": p["id"], "title": p["title"], "voice_id": p["voice_id"], "mood": p["mood"], "pause_ms": p["pause_ms"],
            "params": json.loads(p["params_json"] or "{}"),
            "created_at": p["created_at"], "updated_at": p["updated_at"], "owner_id": p["owner_id"]}


def touch(s: Studio, project_id: int) -> None:
    s.db.run("update projects set updated_at=? where id=?", (now(), project_id))


# ---------- projects ----------

@router.get("/projects")
def list_projects(user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    is_admin = 1 if user["role"] == "admin" else 0
    rows = s.db.all(
        "select p.*, u.display_name owner_name, (select count(*) from lines l where l.project_id=p.id) n_lines,"
        " (select count(*) from lines l where l.project_id=p.id and l.selected_take_id is not null) n_ready,"
        " case when p.owner_id=? then 'owner' else coalesce((select role from project_members m where m.project_id=p.id and m.user_id=?), 'listener') end role"
        " from projects p join users u on u.id=p.owner_id where p.deleted_at is null and (? or p.owner_id=? or exists(select 1 from project_members m where m.project_id=p.id and m.user_id=?))"
        " order by p.owner_id!=?, p.updated_at desc", (user["id"], user["id"], is_admin, user["id"], user["id"], user["id"]))
    return {"projects": [dict(project_view(r), n_lines=r["n_lines"], n_ready=r["n_ready"], role=r["role"], owner_name=r["owner_name"]) for r in rows]}


class ProjectIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    voice_id: int | None = None
    mood: str | None = Field(None, max_length=300)
    text: str | None = Field(None, max_length=100_000)


def split_script(text: str) -> list[str]:
    """One line per non-empty paragraph line of the pasted script."""
    return [ln.strip() for ln in (text or "").splitlines() if ln.strip()]


@router.post("/projects")
def create_project(body: ProjectIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    if body.voice_id is not None:
        v = s.db.one("select * from voices where id=?", (body.voice_id,))
        if not s.voice_visible(user, v):
            raise HTTPException(400, "Голос не найден")
    t = now()
    with s.db.tx() as c:
        pid = c.execute("insert into projects(owner_id,title,voice_id,mood,created_at,updated_at) values(?,?,?,?,?,?)",
                        (user["id"], body.title.strip(), body.voice_id, body.mood, t, t)).lastrowid
        for i, line in enumerate(split_script(body.text or "")[:2000]):
            c.execute("insert into lines(project_id,position,text,updated_at) values(?,?,?,?)", (pid, float(i + 1), line[:5000], t))
    return {"project": project_view(s.db.one("select * from projects where id=?", (pid,)))}


@router.get("/projects/{project_id}")
def get_project(project_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    role = require_role(s, user, project_id)
    p = s.db.one("select * from projects where id=?", (project_id,))
    lines = s.db.all("select * from lines where project_id=? order by position", (project_id,))
    takes = s.db.all("select * from takes where project_id=? and line_id is not null and deleted_at is null order by id desc", (project_id,))
    by_line: dict[int, list[dict[str, Any]]] = {}
    for t in takes:
        by_line.setdefault(t["line_id"], []).append(take_view(t))
    active = s.db.all("select * from synth_requests where project_id=? and status in ('queued','running') order by id", (project_id,))
    active_by_line = {r["line_id"]: request_view(s, r) for r in active}
    failed = s.db.all("select r.* from synth_requests r where r.project_id=? and r.status='failed' and r.id=(select max(id) from synth_requests r2 where r2.line_id=r.line_id)", (project_id,))
    failed_by_line = {r["line_id"]: r["error"] for r in failed}
    renders = s.db.all("select * from renders where project_id=? and deleted_at is null order by id desc limit 10", (project_id,))
    members = s.db.all("select u.id, u.login, u.display_name, m.role from project_members m join users u on u.id=m.user_id where m.project_id=?", (project_id,))
    owner = s.db.one("select id, login, display_name from users where id=?", (p["owner_id"],))
    return {
        "project": project_view(p),
        "role": role,
        "owner": dict(owner),
        "members": [dict(m) for m in members],
        "lines": [{
            "id": ln["id"], "position": ln["position"], "text": ln["text"], "voice_id": ln["voice_id"], "mood": ln["mood"],
            "params": json.loads(ln["params_json"] or "{}"), "pause_after_ms": ln["pause_after_ms"],
            "selected_take_id": ln["selected_take_id"], "takes": by_line.get(ln["id"], []),
            "active": active_by_line.get(ln["id"]), "error": failed_by_line.get(ln["id"]) if ln["id"] not in active_by_line else None,
        } for ln in lines],
        "renders": [{"id": r["id"], "duration_ms": r["duration_ms"], "created_at": r["created_at"], "lines": len(json.loads(r["take_ids_json"]))} for r in renders],
    }


class ProjectPatch(BaseModel):
    title: str | None = Field(None, max_length=120)
    voice_id: int | None = None
    mood: str | None = Field(None, max_length=300)
    pause_ms: int | None = Field(None, ge=0, le=10000)
    params: dict[str, Any] | None = None


@router.patch("/projects/{project_id}")
def patch_project(project_id: int, body: ProjectPatch, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "editor")
    data = body.model_dump(exclude_unset=True)
    if "voice_id" in data and data["voice_id"] is not None:
        if not s.voice_visible(user, s.db.one("select * from voices where id=?", (data["voice_id"],))):
            raise HTTPException(400, "Голос не найден")
    with s.db.tx() as c:
        for field, value in data.items():
            if field == "params":
                c.execute("update projects set params_json=? where id=?", (json.dumps(clean_params(value)), project_id))
            else:
                c.execute(f"update projects set {field}=? where id=?", (value.strip() if isinstance(value, str) else value, project_id))
        c.execute("update projects set updated_at=? where id=?", (now(), project_id))
    return {"project": project_view(s.db.one("select * from projects where id=?", (project_id,)))}


@router.delete("/projects/{project_id}")
def delete_project(project_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "owner")
    s.db.run("update projects set deleted_at=? where id=?", (now(), project_id))
    return {"ok": True}


class MemberIn(BaseModel):
    login: str
    role: str = "editor"


@router.post("/projects/{project_id}/members")
def add_member(project_id: int, body: MemberIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "owner")
    if body.role not in ("editor", "listener"):
        raise HTTPException(400, "Роль: editor или listener")
    u = s.db.one("select id from users where login=? and disabled=0", (body.login.strip(),))
    if u is None or u["id"] == user["id"]:
        raise HTTPException(404, "Нет такого пользователя")
    s.db.run("insert into project_members(project_id,user_id,role) values(?,?,?) on conflict(project_id,user_id) do update set role=excluded.role",
             (project_id, u["id"], body.role))
    return {"ok": True}


@router.delete("/projects/{project_id}/members/{user_id}")
def remove_member(project_id: int, user_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "owner")
    s.db.run("delete from project_members where project_id=? and user_id=?", (project_id, user_id))
    return {"ok": True}


# ---------- lines ----------

class LineIn(BaseModel):
    text: str = Field(min_length=1, max_length=5000)
    after_line_id: int | None = None
    voice_id: int | None = None
    mood: str | None = Field(None, max_length=300)


def position_after(c: sqlite3.Connection, project_id: int, after_line_id: int | None) -> float:
    if after_line_id is None:
        row = c.execute("select max(position) m from lines where project_id=?", (project_id,)).fetchone()
        return (row["m"] or 0) + 1
    row = c.execute("select position from lines where id=? and project_id=?", (after_line_id, project_id)).fetchone()
    if row is None:
        raise HTTPException(400, "Нет такой реплики")
    nxt = c.execute("select min(position) m from lines where project_id=? and position>?", (project_id, row["position"])).fetchone()
    return (row["position"] + nxt["m"]) / 2 if nxt["m"] is not None else row["position"] + 1


@router.post("/projects/{project_id}/lines")
def add_line(project_id: int, body: LineIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "editor")
    with s.db.tx() as c:
        pos = position_after(c, project_id, body.after_line_id)
        lid = c.execute("insert into lines(project_id,position,text,voice_id,mood,updated_at) values(?,?,?,?,?,?)",
                        (project_id, pos, body.text.strip(), body.voice_id, body.mood, now())).lastrowid
    touch(s, project_id)
    return {"line_id": lid}


class ImportIn(BaseModel):
    text: str = Field(max_length=100_000)
    replace: bool = False


@router.post("/projects/{project_id}/import")
def import_lines(project_id: int, body: ImportIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "editor")
    lines = split_script(body.text)[:2000]
    with s.db.tx() as c:
        if body.replace:
            c.execute("delete from lines where project_id=?", (project_id,))
        start = (c.execute("select max(position) m from lines where project_id=?", (project_id,)).fetchone()["m"] or 0)
        for i, ln in enumerate(lines):
            c.execute("insert into lines(project_id,position,text,updated_at) values(?,?,?,?)", (project_id, start + i + 1, ln[:5000], now()))
    touch(s, project_id)
    return {"added": len(lines)}


def _line(s: Studio, user: sqlite3.Row, line_id: int, need: str = "editor") -> sqlite3.Row:
    ln = s.db.one("select * from lines where id=?", (line_id,))
    if ln is None:
        raise HTTPException(404, "Реплика не найдена")
    require_role(s, user, ln["project_id"], need)
    return ln


class LinePatch(BaseModel):
    text: str | None = Field(None, min_length=1, max_length=5000)
    voice_id: int | None = None
    mood: str | None = Field(None, max_length=300)
    params: dict[str, Any] | None = None
    pause_after_ms: int | None = Field(None, ge=0, le=10000)
    selected_take_id: int | None = None
    move: str | None = Field(None, pattern="^(up|down)$")


@router.patch("/lines/{line_id}")
def patch_line(line_id: int, body: LinePatch, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    ln = _line(s, user, line_id)
    data = body.model_dump(exclude_unset=True)
    with s.db.tx() as c:
        if "voice_id" in data and data["voice_id"] is not None:
            if not s.voice_visible(user, c.execute("select * from voices where id=?", (data["voice_id"],)).fetchone()):
                raise HTTPException(400, "Голос не найден")
        if "selected_take_id" in data and data["selected_take_id"] is not None:
            t = c.execute("select id from takes where id=? and line_id=? and deleted_at is null", (data["selected_take_id"], line_id)).fetchone()
            if t is None:
                raise HTTPException(400, "Нет такой версии")
        for field in ("text", "voice_id", "mood", "pause_after_ms", "selected_take_id"):
            if field in data:
                value = data[field]
                c.execute(f"update lines set {field}=? where id=?", (value.strip() if isinstance(value, str) else value, line_id))
        if "params" in data:
            c.execute("update lines set params_json=? where id=?", (json.dumps(clean_params(data["params"])), line_id))
        if data.get("move"):
            op, order = (">", "asc") if data["move"] == "down" else ("<", "desc")
            other = c.execute(f"select id, position from lines where project_id=? and position {op} ? order by position {order} limit 1",
                              (ln["project_id"], ln["position"])).fetchone()
            if other:
                c.execute("update lines set position=? where id=?", (other["position"], line_id))
                c.execute("update lines set position=? where id=?", (ln["position"], other["id"]))
        c.execute("update lines set updated_at=? where id=?", (now(), line_id))
    touch(s, ln["project_id"])
    return {"ok": True}


@router.delete("/lines/{line_id}")
def delete_line(line_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    ln = _line(s, user, line_id)
    for r in s.db.all("select id from synth_requests where line_id=? and status in ('queued','running')", (line_id,)):
        try:
            s.cancel_request(s.db.one("select * from users where id=(select user_id from synth_requests where id=?)", (r["id"],)), r["id"])
        except StudioError:
            pass
    s.db.run("delete from lines where id=?", (line_id,))
    touch(s, ln["project_id"])
    return {"ok": True}


def synth_line(s: Studio, user: sqlite3.Row, p: sqlite3.Row, ln: sqlite3.Row, params: dict[str, Any] | None = None) -> int:
    """Project settings, overridden by the line's, then by this call's. A new version gets a fresh random seed unless
    the line (or the call) pins one, so re-synthesis gives a different, reproducible take."""
    project_params = json.loads(p["params_json"] or "{}")
    project_params.pop("seed", None)
    merged = {**project_params, **json.loads(ln["params_json"] or "{}"), **(params or {})}
    return s.create_request(user, "line", ln["text"], ln["voice_id"] or p["voice_id"], ln["mood"] or p["mood"], merged,
                            project_id=p["id"], line_id=ln["id"])


class LineSynthIn(BaseModel):
    params: dict[str, Any] | None = None


@router.post("/lines/{line_id}/synth")
def synth_one(line_id: int, body: LineSynthIn | None = None, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    ln = _line(s, user, line_id)
    p = s.db.one("select * from projects where id=?", (ln["project_id"],))
    try:
        rid = synth_line(s, user, p, ln, body.params if body else None)
    except StudioError as e:
        raise err(e)
    return {"request_id": rid}


class ProjectSynthIn(BaseModel):
    line_ids: list[int] | None = None
    only_missing: bool = True


@router.post("/projects/{project_id}/synth")
def synth_project(project_id: int, body: ProjectSynthIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "editor")
    return {"queued": queue_lines(s, user, project_id, body.line_ids, body.only_missing)}


def queue_lines(s: Studio, user: sqlite3.Row, project_id: int, line_ids: list[int] | None, only_missing: bool) -> int:
    p = s.db.one("select * from projects where id=?", (project_id,))
    lines = s.db.all("select * from lines where project_id=? order by position", (project_id,))
    busy = {r["line_id"] for r in s.db.all("select line_id from synth_requests where project_id=? and status in ('queued','running')", (project_id,))}
    queued = 0
    for ln in lines:
        if line_ids is not None and ln["id"] not in line_ids:
            continue
        if ln["id"] in busy or (only_missing and ln["selected_take_id"]):
            continue
        try:
            synth_line(s, user, p, ln)
        except StudioError as e:
            if queued == 0:
                raise err(e)
            break
        queued += 1
    return queued


# ---------- the whole record ----------

@router.post("/projects/{project_id}/render")
async def render(project_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "editor")
    p = s.db.one("select * from projects where id=?", (project_id,))
    lines = s.db.all("select l.*, t.audio_path from lines l left join takes t on t.id=l.selected_take_id and t.deleted_at is null where l.project_id=? order by l.position", (project_id,))
    if not lines:
        raise HTTPException(400, "В проекте нет реплик")
    missing = [i + 1 for i, ln in enumerate(lines) if not ln["audio_path"]]
    if missing:
        listed = ", ".join(map(str, missing[:10])) + ("…" if len(missing) > 10 else "")
        raise HTTPException(400, f"Не озвучены реплики: {listed}")
    try:
        s.ensure_space()
    except StudioError as e:
        raise err(e)
    rid = s.db.run("insert into renders(project_id,user_id,audio_path,audio_bytes,take_ids_json,created_at) values(?,?,'',0,?,?)",
                   (project_id, user["id"], json.dumps([ln["selected_take_id"] for ln in lines]), now()))
    dest = s.settings.audio_dir / "renders" / f"{rid}.wav"
    parts = [(s.path(ln["audio_path"]), ln["pause_after_ms"] if ln["pause_after_ms"] is not None else p["pause_ms"]) for ln in lines]
    try:
        info = await run_in_threadpool(audio.concat_wavs, parts, dest, s.settings.ffmpeg)
    except audio.AudioError as e:
        s.db.run("delete from renders where id=?", (rid,))
        raise HTTPException(500, f"Не удалось собрать запись: {e}")
    s.db.run("update renders set audio_path=?, audio_bytes=?, duration_ms=? where id=?", (s.rel(dest), dest.stat().st_size, info.duration_ms, rid))
    touch(s, project_id)
    return {"render": {"id": rid, "duration_ms": info.duration_ms}}


def _render(s: Studio, user: sqlite3.Row, render_id: int, need: str = "listener") -> sqlite3.Row:
    r = s.db.one("select * from renders where id=? and deleted_at is null", (render_id,))
    if r is None or not r["audio_path"]:
        raise HTTPException(404, "Запись не найдена")
    require_role(s, user, r["project_id"], need)
    return r


@router.get("/renders/{render_id}/audio")
async def render_audio(render_id: int, format: str = Query("wav", pattern="^(wav|mp3)$"), download: bool = False,
                       user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    r = _render(s, user, render_id)
    title = s.db.one("select title from projects where id=?", (r["project_id"],))["title"]
    safe = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in title).strip()[:60] or "zapis"
    return await run_in_threadpool(audio_response, s, r["audio_path"], format, download, f"{safe}-{render_id}")


@router.delete("/renders/{render_id}")
def delete_render(render_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    r = _render(s, user, render_id, "editor")
    s.db.run("update renders set deleted_at=? where id=?", (now(), render_id))
    s.remove_file(r["audio_path"])
    return {"ok": True}


# ---------- Codex assistant ----------

def codex_service(request: Request) -> CodexService:
    return request.app.state.codex


def codex_choice(s: Studio, models: list[dict[str, Any]]) -> tuple[str | None, str | None]:
    """The model and effort everyone uses: the admin's choice, else STUDIO_CODEX_*, else the Codex default."""
    saved = {r["key"]: r["value"] for r in s.db.all("select key, value from meta where key in ('codex_model','codex_effort')")}
    ids = [m["id"] for m in models]
    fallback = next((m["id"] for m in models if m.get("default")), ids[0] if ids else None)
    model = saved.get("codex_model") or s.settings.codex_default_model or fallback
    if ids and model not in ids:
        model = fallback
    effort = saved.get("codex_effort") or s.settings.codex_default_effort or None
    info = next((m for m in models if m["id"] == model), None)
    if info and info.get("efforts") and effort not in info["efforts"]:
        effort = info.get("default_effort") or info["efforts"][0]
    return model, effort


@router.get("/codex/status")
async def codex_status(user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio), c: CodexService = Depends(codex_service)):
    if not (c.available and user["codex_enabled"]):
        return {"enabled": False, "reason": "Модель выключена для вашего аккаунта" if c.available else "Codex не установлен на сервере"}
    try:
        account = await c.account()
        models = await c.models()
    except (CodexError, asyncio.TimeoutError) as e:
        return {"enabled": True, "ready": False, "reason": f"Codex недоступен: {e}", "models": []}
    if not account["signed_in"]:
        return {"enabled": True, "ready": False, "reason": "Владелец ещё не выполнил вход в Codex на сервере", "models": models}
    model, effort = codex_choice(s, models)
    return {"enabled": True, "ready": True, "plan": account.get("plan"), "models": models,
            "model": model, "effort": effort, "can_choose": user["role"] == "admin"}


class CodexChoiceIn(BaseModel):
    model: str = Field(min_length=1, max_length=100)
    effort: str = Field(min_length=1, max_length=20)


@router.post("/admin/codex")
async def set_codex_choice(body: CodexChoiceIn, user: sqlite3.Row = Depends(admin_user), s: Studio = Depends(studio),
                           c: CodexService = Depends(codex_service)):
    """Only the admin picks the model and the reasoning effort; the choice applies to everyone."""
    try:
        models = await c.models() if c.available else []
    except (CodexError, asyncio.TimeoutError):
        models = []
    if models:
        info = next((m for m in models if m["id"] == body.model), None)
        if info is None:
            raise HTTPException(400, "Нет такой модели")
        if info.get("efforts") and body.effort not in info["efforts"]:
            raise HTTPException(400, "Эта модель не поддерживает такой уровень")
    with s.db.tx() as conn:
        for key, value in (("codex_model", body.model), ("codex_effort", body.effort)):
            conn.execute("insert into meta(key,value) values(?,?) on conflict(key) do update set value=excluded.value", (key, value))
    return {"model": body.model, "effort": body.effort}


def message_view(m: sqlite3.Row) -> dict[str, Any]:
    return {"id": m["id"], "role": m["role"], "status": m["status"], "text": m["text"],
            "operations": json.loads(m["operations_json"]) if m["operations_json"] else [],
            "applied_at": m["applied_at"], "model": m["model"], "effort": m["effort"], "created_at": m["created_at"]}


@router.get("/projects/{project_id}/codex")
def codex_messages(project_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id)
    rows = s.db.all("select * from codex_messages where project_id=? order by id desc limit 100", (project_id,))
    return {"messages": [message_view(m) for m in reversed(rows)]}


def project_context(s: Studio, user: sqlite3.Row, project_id: int) -> str:
    p = s.db.one("select * from projects where id=?", (project_id,))
    voices = s.db.all("select * from voices where deleted_at is null and (owner_id=? or shared=1) order by id", (user["id"],))
    vname = {v["id"]: v["name"] for v in voices}
    lines = s.db.all("select * from lines where project_id=? order by position", (project_id,))
    with s.db.conn() as c:
        dict_rows = c.execute("select word, replacement from dictionary where project_id=?", (project_id,)).fetchall()
    out = [f"Проект «{p['title']}». Голос по умолчанию: {vname.get(p['voice_id'], 'не выбран')} (voice_id {p['voice_id']}). Подача по умолчанию: {p['mood'] or 'не задана'}."]
    out.append("Голоса: " + "; ".join(f"{v['id']} — {v['name']}" + (f" ({v['description']})" if v["description"] else "") for v in voices) if voices else "Голосов пока нет.")
    if dict_rows:
        out.append("Словарь проекта: " + "; ".join(f"{d['word']} → {d['replacement']}" for d in dict_rows))
    if lines:
        out.append("Реплики (line_id, голос, подача, озвучена ли):")
        budget = 60_000
        for ln in lines:
            row = f"#{ln['id']} [{vname.get(ln['voice_id'], 'по умолчанию')}; {ln['mood'] or 'подача по умолчанию'}; {'озвучена' if ln['selected_take_id'] else 'не озвучена'}] {ln['text']}"
            budget -= len(row)
            if budget < 0:
                out.append("… (дальше реплики не поместились)")
                break
            out.append(row)
    else:
        out.append("Реплик пока нет.")
    return "\n".join(out)


class CodexIn(BaseModel):
    message: str = Field(min_length=1, max_length=20_000)


@router.post("/projects/{project_id}/codex")
async def codex_ask(project_id: int, body: CodexIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio),
                    c: CodexService = Depends(codex_service)):
    require_role(s, user, project_id, "editor")
    if not (c.available and user["codex_enabled"]):
        raise HTTPException(403, "Модель выключена для вашего аккаунта")
    if s.db.one("select 1 from codex_messages where project_id=? and status='pending'", (project_id,)):
        raise HTTPException(409, "Модель ещё отвечает на прошлое сообщение")
    p = s.db.one("select * from projects where id=?", (project_id,))
    try:
        models = await c.models()
    except (CodexError, asyncio.TimeoutError):
        models = []
    model, effort = codex_choice(s, models)
    s.db.run("insert into codex_messages(project_id,user_id,role,text,created_at) values(?,?,'user',?,?)", (project_id, user["id"], body.message, now()))
    mid = s.db.run("insert into codex_messages(project_id,role,status,text,model,effort,created_at) values(?, 'assistant','pending','',?,?,?)",
                   (project_id, model, effort, now()))
    prompt = f"[Состояние проекта]\n{project_context(s, user, project_id)}\n\n[Сообщение пользователя {user['display_name']}]\n{body.message}"

    async def run() -> None:
        try:
            thread_id, parsed = await c.turn(p["codex_thread_id"], prompt, model, effort)
            s.db.run("update projects set codex_thread_id=? where id=?", (thread_id, project_id))
            s.db.run("update codex_messages set status='done', text=?, operations_json=? where id=?",
                     (str(parsed.get("reply") or "")[:20000], json.dumps(parsed.get("operations") or [], ensure_ascii=False)[:100000], mid))
        except Exception as e:  # noqa: BLE001
            log.warning("codex turn failed for project %s: %s", project_id, e)
            s.db.run("update codex_messages set status='error', text=? where id=?", (f"Не получилось: {e}"[:2000], mid))

    task = asyncio.create_task(run())
    s.background_tasks.add(task)
    task.add_done_callback(s.background_tasks.discard)
    return {"message_id": mid}


@router.post("/projects/{project_id}/codex/reset")
def codex_reset(project_id: int, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "editor")
    s.db.run("update projects set codex_thread_id=null where id=?", (project_id,))
    s.db.run("delete from codex_messages where project_id=? and status!='pending'", (project_id,))
    return {"ok": True}


class ApplyIn(BaseModel):
    indices: list[int] | None = None
    synthesize_changed: bool = False


@router.post("/projects/{project_id}/codex/{message_id}/apply")
def codex_apply(project_id: int, message_id: int, body: ApplyIn, user: sqlite3.Row = Depends(current_user), s: Studio = Depends(studio)):
    require_role(s, user, project_id, "editor")
    m = s.db.one("select * from codex_messages where id=? and project_id=? and role='assistant' and status='done'", (message_id, project_id))
    if m is None:
        raise HTTPException(404, "Предложение не найдено")
    if m["applied_at"]:
        raise HTTPException(409, "Это предложение уже применено")
    ops = json.loads(m["operations_json"] or "[]")
    chosen = [op for i, op in enumerate(ops) if body.indices is None or i in body.indices]
    summary = apply_operations(s, user, project_id, chosen, body.synthesize_changed)
    s.db.run("update codex_messages set applied_at=? where id=?", (now(), message_id))
    touch(s, project_id)
    return summary


def apply_operations(s: Studio, user: sqlite3.Row, project_id: int, ops: list[dict[str, Any]], synthesize_changed: bool) -> dict[str, Any]:
    changed: list[int] = []
    to_synth: set[int] = set()
    synth_all_changed = synthesize_changed
    skipped: list[str] = []
    last_insert: dict[Any, int] = {}
    with s.db.tx() as c:
        def line_ok(line_id: Any) -> bool:
            return isinstance(line_id, int) and c.execute("select 1 from lines where id=? and project_id=?", (line_id, project_id)).fetchone() is not None

        def voice_ok(voice_id: Any) -> bool:
            return voice_id is None or s.voice_visible(user, c.execute("select * from voices where id=?", (voice_id,)).fetchone())

        for op in ops:
            kind = op.get("op")
            if kind == "edit_line":
                if not line_ok(op.get("line_id")) or not voice_ok(op.get("voice_id")):
                    skipped.append(f"правка реплики {op.get('line_id')}")
                    continue
                for field in ("text", "mood", "voice_id"):
                    if op.get(field) is not None:
                        value = op[field].strip() if isinstance(op[field], str) else op[field]
                        if field == "text" and not value:
                            continue
                        c.execute(f"update lines set {field}=?, updated_at=? where id=?", (value, now(), op["line_id"]))
                changed.append(op["line_id"])
            elif kind == "insert_line":
                text = (op.get("text") or "").strip()
                anchor = op.get("after_line_id")
                if not text or (anchor is not None and not line_ok(anchor)) or not voice_ok(op.get("voice_id")):
                    skipped.append("новая реплика")
                    continue
                after = last_insert.get(anchor, anchor)
                pos = position_after(c, project_id, after)
                lid = c.execute("insert into lines(project_id,position,text,voice_id,mood,updated_at) values(?,?,?,?,?,?)",
                                (project_id, pos, text[:5000], op.get("voice_id"), (op.get("mood") or None), now())).lastrowid
                last_insert[anchor] = lid
                changed.append(lid)
            elif kind == "delete_line":
                if line_ok(op.get("line_id")):
                    c.execute("delete from lines where id=?", (op["line_id"],))
                else:
                    skipped.append(f"удаление реплики {op.get('line_id')}")
            elif kind == "set_dictionary":
                word, repl = (op.get("word") or "").strip(), (op.get("replacement") or "").strip()
                if not word or not repl:
                    skipped.append("словарь")
                    continue
                existing = c.execute("select id from dictionary where project_id=? and word=? collate nocase", (project_id, word)).fetchone()
                if existing:
                    c.execute("update dictionary set replacement=? where id=?", (repl, existing["id"]))
                else:
                    c.execute("insert into dictionary(owner_id,project_id,word,replacement,note,created_at) values(?,?,?,?,?,?)",
                              (user["id"], project_id, word, repl, "предложено моделью", now()))
            elif kind == "synthesize":
                if op.get("line_ids") is None:
                    synth_all_changed = True
                else:
                    to_synth.update(i for i in op["line_ids"] if isinstance(i, int))
    if synth_all_changed:
        to_synth.update(changed)
    existing_ids = {r["id"] for r in s.db.all("select id from lines where project_id=?", (project_id,))}
    to_synth &= existing_ids
    queued = 0
    if to_synth:
        try:
            queued = queue_lines(s, user, project_id, sorted(to_synth), only_missing=False)
        except HTTPException as e:
            skipped.append(f"озвучка: {e.detail}")
    return {"changed": len(set(changed) & existing_ids), "queued": queued, "skipped": skipped}
