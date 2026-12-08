"""FastAPI application: routers, static site, background housekeeping."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from .codex import CodexService
from .config import Settings, load_settings
from .core import Studio
from .db import Database, init_db
from .presets import seed_preset_voices
from .security import hash_password

log = logging.getLogger("studio")
STATIC = Path(__file__).with_name("static")

SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}


async def housekeeping(studio: Studio, codex: CodexService) -> None:
    last_daily = 0.0
    while True:
        try:
            await run_in_threadpool(studio.expire_leases)
            await codex.idle_check()
            if time.time() - last_daily > 86400:
                last_daily = time.time()
                result = await run_in_threadpool(studio.cleanup)
                target = await run_in_threadpool(studio.backup)
                log.info("daily cleanup %s, backup %s", result, target.name)
        except Exception:  # noqa: BLE001
            log.exception("housekeeping failed")
        await asyncio.sleep(10)


def bootstrap_admin(db: Database) -> None:
    """First start: create the admin from STUDIO_ADMIN_LOGIN / STUDIO_ADMIN_PASSWORD if there are no users yet."""
    login = os.environ.get("STUDIO_ADMIN_LOGIN", "").strip()
    password = os.environ.get("STUDIO_ADMIN_PASSWORD", "")
    if not login or not password or db.one("select 1 from users limit 1"):
        return
    name = os.environ.get("STUDIO_ADMIN_NAME", "").strip() or login
    db.run("insert into users(login,display_name,role,password_hash,created_at) values(?,?, 'admin', ?, ?)",
           (login, name, hash_password(password), int(time.time())))
    log.info("created admin %s from the environment", login)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    init_db(settings.db_path)
    db = Database(settings.db_path)
    studio = Studio(settings, db)
    codex = CodexService(settings)
    bootstrap_admin(db)
    seed_preset_voices(db)
    # A restart interrupts any model answer in flight.
    db.run("update codex_messages set status='error', text='Прервано перезапуском сервера, отправьте ещё раз' where status='pending'")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        studio.notifier.bind(asyncio.get_running_loop())
        task = asyncio.create_task(housekeeping(studio, codex))
        yield
        task.cancel()
        await codex.stop()

    app = FastAPI(title="Own Eleven Labs", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.db = db
    app.state.studio = studio
    app.state.codex = codex

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response: Response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    from .routes_auth import router as auth_router
    from .routes_projects import router as projects_router
    from .routes_studio import router as studio_router
    from .routes_worker import router as worker_router

    app.include_router(worker_router)
    app.include_router(auth_router)
    app.include_router(studio_router)
    app.include_router(projects_router)

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "version": __version__}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # Static files are cached by browsers; the page links them with a version taken from their contents.
    asset_version = hashlib.sha256(b"".join((STATIC / f).read_bytes() for f in ("app.js", "styles.css"))).hexdigest()[:10]
    index_html = (STATIC / "index.html").read_text(encoding="utf-8").replace("?v=1", f"?v={asset_version}")

    @app.get("/")
    def index():
        return Response(index_html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    return app


def app_factory() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()
