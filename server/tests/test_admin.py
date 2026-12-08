"""What the admin can do with other people's work, and the simple ways to add people."""

from __future__ import annotations

from fastapi.testclient import TestClient

from conftest import PASSWORD, Api, Worker, login


def finish(worker: Worker) -> None:
    while job := worker.lease():
        assert worker.result(job).status_code == 200


def guest_take(client, worker):
    """The guest makes a voice and a quick take; returns (guest api, voice, request)."""
    guest = login(TestClient(client.app), "guest")
    voice = guest.post("/api/voices", data={"name": "Голос гостя", "kind": "design", "description": "мягкий"}).json()["voice"]
    req = guest.post("/api/synth", json={"text": "Привет из гостевой", "voice_id": voice["id"]}).json()["request"]
    finish(worker)
    return guest, voice, req


def test_admin_hears_users_records(client, admin, worker):
    guest, voice, req = guest_take(client, worker)
    own = admin.get("/api/requests").json()["requests"]
    assert all(r["id"] != req["id"] for r in own)
    everyone = admin.get("/api/requests?user_id=all").json()["requests"]
    mine = [r for r in everyone if r["id"] == req["id"]][0]
    assert mine["user_name"] == "Гость" and mine["status"] == "done"
    by_user = admin.get(f"/api/requests?user_id={mine['user_id']}").json()["requests"]
    assert [r["id"] for r in by_user] == [req["id"]]
    take_id = mine["take_id"]
    audio = admin.get(f"/api/takes/{take_id}/audio")
    assert audio.status_code == 200 and audio.content[:4] == b"RIFF"
    # The guest asking for everyone still sees only their own records.
    admin.post("/api/synth", json={"text": "запись админа", "voice_id": voice["id"]})
    assert {r["user_id"] for r in guest.get("/api/requests?user_id=all").json()["requests"]} == {mine["user_id"]}
    voices = admin.get("/api/voices").json()["voices"]
    assert any(v["id"] == voice["id"] and v["owner_name"] == "Гость" for v in voices)


def test_admin_listens_to_users_projects(client, admin, worker):
    guest = login(TestClient(client.app), "guest")
    voice = guest.post("/api/voices", data={"name": "Г", "kind": "design", "description": "мягкий"}).json()["voice"]
    pid = guest.post("/api/projects", json={"title": "Сказка гостя"}).json()["project"]["id"]
    guest.post(f"/api/projects/{pid}/lines", json={"text": "Жили-были", "voice_id": voice["id"]})
    assert guest.post(f"/api/projects/{pid}/synth", json={}).json()["queued"] == 1
    finish(worker)
    listed = [p for p in admin.get("/api/projects").json()["projects"] if p["id"] == pid][0]
    assert listed["owner_name"] == "Гость" and listed["role"] == "listener"
    project = admin.get(f"/api/projects/{pid}").json()
    assert project["role"] == "listener"
    take = project["lines"][0]["takes"][0]
    assert admin.get(f"/api/takes/{take['id']}/audio").status_code == 200
    assert admin.post(f"/api/projects/{pid}/lines", json={"text": "чужое"}).status_code == 403


def test_add_user_with_password_and_reset(client, admin):
    r = admin.post("/api/admin/users", json={"login": "liman", "display_name": "Лиман", "password": "весна1"})
    assert r.status_code == 200 and r.json()["invite"] is None
    fresh = Api(TestClient(client.app))
    assert fresh.post("/api/auth/login", json={"login": "liman", "password": "весна1"}).status_code == 200
    uid = r.json()["user"]["id"]
    assert admin.post(f"/api/admin/users/{uid}/password", json={"password": "12345"}).status_code == 422
    assert admin.post(f"/api/admin/users/{uid}/password", json={"password": "лето22"}).status_code == 200
    again = Api(TestClient(client.app))
    assert again.post("/api/auth/login", json={"login": "liman", "password": "весна1"}).status_code == 401
    assert again.post("/api/auth/login", json={"login": "liman", "password": "лето22"}).status_code == 200
    guest = login(TestClient(client.app), "guest")
    assert guest.post(f"/api/admin/users/{uid}/password", json={"password": "взлом123"}).status_code == 403


def test_admin_from_environment(tmp_path, monkeypatch):
    from dataclasses import replace

    from studio.app import create_app
    from studio.config import load_settings

    monkeypatch.setenv("STUDIO_ADMIN_LOGIN", "ramzan")
    monkeypatch.setenv("STUDIO_ADMIN_PASSWORD", "first-pass")
    monkeypatch.setenv("STUDIO_ADMIN_NAME", "Рамзан")
    settings = replace(load_settings(), data_dir=tmp_path / "d", cookie_secure=False, codex_enabled=False, ffmpeg=str(tmp_path / "x"))
    application = create_app(settings)
    with TestClient(application) as c:
        api = Api(c)
        assert api.post("/api/auth/login", json={"login": "ramzan", "password": "first-pass"}).status_code == 200
        assert api.get("/api/me").json()["user"]["role"] == "admin"
    # A second start does not touch an existing studio.
    monkeypatch.setenv("STUDIO_ADMIN_PASSWORD", "other-pass")
    application = create_app(settings)
    assert application.state.db.one("select count(*) n from users")["n"] == 1
