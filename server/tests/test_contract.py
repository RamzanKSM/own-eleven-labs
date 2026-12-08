"""Worker contract (docs/WORKER_CONTRACT.md) and the synthesis path end to end."""

from __future__ import annotations

import hashlib
import wave
import io

from fastapi.testclient import TestClient

from conftest import WORKER_TOKEN, Worker, login, wav_bytes
from studio.db import now


def test_writes_need_session(client: TestClient):
    assert client.post("/api/synth", json={"text": "x", "voice_id": 1}).status_code == 401
    api = login(client)
    assert api.get("/api/me").json()["user"]["login"] == "admin"


def test_wrong_password_and_worker_token(client: TestClient):
    from conftest import Api
    api = Api(client)
    assert api.post("/api/auth/login", json={"login": "admin", "password": "nope"}).status_code == 401
    assert Worker(client, "bad").c.post("/api/worker/v1/lease", json={"wait_s": 0}, headers={"Authorization": "Bearer bad"}).status_code == 401
    assert client.get("/api/me").status_code == 401


def test_quick_synth_roundtrip(admin, worker, design_voice):
    r = admin.post("/api/synth", json={"text": "Привет! Как дела?", "voice_id": design_voice["id"], "mood": "тепло", "params": {"guidance_scale": 9, "speed": 2}})
    assert r.status_code == 200, r.text
    rid = r.json()["request"]["id"]
    job = worker.lease()
    p = job["payload"]
    assert job["kind"] == "synth" and job["lease_ttl_s"] == 60
    assert p["text"] == "Привет! Как дела?"
    assert p["instruct"] == "низкий тёплый мужской голос; тепло"
    assert p["voice"] == {"voice_id": design_voice["id"], "kind": "design", "language": "ru", "description": "низкий тёплый мужской голос"}
    assert p["params"]["guidance_scale"] == 3.0 and "speed" not in p["params"] and isinstance(p["params"]["seed"], int)
    assert p["request"] == {"request_id": rid, "chunk_index": 0, "chunk_count": 1, "purpose": "quick"}
    assert worker.heartbeat(job).json() == {"cancel": False, "lease_expires_in_s": 60}
    assert admin.get("/api/state").json()["active"][0]["stage"] == "generating"
    data = wav_bytes(0.7)
    assert worker.result(job, data).json() == {"ack": True, "stored": True}
    assert worker.result(job, data).json()["reason"] == "duplicate"
    req = admin.get(f"/api/requests/{rid}").json()["request"]
    assert req["status"] == "done" and req["take"]["duration_ms"] == 700
    audio = admin.get(f"/api/takes/{req['take']['id']}/audio")
    assert audio.status_code == 200 and audio.content == data


def test_long_text_is_split_and_joined(admin, worker, design_voice):
    text = " ".join(f"Это предложение номер {i}, и в нём достаточно слов для проверки." for i in range(20))
    rid = admin.post("/api/synth", json={"text": text, "voice_id": design_voice["id"]}).json()["request"]["id"]
    jobs = []
    while (job := worker.lease()) is not None:
        jobs.append(job)
    assert len(jobs) > 1 and all(len(j["payload"]["text"]) <= 400 for j in jobs)
    assert " ".join(j["payload"]["text"] for j in jobs) == text
    seeds = {j["payload"]["params"]["seed"] for j in jobs}
    assert len(seeds) == 1, "all chunks of one take share a seed"
    for j in reversed(jobs):
        assert worker.result(j, wav_bytes(1.0)).json()["stored"]
    req = admin.get(f"/api/requests/{rid}").json()["request"]
    assert req["status"] == "done"
    assert req["take"]["duration_ms"] == 1000 * len(jobs) + 220 * (len(jobs) - 1)


def test_dictionary_is_applied_before_sending(admin, worker, design_voice):
    admin.post("/api/dictionary", json={"word": "замок", "replacement": "зАмок"})
    admin.post("/api/synth", json={"text": "Старый Замок на холме.", "voice_id": design_voice["id"]})
    assert worker.lease()["payload"]["text"] == "Старый зАмок на холме."


def test_cancel_while_running(admin, worker, design_voice):
    rid = admin.post("/api/synth", json={"text": "Отмени меня", "voice_id": design_voice["id"]}).json()["request"]["id"]
    job = worker.lease()
    assert admin.post(f"/api/requests/{rid}/cancel").status_code == 200
    assert worker.heartbeat(job).json()["cancel"] is True
    assert worker.result(job).json() == {"ack": True, "stored": False, "reason": "canceled"}
    assert admin.get(f"/api/requests/{rid}").json()["request"]["status"] == "canceled"
    assert worker.lease() is None


def test_cancel_before_lease(admin, worker, design_voice):
    rid = admin.post("/api/synth", json={"text": "Не успею", "voice_id": design_voice["id"]}).json()["request"]["id"]
    admin.post(f"/api/requests/{rid}/cancel")
    assert worker.lease() is None


def test_lease_expiry_requeues_then_fails(app, admin, worker, design_voice):
    studio = app.state.studio
    rid = admin.post("/api/synth", json={"text": "Потеря связи", "voice_id": design_voice["id"]}).json()["request"]["id"]
    for attempt in (1, 2, 3):
        job = worker.lease()
        assert job["attempt"] == attempt
        app.state.db.run("update jobs set lease_expires_at=? where id=?", (now() - 1, job["job_id"]))
        studio.expire_leases()
        if attempt < 3:
            assert worker.heartbeat(job).status_code == 409
    assert worker.lease() is None
    assert admin.get(f"/api/requests/{rid}").json()["request"]["status"] == "failed"


def test_late_result_after_lost_lease_is_accepted(app, admin, worker, design_voice):
    rid = admin.post("/api/synth", json={"text": "Поздний результат", "voice_id": design_voice["id"]}).json()["request"]["id"]
    job = worker.lease()
    app.state.db.run("update jobs set lease_expires_at=? where id=?", (now() - 1, job["job_id"]))
    app.state.studio.expire_leases()
    assert worker.heartbeat(job).status_code == 409
    assert worker.result(job).json()["stored"] is True
    assert admin.get(f"/api/requests/{rid}").json()["request"]["status"] == "done"
    assert worker.lease() is None


def test_retryable_failure_and_bad_upload(admin, worker, design_voice):
    admin.post("/api/synth", json={"text": "Сбой", "voice_id": design_voice["id"]})
    job = worker.lease()
    assert worker.fail(job, "CUDA out of memory", True).json()["ack"]
    job2 = worker.lease()
    assert job2["job_id"] == job["job_id"] and job2["attempt"] == 2
    assert worker.result(job2, b"not a wav").status_code == 422
    assert worker.result(job2, wav_bytes(0.3), sha="0" * 64).status_code == 422
    assert worker.result(job2).json()["stored"]


def test_sample_voice_manifest_and_transcript(admin, worker, client):
    sample = wav_bytes(4.0)
    r = admin.post("/api/voices", data={"name": "Мой голос", "kind": "sample"}, files={"file": ("me.wav", sample, "audio/wav")})
    assert r.status_code == 200, r.text
    voice = r.json()["voice"]
    assert voice["status"] == "processing"
    status = worker.status(state="idle", capabilities={"params": {"num_step": {"min": 4, "max": 20, "default": 10}}}).json()
    manifest = client.get("/api/worker/v1/voices", headers=worker.h).json()
    assert manifest["voices_version"] == status["voices_version"]
    entry = manifest["voices"][0]
    assert entry["voice_id"] == voice["id"] and entry["transcript"] is None
    got = client.get(entry["url"], headers=worker.h)
    assert got.status_code == 200 and hashlib.sha256(got.content).hexdigest() == entry["sha256"]
    assert client.get(f"/api/worker/v1/voices/{voice['id']}/sample?sha256={'1' * 64}", headers=worker.h).status_code == 409
    job = worker.lease()
    assert job["kind"] == "transcribe" and job["payload"]["voice"]["sample"]["sha256"] == entry["sha256"]
    r = client.post(f"/api/worker/v1/jobs/{job['job_id']}/transcript", json={"lease_id": job["lease_id"], "text": "Привет, это я."}, headers=worker.h)
    assert r.json()["stored"]
    voices = admin.get("/api/voices").json()["voices"]
    assert voices[0]["transcript"] == "Привет, это я." and voices[0]["status"] == "ready"
    manifest2 = client.get("/api/worker/v1/voices", headers=worker.h).json()
    assert manifest2["voices_version"] != manifest["voices_version"]
    assert admin.get("/api/me").json()["param_limits"]["num_step"]["max"] == 20
    admin.post("/api/synth", json={"text": "Скажи это", "voice_id": voice["id"]})
    payload = worker.lease()["payload"]
    assert payload["voice"]["kind"] == "sample" and payload["voice"]["transcript"] == "Привет, это я." and payload["instruct"] is None
    admin.delete(f"/api/voices/{voice['id']}")
    assert client.get("/api/worker/v1/voices", headers=worker.h).json()["voices"] == []


def test_sample_needs_wav_without_ffmpeg(admin):
    r = admin.post("/api/voices", data={"name": "x", "kind": "sample"}, files={"file": ("a.m4a", b"\x00" * 1000, "audio/mp4")})
    assert r.status_code == 400 and "WAV" in r.json()["detail"]
    r = admin.post("/api/voices", data={"name": "x", "kind": "sample"}, files={"file": ("a.wav", wav_bytes(1), "audio/wav")})
    assert r.status_code == 400 and "короче" in r.json()["detail"]
    assert admin.post("/api/voices", data={"name": "x", "kind": "sample"}, files={"file": ("a.wav", wav_bytes(3), "audio/wav")}).status_code == 200


def test_pc_status(admin, worker):
    assert admin.get("/api/state").json()["pc"]["online"] is False
    worker.status(state="gpu_busy", message="Видеокарта занята видеосистемой", gpu={"name": "GTX 1080 Ti", "lock": "video"})
    pc = admin.get("/api/state").json()["pc"]
    assert pc["online"] and pc["state"] == "gpu_busy" and pc["gpu"]["lock"] == "video"


def test_privacy_between_users(client, admin, design_voice):
    guest = login(TestClient(client.app), "guest")
    own = lambda: [v for v in guest.get("/api/voices").json()["voices"] if not v["preset"]]  # noqa: E731
    assert own() == []
    assert guest.post("/api/synth", json={"text": "x", "voice_id": design_voice["id"]}).status_code == 400
    pid = admin.post("/api/projects", json={"title": "Секрет"}).json()["project"]["id"]
    assert guest.get(f"/api/projects/{pid}").status_code == 404
    admin.patch(f"/api/voices/{design_voice['id']}", json={"shared": True})
    assert len(own()) == 1
    admin.post(f"/api/projects/{pid}/members", json={"login": "guest", "role": "listener"})
    assert guest.get(f"/api/projects/{pid}").json()["role"] == "listener"
    assert guest.post(f"/api/projects/{pid}/lines", json={"text": "нельзя"}).status_code == 403


def test_invite_flow(client, admin):
    r = admin.post("/api/admin/users", json={"login": "liman", "display_name": "Гость"})
    url = r.json()["invite"]["url"]
    token = url.split("/#/invite/")[1]
    from conftest import Api
    fresh = Api(TestClient(client.app))
    assert fresh.get(f"/api/auth/invite/{token}").json()["login"] == "liman"
    assert fresh.post(f"/api/auth/invite/{token}", json={"password": "short"}).status_code == 422
    assert fresh.post(f"/api/auth/invite/{token}", json={"password": "long-enough-pass"}).status_code == 200
    assert fresh.get("/api/me").json()["user"]["login"] == "liman"
    assert fresh.post(f"/api/auth/invite/{token}", json={"password": "long-enough-pass"}).status_code == 404


def test_worker_token_from_admin(client, admin):
    token = admin.post("/api/admin/workers", json={"name": "home-pc"}).json()["token"]
    assert Worker(client, token).status().status_code == 200
    wid = [w for w in admin.get("/api/admin/workers").json()["workers"] if w["name"] == "home-pc"][0]["id"]
    admin.delete(f"/api/admin/workers/{wid}")
    assert Worker(client, token).status().status_code == 401


def test_sample_voice_mood_drops_transcript(admin, worker):
    """With its transcript VoxCPM2 runs Hi-Fi cloning and reads "(mood)" aloud; a mood goes without it."""
    voice = admin.post("/api/voices", data={"name": "Мой", "kind": "sample", "transcript": "Вечер был тихим."},
                       files={"file": ("me.wav", wav_bytes(3), "audio/wav")}).json()["voice"]
    cases = [("тепло и сказочно", "тепло и сказочно", None), (None, None, "Вечер был тихим."), ("Нейтрально", None, "Вечер был тихим.")]
    for mood, instruct, transcript in cases:
        assert admin.post("/api/synth", json={"text": "Жил-был программист.", "voice_id": voice["id"], "mood": mood}).status_code == 200
        job = worker.lease()
        assert job["payload"]["instruct"] == instruct
        assert job["payload"]["voice"]["transcript"] == transcript
        assert job["payload"]["voice"]["sample"]["sha256"]
        worker.result(job)
