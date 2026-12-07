from __future__ import annotations

import hashlib
import io
import json
import math
import struct
import wave
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studio.app import create_app
from studio.config import load_settings
from studio.db import now
from studio.security import hash_password, token_hash

PASSWORD = "test-password-123"
WORKER_TOKEN = "test-worker-token"


def wav_bytes(seconds: float = 1.0, rate: int = 48000, freq: float = 440.0) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = int(seconds * rate)
        w.writeframes(b"".join(struct.pack("<h", int(1000 * math.sin(2 * math.pi * freq * n / rate))) for n in range(frames)))
    return buf.getvalue()


class Api:
    """Browser-side client: sends the X-Studio header like the real page."""

    def __init__(self, client: TestClient):
        self.c = client

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def post(self, url, **kw):
        return self.c.post(url, headers={"X-Studio": "1"}, **kw)

    def patch(self, url, **kw):
        return self.c.patch(url, headers={"X-Studio": "1"}, **kw)

    def delete(self, url, **kw):
        return self.c.delete(url, headers={"X-Studio": "1"}, **kw)


class Worker:
    def __init__(self, client: TestClient, token: str = WORKER_TOKEN):
        self.c = client
        self.h = {"Authorization": f"Bearer {token}"}

    def lease(self, kinds=("synth", "transcribe")):
        r = self.c.post("/api/worker/v1/lease", json={"wait_s": 0, "kinds": list(kinds)}, headers=self.h)
        assert r.status_code in (200, 204), r.text
        return r.json() if r.status_code == 200 else None

    def heartbeat(self, job, stage="generating", progress=0.5):
        return self.c.post(f"/api/worker/v1/jobs/{job['job_id']}/heartbeat", json={"lease_id": job["lease_id"], "stage": stage, "progress": progress}, headers=self.h)

    def result(self, job, data: bytes | None = None, sha: str | None = None):
        data = data if data is not None else wav_bytes(0.5)
        meta = {"lease_id": job["lease_id"], "sha256": sha or hashlib.sha256(data).hexdigest(), "elapsed_ms": 1000, "model": "test"}
        return self.c.post(f"/api/worker/v1/jobs/{job['job_id']}/result", data={"meta": json.dumps(meta)},
                           files={"audio": ("r.wav", data, "audio/wav")}, headers=self.h)

    def fail(self, job, error="boom", retryable=True):
        return self.c.post(f"/api/worker/v1/jobs/{job['job_id']}/fail", json={"lease_id": job["lease_id"], "error": error, "retryable": retryable}, headers=self.h)

    def status(self, **kw):
        body = {"worker_version": "t", "state": "idle", "message": "Свободен", **kw}
        return self.c.post("/api/worker/v1/status", json=body, headers=self.h)


@pytest.fixture
def app(tmp_path: Path):
    settings = replace(load_settings(), data_dir=tmp_path / "data", cookie_secure=False, codex_enabled=False,
                       ffmpeg=str(tmp_path / "no-ffmpeg"), base_url="https://voice.example", codex_home=tmp_path / "codex")
    application = create_app(settings)
    db = application.state.db
    db.run("insert into users(login,display_name,role,password_hash,created_at) values('admin','Админ','admin',?,?)", (hash_password(PASSWORD), now()))
    db.run("insert into users(login,display_name,role,password_hash,created_at) values('guest','Гость','member',?,?)", (hash_password(PASSWORD), now()))
    db.run("insert into workers(name,token_hash,created_at) values('pc',?,?)", (token_hash(WORKER_TOKEN), now()))
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


def login(client: TestClient, who: str = "admin") -> Api:
    api = Api(client)
    r = api.post("/api/auth/login", json={"login": who, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return api


@pytest.fixture
def admin(client):
    return login(client, "admin")


@pytest.fixture
def worker(client):
    return Worker(client)


@pytest.fixture
def design_voice(admin):
    r = admin.post("/api/voices", data={"name": "Сказочник", "kind": "design", "description": "низкий тёплый мужской голос"})
    assert r.status_code == 200, r.text
    return r.json()["voice"]
