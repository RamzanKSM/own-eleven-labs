"""Projects: lines, versions, joining, model proposals."""

from __future__ import annotations

import json

from conftest import wav_bytes
from studio.db import now


def finish_all(worker, seconds=0.5):
    n = 0
    while (job := worker.lease()) is not None:
        assert worker.result(job, wav_bytes(seconds)).json()["stored"]
        n += 1
    return n


def test_project_lines_versions_and_render(admin, worker, design_voice):
    pid = admin.post("/api/projects", json={"title": "Сказка", "voice_id": design_voice["id"], "mood": "спокойно",
                                            "text": "Жили-были дед и баба.\n\nБыла у них курочка Ряба.\nСнесла курочка яичко."}).json()["project"]["id"]
    p = admin.get(f"/api/projects/{pid}").json()
    assert [ln["text"] for ln in p["lines"]] == ["Жили-были дед и баба.", "Была у них курочка Ряба.", "Снесла курочка яичко."]
    assert admin.post(f"/api/projects/{pid}/render").status_code == 400
    assert admin.post(f"/api/projects/{pid}/synth", json={}).json()["queued"] == 3
    assert admin.post(f"/api/projects/{pid}/synth", json={}).json()["queued"] == 0, "lines already in work are not queued twice"
    job = worker.lease()
    assert job["payload"]["request"]["purpose"] == "line" and job["payload"]["instruct"] == "низкий тёплый мужской голос; спокойно"
    worker.result(job, wav_bytes(0.5))
    assert finish_all(worker) == 2
    p = admin.get(f"/api/projects/{pid}").json()
    first = p["lines"][0]
    assert first["selected_take_id"] and len(first["takes"]) == 1
    # A new version of one line keeps the others, gets a new seed and becomes the selected one.
    admin.patch(f"/api/lines/{first['id']}", json={"mood": "радостно"})
    admin.post(f"/api/lines/{first['id']}/synth")
    job = worker.lease()
    assert job["payload"]["instruct"].endswith("радостно")
    worker.result(job, wav_bytes(0.8))
    p = admin.get(f"/api/projects/{pid}").json()
    first = p["lines"][0]
    assert len(first["takes"]) == 2 and first["selected_take_id"] == first["takes"][0]["id"]
    assert first["takes"][0]["params"]["seed"] != first["takes"][1]["params"]["seed"]
    admin.patch(f"/api/lines/{first['id']}", json={"selected_take_id": first["takes"][1]["id"]})
    admin.patch(f"/api/projects/{pid}", json={"pause_ms": 300})
    r = admin.post(f"/api/projects/{pid}/render")
    assert r.status_code == 200, r.text
    assert r.json()["render"]["duration_ms"] == 1500 + 600
    rid = r.json()["render"]["id"]
    got = admin.get(f"/api/renders/{rid}/audio?download=true")
    assert got.status_code == 200 and "attachment" in got.headers["content-disposition"]
    assert admin.get(f"/api/renders/{rid}/audio?format=mp3").status_code == 503  # no ffmpeg in tests


def test_line_order_and_insert(admin, design_voice):
    pid = admin.post("/api/projects", json={"title": "Порядок", "text": "a\nb\nc"}).json()["project"]["id"]
    lines = admin.get(f"/api/projects/{pid}").json()["lines"]
    admin.post(f"/api/projects/{pid}/lines", json={"text": "a2", "after_line_id": lines[0]["id"]})
    admin.patch(f"/api/lines/{lines[2]['id']}", json={"move": "up"})
    assert [ln["text"] for ln in admin.get(f"/api/projects/{pid}").json()["lines"]] == ["a", "a2", "c", "b"]


def test_codex_proposal_apply(app, admin, worker, design_voice):
    pid = admin.post("/api/projects", json={"title": "Диалог", "voice_id": design_voice["id"], "text": "Первая\nВторая"}).json()["project"]["id"]
    lines = admin.get(f"/api/projects/{pid}").json()["lines"]
    ops = [
        {"op": "edit_line", "line_id": lines[0]["id"], "after_line_id": None, "text": "Первая, исправленная", "mood": "шёпотом", "voice_id": None, "word": None, "replacement": None, "line_ids": None},
        {"op": "insert_line", "line_id": None, "after_line_id": lines[0]["id"], "text": "Вставка 1", "mood": None, "voice_id": None, "word": None, "replacement": None, "line_ids": None},
        {"op": "insert_line", "line_id": None, "after_line_id": lines[0]["id"], "text": "Вставка 2", "mood": None, "voice_id": None, "word": None, "replacement": None, "line_ids": None},
        {"op": "delete_line", "line_id": lines[1]["id"], "after_line_id": None, "text": None, "mood": None, "voice_id": None, "word": None, "replacement": None, "line_ids": None},
        {"op": "set_dictionary", "line_id": None, "after_line_id": None, "text": None, "mood": None, "voice_id": None, "word": "ИИ", "replacement": "и-и", "line_ids": None},
        {"op": "edit_line", "line_id": 99999, "after_line_id": None, "text": "чужая", "mood": None, "voice_id": None, "word": None, "replacement": None, "line_ids": None},
        {"op": "synthesize", "line_id": None, "after_line_id": None, "text": None, "mood": None, "voice_id": None, "word": None, "replacement": None, "line_ids": None},
    ]
    mid = app.state.db.run("insert into codex_messages(project_id,role,status,text,operations_json,created_at) values(?,'assistant','done','ок',?,?)",
                           (pid, json.dumps(ops), now()))
    r = admin.post(f"/api/projects/{pid}/codex/{mid}/apply", json={})
    assert r.status_code == 200, r.text
    summary = r.json()
    assert summary["changed"] == 3 and summary["queued"] == 3 and len(summary["skipped"]) == 1
    p = admin.get(f"/api/projects/{pid}").json()
    assert [ln["text"] for ln in p["lines"]] == ["Первая, исправленная", "Вставка 1", "Вставка 2"]
    assert p["lines"][0]["mood"] == "шёпотом"
    assert admin.get(f"/api/dictionary?project_id={pid}").json()["project"][0]["replacement"] == "и-и"
    assert admin.post(f"/api/projects/{pid}/codex/{mid}/apply", json={}).status_code == 409


def test_cleanup_keeps_selected_and_kept_versions(app, admin, worker, design_voice):
    pid = admin.post("/api/projects", json={"title": "Чистка", "voice_id": design_voice["id"], "text": "Строка"}).json()["project"]["id"]
    line = admin.get(f"/api/projects/{pid}").json()["lines"][0]
    for _ in range(3):
        admin.post(f"/api/lines/{line['id']}/synth")
        finish_all(worker)
    takes = admin.get(f"/api/projects/{pid}").json()["lines"][0]["takes"]
    admin.patch(f"/api/takes/{takes[2]['id']}", json={"keep": True})
    app.state.db.run("update takes set created_at=?", (now() - 40 * 86400,))
    assert app.state.studio.cleanup()["takes_removed"] == 1
    left = admin.get(f"/api/projects/{pid}").json()["lines"][0]["takes"]
    assert {t["id"] for t in left} == {takes[0]["id"], takes[2]["id"]}
