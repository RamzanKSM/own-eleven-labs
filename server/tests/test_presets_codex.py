"""Ready-made voices for everyone, and the assistant's model chosen by the admin only."""

from __future__ import annotations

import time
from dataclasses import replace

from fastapi.testclient import TestClient

from conftest import login
from studio.app import create_app
from studio.presets import PRESET_VOICES


def presets(api) -> list[dict]:
    return [v for v in api.get("/api/voices").json()["voices"] if v["preset"]]


def test_ready_made_voices(app, client, admin, worker):
    guest = login(TestClient(client.app), "guest")
    ready = presets(guest)
    assert [v["name"] for v in ready] == [name for name, _ in PRESET_VOICES]
    assert all(v["kind"] == "design" and v["shared"] and not v["editable"] for v in ready)
    assert all(v["editable"] for v in presets(admin))
    narrator = ready[0]
    # Anyone can voice text with them; they never reach the PC's sample cache.
    r = guest.post("/api/synth", json={"text": "Добрый вечер", "voice_id": narrator["id"], "mood": "спокойно"})
    assert r.status_code == 200, r.text
    job = worker.lease()
    assert job["payload"]["voice"]["kind"] == "design"
    assert job["payload"]["instruct"] == f"{PRESET_VOICES[0][1]}; спокойно"
    assert worker.c.get("/api/worker/v1/voices", headers=worker.h).json()["voices"] == []
    # Only the admin changes them, and they stay shared.
    assert guest.patch(f"/api/voices/{narrator['id']}", json={"name": "Мой"}).status_code == 404
    assert guest.delete(f"/api/voices/{narrator['id']}").status_code == 404
    r = admin.patch(f"/api/voices/{narrator['id']}", json={"description": "глубокий голос", "shared": False})
    assert r.status_code == 200 and r.json()["voice"]["description"] == "глубокий голос" and r.json()["voice"]["shared"]
    assert admin.delete(f"/api/voices/{ready[-1]['id']}").status_code == 200
    assert len(presets(guest)) == len(PRESET_VOICES) - 1
    # A restart does not bring a deleted one back.
    create_app(app.state.settings)
    assert len(presets(guest)) == len(PRESET_VOICES) - 1


def test_own_voices_come_first(client, admin):
    guest = login(TestClient(client.app), "guest")
    guest.post("/api/voices", data={"name": "Я", "kind": "design", "description": "мой голос"})
    names = [v["name"] for v in guest.get("/api/voices").json()["voices"]]
    assert names[0] == "Я" and names[1] == PRESET_VOICES[0][0]


MODELS = [
    {"id": "m-fast", "name": "Fast", "default": True, "efforts": ["low", "medium", "high"], "default_effort": "low"},
    {"id": "m-big", "name": "Big", "default": False, "efforts": ["medium", "high", "max"], "default_effort": "medium"},
]


class FakeCodex:
    available = True

    def __init__(self):
        self.turns: list[tuple[str | None, str | None]] = []

    async def account(self):
        return {"signed_in": True, "plan": "plus"}

    async def models(self):
        return MODELS

    async def turn(self, thread_id, text, model, effort):
        self.turns.append((model, effort))
        return "thread-1", {"reply": "Готово", "operations": []}


def wait_done(api, pid):
    for _ in range(100):
        msgs = api.get(f"/api/projects/{pid}/codex").json()["messages"]
        if msgs and msgs[-1]["status"] != "pending":
            return msgs[-1]
        time.sleep(0.02)
    raise AssertionError("assistant did not answer")


def test_only_admin_picks_the_model(app, client, admin):
    fake = FakeCodex()
    app.state.codex = fake
    guest = login(TestClient(client.app), "guest")
    st = guest.get("/api/codex/status").json()
    assert st["ready"] and not st["can_choose"] and st["model"] == "m-fast" and st["effort"] == "medium"
    assert admin.get("/api/codex/status").json()["can_choose"]
    assert guest.post("/api/admin/codex", json={"model": "m-big", "effort": "high"}).status_code == 403
    assert admin.post("/api/admin/codex", json={"model": "nope", "effort": "high"}).status_code == 400
    assert admin.post("/api/admin/codex", json={"model": "m-big", "effort": "low"}).status_code == 400
    assert admin.post("/api/admin/codex", json={"model": "m-big", "effort": "max"}).status_code == 200
    st = guest.get("/api/codex/status").json()
    assert (st["model"], st["effort"]) == ("m-big", "max")
    pid = guest.post("/api/projects", json={"title": "Тост"}).json()["project"]["id"]
    # Whatever the page sends, the admin's choice is used.
    guest.patch(f"/api/projects/{pid}", json={"codex_model": "m-fast", "codex_effort": "low"})
    r = guest.post(f"/api/projects/{pid}/codex", json={"message": "Напиши тост", "model": "m-fast", "effort": "low"})
    assert r.status_code == 200, r.text
    done = wait_done(guest, pid)
    assert done["status"] == "done" and (done["model"], done["effort"]) == ("m-big", "max")
    assert fake.turns == [("m-big", "max")]


def test_env_model_is_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CODEX_MODEL", "m-big")
    from studio.config import load_settings
    settings = replace(load_settings(), data_dir=tmp_path / "d", cookie_secure=False, ffmpeg=str(tmp_path / "x"))
    application = create_app(settings)
    from studio.routes_projects import codex_choice
    assert codex_choice(application.state.studio, MODELS) == ("m-big", "medium")


def take_of(api, request_id):
    reqs = api.get("/api/requests").json()["requests"]
    return [r for r in reqs if r["id"] == request_id][0]["take"]


def test_pin_a_described_voice(client, admin, worker, design_voice):
    from conftest import wav_bytes
    admin.post("/api/dictionary", json={"word": "Лиман", "replacement": "Лима́н"})
    rid = admin.post("/api/synth", json={"text": "Привет, Лиман. Это проба голоса.", "voice_id": design_voice["id"], "mood": "тепло"}).json()["request"]["id"]
    job = worker.lease()
    spoken = job["payload"]["text"]
    worker.result(job, wav_bytes(5))
    take = take_of(admin, rid)
    r = admin.post(f"/api/takes/{take['id']}/pin", json={"name": ""})
    assert r.status_code == 200, r.text
    pinned = r.json()["voice"]
    assert pinned["kind"] == "sample" and pinned["status"] == "ready" and pinned["mine"] and not pinned["shared"]
    assert pinned["name"] == "Сказочник · закреплён" and pinned["transcript"] == spoken and "Лима́н" in spoken
    assert 4900 <= pinned["duration_ms"] <= 5100
    manifest = worker.c.get("/api/worker/v1/voices", headers=worker.h).json()["voices"]
    assert [v["voice_id"] for v in manifest] == [pinned["id"]]
    # From now on the voice is cloned from that take, with its exact text.
    admin.post("/api/synth", json={"text": "Дальше тем же голосом.", "voice_id": pinned["id"]})
    job = worker.lease()
    assert job["payload"]["voice"]["kind"] == "sample" and job["payload"]["voice"]["transcript"] == spoken
    assert job["payload"]["instruct"] is None
    # Others cannot take someone else's take.
    guest = login(TestClient(client.app), "guest")
    assert guest.post(f"/api/takes/{take['id']}/pin", json={}).status_code == 404


def test_pin_uses_the_first_part_of_a_long_take(admin, worker, design_voice):
    from conftest import wav_bytes
    text = ("Первое предложение довольно длинное, чтобы текст разделился. " * 8) + ("Второе тоже. " * 10)
    rid = admin.post("/api/synth", json={"text": text, "voice_id": design_voice["id"]}).json()["request"]["id"]
    first = worker.lease()
    worker.result(first, wav_bytes(4))
    while job := worker.lease():
        worker.result(job, wav_bytes(3))
    take = take_of(admin, rid)
    assert take["duration_ms"] > 7000
    pinned = admin.post(f"/api/takes/{take['id']}/pin", json={"name": "Мой рассказчик"}).json()["voice"]
    assert pinned["name"] == "Мой рассказчик" and pinned["transcript"] == first["payload"]["text"]
    assert 3900 <= pinned["duration_ms"] <= 4100


def test_pin_needs_a_long_enough_take(admin, worker, design_voice):
    from conftest import wav_bytes
    rid = admin.post("/api/synth", json={"text": "Коротко.", "voice_id": design_voice["id"]}).json()["request"]["id"]
    worker.result(worker.lease(), wav_bytes(1))
    r = admin.post(f"/api/takes/{take_of(admin, rid)['id']}/pin", json={})
    assert r.status_code == 400 and "короче 3 секунд" in r.json()["detail"]
