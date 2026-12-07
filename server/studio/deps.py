"""Request dependencies: the signed-in user, the admin check and worker token auth."""

from __future__ import annotations

import sqlite3

from fastapi import Depends, HTTPException, Request

from .core import Studio
from .db import Database, now
from .security import token_hash

SESSION_COOKIE = "oel_session"
SESSION_TTL_S = 30 * 86400


def studio(request: Request) -> Studio:
    return request.app.state.studio


def database(request: Request) -> Database:
    return request.app.state.db


def current_user(request: Request) -> sqlite3.Row:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(401, "Нужно войти")
    db: Database = request.app.state.db
    row = db.one(
        "select u.* from sessions s join users u on u.id=s.user_id where s.token_hash=? and s.expires_at>? and u.disabled=0",
        (token_hash(token), now()))
    if row is None:
        raise HTTPException(401, "Сессия истекла, войдите снова")
    return row


def admin_user(user: sqlite3.Row = Depends(current_user)) -> sqlite3.Row:
    if user["role"] != "admin":
        raise HTTPException(403, "Только для администратора")
    return user


def worker(request: Request) -> sqlite3.Row:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(401, "worker token required")
    db: Database = request.app.state.db
    row = db.one("select * from workers where token_hash=? and revoked=0", (token_hash(header[7:].strip()),))
    if row is None:
        raise HTTPException(401, "invalid worker token")
    return row
