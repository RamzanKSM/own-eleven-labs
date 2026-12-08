"""Sign-in, invite links and administration of people and PC tokens."""

from __future__ import annotations

import re
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .core import Studio
from .db import Database, now
from .deps import SESSION_COOKIE, SESSION_TTL_S, admin_user, current_user, database, studio
from .security import LoginLimiter, hash_password, new_token, token_hash, verify_password

router = APIRouter(prefix="/api", tags=["auth"])
limiter = LoginLimiter()
INVITE_TTL_S = 7 * 86400
LOGIN_RE = re.compile(r"^[a-zA-Z0-9._-]{2,40}$")


def public_user(u: sqlite3.Row) -> dict[str, Any]:
    return {"id": u["id"], "login": u["login"], "display_name": u["display_name"], "role": u["role"],
            "codex_enabled": bool(u["codex_enabled"]), "disabled": bool(u["disabled"]),
            "has_password": bool(u["password_hash"]), "created_at": u["created_at"]}


def start_session(db: Database, response: Response, request: Request, user_id: int) -> None:
    token = new_token()
    db.run("insert into sessions(token_hash,user_id,created_at,expires_at) values(?,?,?,?)",
           (token_hash(token), user_id, now(), now() + SESSION_TTL_S))
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_TTL_S, httponly=True, samesite="lax",
                        secure=request.app.state.settings.cookie_secure, path="/")


def make_invite(db: Database, base_url: str, user_id: int) -> dict[str, Any]:
    token = new_token(24)
    db.run("insert into invites(token_hash,user_id,expires_at) values(?,?,?)", (token_hash(token), user_id, now() + INVITE_TTL_S))
    return {"url": f"{base_url}/#/invite/{token}", "expires_at": now() + INVITE_TTL_S}


class LoginIn(BaseModel):
    login: str = Field(max_length=80)
    password: str = Field(max_length=200)


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Database = Depends(database)):
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0].strip()
    key = f"{ip}|{body.login.strip().lower()}"
    if limiter.blocked(key) or limiter.blocked(ip):
        raise HTTPException(429, "Слишком много попыток. Подождите 10 минут.")
    u = db.one("select * from users where login=? and disabled=0", (body.login.strip(),))
    if not verify_password(body.password, u["password_hash"] if u else None):
        limiter.fail(key)
        limiter.fail(ip)
        raise HTTPException(401, "Неверный логин или пароль")
    limiter.reset(key)
    start_session(db, response, request, u["id"])
    return {"user": public_user(u)}


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Database = Depends(database)):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        db.run("delete from sessions where token_hash=?", (token_hash(token),))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


def _invite_user(db: Database, token: str) -> sqlite3.Row:
    row = db.one("select u.*, i.expires_at inv_exp, i.used_at inv_used from invites i join users u on u.id=i.user_id where i.token_hash=?",
                 (token_hash(token),))
    if row is None or row["inv_used"] or row["inv_exp"] < now() or row["disabled"]:
        raise HTTPException(404, "Ссылка недействительна или устарела. Попросите новую.")
    return row


@router.get("/auth/invite/{token}")
def invite_info(token: str, db: Database = Depends(database)):
    u = _invite_user(db, token)
    return {"login": u["login"], "display_name": u["display_name"]}


class InviteIn(BaseModel):
    password: str = Field(min_length=6, max_length=200)


@router.post("/auth/invite/{token}")
def invite_accept(token: str, body: InviteIn, request: Request, response: Response, db: Database = Depends(database)):
    u = _invite_user(db, token)
    with db.tx() as c:
        c.execute("update users set password_hash=? where id=?", (hash_password(body.password), u["id"]))
        c.execute("update invites set used_at=? where token_hash=?", (now(), token_hash(token)))
        c.execute("delete from sessions where user_id=?", (u["id"],))
    start_session(db, response, request, u["id"])
    return {"user": public_user(db.one("select * from users where id=?", (u["id"],)))}


class PasswordIn(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(min_length=6, max_length=200)


@router.post("/auth/password")
def change_password(body: PasswordIn, user: sqlite3.Row = Depends(current_user), db: Database = Depends(database)):
    if not verify_password(body.current, user["password_hash"]):
        raise HTTPException(400, "Текущий пароль не подошёл")
    db.run("update users set password_hash=? where id=?", (hash_password(body.new), user["id"]))
    return {"ok": True}


# ---------- administration ----------

@router.get("/admin/users")
def list_users(_: sqlite3.Row = Depends(admin_user), db: Database = Depends(database)):
    return {"users": [public_user(u) for u in db.all("select * from users order by id")]}


class NewUserIn(BaseModel):
    login: str
    display_name: str = Field(min_length=1, max_length=80)
    role: str = "member"
    password: str | None = Field(None, max_length=200)


@router.post("/admin/users")
def create_user(body: NewUserIn, request: Request, _: sqlite3.Row = Depends(admin_user), db: Database = Depends(database)):
    if not LOGIN_RE.match(body.login):
        raise HTTPException(400, "Логин: 2–40 латинских букв, цифр, точек, дефисов")
    if body.role not in ("admin", "member"):
        raise HTTPException(400, "Неизвестная роль")
    if db.one("select 1 from users where login=?", (body.login,)):
        raise HTTPException(409, "Такой логин уже есть")
    if body.password and len(body.password) < 6:
        raise HTTPException(400, "Пароль: не меньше 6 символов")
    pw_hash = hash_password(body.password) if body.password else None
    uid = db.run("insert into users(login,display_name,role,password_hash,created_at) values(?,?,?,?,?)",
                 (body.login, body.display_name.strip(), body.role, pw_hash, now()))
    user = public_user(db.one("select * from users where id=?", (uid,)))
    if pw_hash:
        return {"user": user, "invite": None}
    return {"user": user, "invite": make_invite(db, request.app.state.settings.base_url, uid)}


class SetPasswordIn(BaseModel):
    password: str = Field(min_length=6, max_length=200)


@router.post("/admin/users/{user_id}/password")
def set_password(user_id: int, body: SetPasswordIn, _: sqlite3.Row = Depends(admin_user), db: Database = Depends(database)):
    if db.one("select 1 from users where id=?", (user_id,)) is None:
        raise HTTPException(404, "Нет такого пользователя")
    db.run("update users set password_hash=? where id=?", (hash_password(body.password), user_id))
    return {"ok": True}


@router.post("/admin/users/{user_id}/invite")
def reinvite(user_id: int, request: Request, _: sqlite3.Row = Depends(admin_user), db: Database = Depends(database)):
    if db.one("select 1 from users where id=?", (user_id,)) is None:
        raise HTTPException(404, "Нет такого пользователя")
    return {"invite": make_invite(db, request.app.state.settings.base_url, user_id)}


class UserPatch(BaseModel):
    display_name: str | None = Field(None, max_length=80)
    codex_enabled: bool | None = None
    disabled: bool | None = None


@router.patch("/admin/users/{user_id}")
def patch_user(user_id: int, body: UserPatch, admin: sqlite3.Row = Depends(admin_user), db: Database = Depends(database)):
    u = db.one("select * from users where id=?", (user_id,))
    if u is None:
        raise HTTPException(404, "Нет такого пользователя")
    if body.disabled and user_id == admin["id"]:
        raise HTTPException(400, "Нельзя отключить себя")
    with db.tx() as c:
        if body.display_name:
            c.execute("update users set display_name=? where id=?", (body.display_name.strip(), user_id))
        if body.codex_enabled is not None:
            c.execute("update users set codex_enabled=? where id=?", (int(body.codex_enabled), user_id))
        if body.disabled is not None:
            c.execute("update users set disabled=? where id=?", (int(body.disabled), user_id))
            if body.disabled:
                c.execute("delete from sessions where user_id=?", (user_id,))
    return {"user": public_user(db.one("select * from users where id=?", (user_id,)))}


@router.get("/admin/workers")
def list_workers(_: sqlite3.Row = Depends(admin_user), db: Database = Depends(database)):
    rows = db.all("select id,name,created_at,last_seen,revoked from workers order by id")
    return {"workers": [dict(r) for r in rows]}


class WorkerIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)


@router.post("/admin/workers")
def create_worker(body: WorkerIn, _: sqlite3.Row = Depends(admin_user), db: Database = Depends(database)):
    token = new_token(32)
    name = body.name.strip()
    existing = db.one("select id from workers where name=?", (name,))
    if existing:
        db.run("update workers set token_hash=?, revoked=0 where id=?", (token_hash(token), existing["id"]))
    else:
        db.run("insert into workers(name,token_hash,created_at) values(?,?,?)", (name, token_hash(token), now()))
    return {"name": name, "token": token}


@router.delete("/admin/workers/{worker_id}")
def revoke_worker(worker_id: int, _: sqlite3.Row = Depends(admin_user), db: Database = Depends(database)):
    db.run("update workers set revoked=1 where id=?", (worker_id,))
    return {"ok": True}


@router.get("/admin/storage")
def storage(_: sqlite3.Row = Depends(admin_user), s: Studio = Depends(studio)):
    used = s.storage_used(fresh=True)
    return {"used_bytes": used, "cap_bytes": s.settings.storage_cap_bytes, "retention_days": s.settings.take_retention_days}


@router.post("/admin/cleanup")
def cleanup(_: sqlite3.Row = Depends(admin_user), s: Studio = Depends(studio)):
    return s.cleanup()
