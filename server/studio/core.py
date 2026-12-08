"""Studio core: synthesis requests, the job queue with leases, results, storage and cleanup.

Worker-facing rules (lease, heartbeat, result, cancel) are documented in docs/WORKER_CONTRACT.md.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import logging
import os
import shutil
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from . import audio
from .config import Settings
from .db import Database, now
from .text import apply_dictionary, split_text

log = logging.getLogger("studio.core")

PRIORITY = {"transcribe": 40, "preview": 30, "quick": 20, "line": 10}
CHUNK_PAUSE_MS = 220
PARAM_LIMITS = {"guidance_scale": (1.0, 3.0, float), "num_step": (4, 30, int), "seed": (0, 2**31 - 1, int)}


class StudioError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class Notifier:
    """Wakes long-polling workers when a job is queued. Safe to call from worker threads."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.event: asyncio.Event | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.event = asyncio.Event()

    def notify(self) -> None:
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._set)

    def _set(self) -> None:
        if self.event is not None:
            self.event.set()
        self.event = asyncio.Event()

    async def wait(self, timeout: float) -> None:
        ev = self.event
        if ev is None:
            await asyncio.sleep(timeout)
            return
        try:
            await asyncio.wait_for(ev.wait(), timeout)
        except asyncio.TimeoutError:
            pass


def clean_params(params: dict[str, Any] | None) -> dict[str, Any]:
    """Keep only the parameters the PC passes to VoxCPM2, clamped to sane bounds. Unknown keys are dropped."""
    out: dict[str, Any] = {}
    for k, v in (params or {}).items():
        if k not in PARAM_LIMITS or v is None or v == "" or isinstance(v, bool):
            continue
        lo, hi, kind = PARAM_LIMITS[k]
        try:
            out[k] = kind(min(hi, max(lo, float(v))))
        except (TypeError, ValueError):
            continue
    return out


NEUTRAL_MOODS = {"нейтрально", "нейтральная", "обычно", "без подачи"}


def compose_instruct(voice: sqlite3.Row, mood: str | None) -> str | None:
    """Free-text instruct for VoxCPM2: a described voice first, then the delivery the user asked for."""
    parts = []
    if voice["kind"] == "design" and (voice["description"] or "").strip():
        parts.append(voice["description"].strip().rstrip("."))
    mood = (mood or "").strip().rstrip(".")
    if mood and mood.casefold() not in NEUTRAL_MOODS:
        parts.append(mood)
    return "; ".join(parts)[:500] or None


class Studio:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self.notifier = Notifier()
        self.background_tasks: set[asyncio.Task] = set()
        self._usage_cache: tuple[float, int] = (0.0, 0)
        for sub in ("samples", "chunks", "takes", "renders", "incoming"):
            (settings.audio_dir / sub).mkdir(parents=True, exist_ok=True)

    # ---------- storage ----------

    def path(self, rel: str) -> Path:
        p = (self.settings.audio_dir / rel).resolve()
        if self.settings.audio_dir.resolve() not in p.parents:
            raise StudioError("bad path", 500)
        return p

    def rel(self, p: Path) -> str:
        return str(p.resolve().relative_to(self.settings.audio_dir.resolve()))

    def storage_used(self, fresh: bool = False) -> int:
        ts, value = self._usage_cache
        if not fresh and time.time() - ts < 60:
            return value
        total = 0
        for root, _dirs, files in os.walk(self.settings.audio_dir):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        self._usage_cache = (time.time(), total)
        return total

    def ensure_space(self) -> None:
        if self.storage_used() >= self.settings.storage_cap_bytes:
            gb = self.settings.storage_cap_bytes / 1024**3
            raise StudioError(f"Хранилище студии заполнено ({gb:.1f} ГБ). Удалите старые записи или версии.", 507)

    def remove_file(self, rel: str | None) -> None:
        if not rel:
            return
        try:
            p = self.path(rel)
            p.unlink(missing_ok=True)
            mp3 = p.with_suffix(".mp3")
            mp3.unlink(missing_ok=True)
        except (StudioError, OSError) as e:
            log.warning("could not remove %s: %s", rel, e)

    # ---------- voices ----------

    @staticmethod
    def voice_visible(user: sqlite3.Row, voice: sqlite3.Row | None) -> bool:
        if voice is None or voice["deleted_at"] is not None:
            return False
        return user["role"] == "admin" or voice["owner_id"] == user["id"] or bool(voice["shared"])

    def voice_manifest_entry(self, v: sqlite3.Row) -> dict[str, Any]:
        return {
            "voice_id": v["id"],
            "sha256": v["sample_sha256"],
            "bytes": v["sample_bytes"],
            "format": "wav",
            "url": f"/api/worker/v1/voices/{v['id']}/sample?sha256={v['sample_sha256']}",
            "language": v["language"],
            "transcript": v["transcript"],
        }

    def voices_version(self) -> str:
        rows = self.db.all("select id, sample_sha256, coalesce(transcript,'') t from voices where kind='sample' and deleted_at is null and sample_sha256 is not null order by id")
        h = hashlib.sha256()
        for r in rows:
            h.update(f"{r['id']}:{r['sample_sha256']}:{r['t']}\n".encode())
        return h.hexdigest()[:16]

    def voice_manifest(self) -> dict[str, Any]:
        rows = self.db.all("select * from voices where kind='sample' and deleted_at is null and sample_sha256 is not null order by id")
        return {"voices_version": self.voices_version(), "voices": [self.voice_manifest_entry(v) for v in rows]}

    def voice_payload(self, v: sqlite3.Row) -> dict[str, Any]:
        if v["kind"] == "design":
            return {"voice_id": v["id"], "kind": "design", "language": v["language"], "description": v["description"]}
        entry = self.voice_manifest_entry(v)
        return {"voice_id": v["id"], "kind": "sample", "language": v["language"], "transcript": v["transcript"],
                "sample": {"sha256": entry["sha256"], "bytes": entry["bytes"], "format": "wav", "url": entry["url"]}}

    # ---------- requests ----------

    def dictionary_entries(self, conn: sqlite3.Connection, user_id: int, project_id: int | None) -> list[tuple[str, str]]:
        rows = conn.execute(
            "select word, replacement, project_id from dictionary where (owner_id=? and project_id is null) or (project_id is not null and project_id=?)",
            (user_id, project_id or -1)).fetchall()
        # Project entries override personal ones for the same word.
        merged: dict[str, tuple[str, str]] = {}
        for r in sorted(rows, key=lambda r: r["project_id"] is not None):
            merged[r["word"].casefold()] = (r["word"], r["replacement"])
        return list(merged.values())

    def create_request(self, user: sqlite3.Row, purpose: str, text: str, voice_id: int | None, mood: str | None,
                       params: dict[str, Any] | None, project_id: int | None = None, line_id: int | None = None) -> int:
        text = (text or "").strip()
        if not text:
            raise StudioError("Пустой текст")
        if len(text) > 50_000:
            raise StudioError("Текст длиннее 50 000 символов — разбейте его на реплики проекта")
        self.ensure_space()
        params = clean_params(params)
        with self.db.tx() as c:
            voice = c.execute("select * from voices where id=?", (voice_id,)).fetchone() if voice_id else None
            if not self.voice_visible(user, voice):
                raise StudioError("Выберите голос")
            final = apply_dictionary(text, self.dictionary_entries(c, user["id"], project_id))
            chunks = split_text(final, self.settings.max_chunk_chars)
            language = voice["language"] or "ru"
            if "seed" not in params:
                params["seed"] = secrets.randbelow(2**31 - 1) + 1
            instruct = compose_instruct(voice, mood)
            priority = PRIORITY[purpose]
            t = now()
            cur = c.execute(
                "insert into synth_requests(user_id,purpose,project_id,line_id,text_original,text_final,voice_id,mood,params_json,priority,status,chunk_count,created_at)"
                " values(?,?,?,?,?,?,?,?,?,?,'queued',?,?)",
                (user["id"], purpose, project_id, line_id, text, final, voice["id"], mood, json.dumps(params, ensure_ascii=False), priority, len(chunks), t))
            request_id = cur.lastrowid
            voice_payload = self.voice_payload(voice)
            if voice["kind"] == "sample" and instruct:
                # With the sample's transcript VoxCPM2 switches to Hi-Fi cloning, ignores the instruction
                # and speaks the "(instruct)" prefix aloud. A delivery needs plain cloning from the audio.
                voice_payload = {**voice_payload, "transcript": None}
            for i, chunk in enumerate(chunks):
                payload = {
                    "text": chunk,
                    "instruct": instruct,
                    "language": language,
                    "voice": voice_payload,
                    "params": params,
                    "output": {"format": "wav", "sample_format": "s16"},
                    "request": {"request_id": request_id, "chunk_index": i, "chunk_count": len(chunks), "purpose": purpose},
                }
                c.execute(
                    "insert into jobs(kind,request_id,chunk_index,voice_id,user_id,priority,status,payload_json,chars,created_at)"
                    " values('synth',?,?,?,?,?,'queued',?,?,?)",
                    (request_id, i, voice["id"], user["id"], priority, json.dumps(payload, ensure_ascii=False), len(chunk), t))
        self.notifier.notify()
        return request_id

    def create_transcribe_job(self, user_id: int, voice: sqlite3.Row) -> int:
        payload = {"voice": self.voice_payload(voice), "language": voice["language"] or "ru"}
        job_id = self.db.run(
            "insert into jobs(kind,voice_id,user_id,priority,status,payload_json,created_at) values('transcribe',?,?,?,'queued',?,?)",
            (voice["id"], user_id, PRIORITY["transcribe"], json.dumps(payload, ensure_ascii=False), now()))
        self.notifier.notify()
        return job_id

    def cancel_request(self, user: sqlite3.Row, request_id: int) -> None:
        files: list[str] = []
        with self.db.tx() as c:
            r = c.execute("select * from synth_requests where id=?", (request_id,)).fetchone()
            if r is None or r["user_id"] != user["id"]:
                raise StudioError("Задание не найдено", 404)
            if r["status"] not in ("queued", "running"):
                return
            c.execute("update synth_requests set status='canceled', finished_at=?, error=null where id=?", (now(), request_id))
            c.execute("update jobs set status='canceled', finished_at=? where request_id=? and status='queued'", (now(), request_id))
            c.execute("update jobs set cancel_requested=1 where request_id=? and status='leased'", (request_id,))
            files = [row["result_path"] for row in c.execute("select result_path from jobs where request_id=? and result_path is not null", (request_id,))]
            c.execute("update jobs set result_path=null where request_id=?", (request_id,))
        for f in files:
            self.remove_file(f)

    # ---------- worker side ----------

    def worker_job_view(self, job: sqlite3.Row) -> dict[str, Any]:
        return {
            "job_id": job["id"],
            "lease_id": job["lease_id"],
            "lease_ttl_s": self.settings.lease_ttl_s,
            "kind": job["kind"],
            "attempt": job["attempts"],
            "created_at": job["created_at"],
            "payload": json.loads(job["payload_json"]),
        }

    def lease(self, worker_id: int, kinds: list[str]) -> dict[str, Any] | None:
        kinds = [k for k in kinds if k in ("synth", "transcribe")] or ["synth", "transcribe"]
        marks = ",".join("?" * len(kinds))
        with self.db.tx() as c:
            job = c.execute(
                f"select * from jobs where status='queued' and kind in ({marks}) order by priority desc, id limit 1", tuple(kinds)).fetchone()
            if job is None:
                return None
            lease_id = uuid.uuid4().hex
            t = now()
            c.execute(
                "update jobs set status='leased', lease_id=?, lease_expires_at=?, worker_id=?, attempts=attempts+1, started_at=coalesce(started_at, ?), progress=0, stage='leased' where id=?",
                (lease_id, t + self.settings.lease_ttl_s, worker_id, t, job["id"]))
            if job["request_id"]:
                c.execute("update synth_requests set status='running' where id=? and status='queued'", (job["request_id"],))
            job = c.execute("select * from jobs where id=?", (job["id"],)).fetchone()
        return self.worker_job_view(job)

    def _job_for_worker(self, c: sqlite3.Connection, job_id: int) -> sqlite3.Row:
        job = c.execute("select * from jobs where id=?", (job_id,)).fetchone()
        if job is None:
            raise StudioError("job not found", 404)
        return job

    def heartbeat(self, worker_id: int, job_id: int, lease_id: str, progress: float | None, stage: str | None) -> dict[str, Any]:
        with self.db.tx() as c:
            job = self._job_for_worker(c, job_id)
            if job["status"] != "leased" or job["lease_id"] != lease_id:
                raise StudioError("lease_lost", 409)
            expires = now() + self.settings.lease_ttl_s
            c.execute("update jobs set lease_expires_at=?, progress=?, stage=? where id=?",
                      (expires, progress, (stage or "")[:200] or None, job_id))
            return {"cancel": bool(job["cancel_requested"]), "lease_expires_in_s": self.settings.lease_ttl_s}

    def store_result(self, worker_id: int, job_id: int, lease_id: str, sha256: str, upload: Path,
                     meta: dict[str, Any]) -> dict[str, Any]:
        """Accept a chunk's audio. Idempotent: the same result twice is acknowledged twice."""
        actual = audio.sha256_file(upload)
        if actual != sha256.lower():
            upload.unlink(missing_ok=True)
            raise StudioError("sha256 mismatch", 422)
        try:
            info = audio.wav_info(upload)
        except audio.AudioError as e:
            upload.unlink(missing_ok=True)
            raise StudioError(f"audio is not WAV PCM: {e}", 422)
        finalize_request = None
        with self.db.tx() as c:
            job = self._job_for_worker(c, job_id)
            if job["kind"] != "synth":
                upload.unlink(missing_ok=True)
                raise StudioError("not a synth job", 400)
            if job["status"] == "done":
                upload.unlink(missing_ok=True)
                same = job["result_sha256"] == actual
                return {"ack": True, "stored": same, "reason": "duplicate" if same else "already_done"}
            if job["status"] in ("canceled", "failed") or job["cancel_requested"]:
                c.execute("update jobs set status='canceled', finished_at=coalesce(finished_at, ?), lease_id=null where id=? and status!='failed'", (now(), job_id))
                upload.unlink(missing_ok=True)
                return {"ack": True, "stored": False, "reason": job["status"] if job["status"] == "failed" else "canceled"}
            dest = self.settings.audio_dir / "chunks" / f"{job_id}.wav"
            os.replace(upload, dest)
            result = {k: meta.get(k) for k in ("model", "device", "sample_rate", "details", "worker_version") if meta.get(k) is not None}
            result.update({"duration_ms": info.duration_ms, "sample_rate": info.rate})
            c.execute(
                "update jobs set status='done', result_path=?, result_sha256=?, result_json=?, elapsed_ms=?, finished_at=?, progress=1, stage='done', lease_id=null where id=?",
                (self.rel(dest), actual, json.dumps(result, ensure_ascii=False)[:4000], meta.get("elapsed_ms"), now(), job_id))
            finalize_request = self._refresh_request(c, job["request_id"])
        if finalize_request:
            self.finalize_request(finalize_request)
        return {"ack": True, "stored": True}

    def store_transcript(self, worker_id: int, job_id: int, lease_id: str, transcript: str, meta: dict[str, Any]) -> dict[str, Any]:
        with self.db.tx() as c:
            job = self._job_for_worker(c, job_id)
            if job["kind"] != "transcribe":
                raise StudioError("not a transcribe job", 400)
            if job["status"] == "done":
                return {"ack": True, "stored": False, "reason": "duplicate"}
            if job["status"] in ("canceled", "failed"):
                return {"ack": True, "stored": False, "reason": job["status"]}
            text = (transcript or "").strip()[:5000]
            c.execute("update jobs set status='done', result_json=?, elapsed_ms=?, finished_at=?, progress=1, stage='done', lease_id=null where id=?",
                      (json.dumps({"transcript": text}, ensure_ascii=False), meta.get("elapsed_ms"), now(), job_id))
            c.execute("update voices set transcript=case when transcript is null or transcript='' then ? else transcript end, status=case when status='processing' then 'ready' else status end where id=?",
                      (text, job["voice_id"]))
        return {"ack": True, "stored": True}

    def fail(self, worker_id: int, job_id: int, lease_id: str, error: str, retryable: bool) -> dict[str, Any]:
        finalize = None
        with self.db.tx() as c:
            job = self._job_for_worker(c, job_id)
            if job["status"] != "leased" or job["lease_id"] != lease_id:
                return {"ack": True, "applied": False}
            error = (error or "error")[:1000]
            if job["cancel_requested"] or error == "canceled":
                c.execute("update jobs set status='canceled', error=?, finished_at=?, lease_id=null where id=?", (error, now(), job_id))
            elif retryable and job["attempts"] < self.settings.max_attempts:
                c.execute("update jobs set status='queued', error=?, lease_id=null, lease_expires_at=null, stage='retry' where id=?", (error, job_id))
            else:
                c.execute("update jobs set status='failed', error=?, finished_at=?, lease_id=null where id=?", (error, now(), job_id))
                if job["kind"] == "transcribe":
                    c.execute("update voices set status='ready' where id=? and status='processing'", (job["voice_id"],))
            finalize = self._refresh_request(c, job["request_id"])
        if finalize:
            self.finalize_request(finalize)
        self.notifier.notify()
        return {"ack": True, "applied": True}

    def expire_leases(self) -> int:
        t = now()
        changed = 0
        with self.db.tx() as c:
            for job in c.execute("select * from jobs where status='leased' and lease_expires_at < ?", (t,)).fetchall():
                changed += 1
                if job["cancel_requested"]:
                    c.execute("update jobs set status='canceled', finished_at=?, lease_id=null where id=?", (t, job["id"]))
                elif job["attempts"] >= self.settings.max_attempts:
                    c.execute("update jobs set status='failed', error=coalesce(error,'')||' lease expired', finished_at=?, lease_id=null where id=?", (t, job["id"]))
                    if job["kind"] == "transcribe":
                        c.execute("update voices set status='ready' where id=? and status='processing'", (job["voice_id"],))
                else:
                    c.execute("update jobs set status='queued', lease_id=null, lease_expires_at=null, stage='requeued' where id=?", (job["id"],))
                self._refresh_request(c, job["request_id"])
        if changed:
            log.info("expired %d lease(s)", changed)
            self.notifier.notify()
        return changed

    def _refresh_request(self, c: sqlite3.Connection, request_id: int | None) -> int | None:
        """Recompute a request's status from its jobs. Returns the id when all chunks are done and it needs joining."""
        if not request_id:
            return None
        r = c.execute("select * from synth_requests where id=?", (request_id,)).fetchone()
        if r is None or r["status"] in ("done", "failed", "canceled"):
            return None
        jobs = c.execute("select status, error from jobs where request_id=?", (request_id,)).fetchall()
        statuses = [j["status"] for j in jobs]
        if "failed" in statuses:
            err = next((j["error"] for j in jobs if j["status"] == "failed"), None) or "ошибка синтеза"
            c.execute("update synth_requests set status='failed', error=?, finished_at=? where id=?", (err, now(), request_id))
            c.execute("update jobs set status='canceled' where request_id=? and status='queued'", (request_id,))
            c.execute("update jobs set cancel_requested=1 where request_id=? and status='leased'", (request_id,))
            return None
        if statuses and all(s == "done" for s in statuses):
            return request_id
        if all(s in ("canceled",) for s in statuses):
            c.execute("update synth_requests set status='canceled', finished_at=? where id=?", (now(), request_id))
            return None
        status = "running" if any(s in ("leased", "done") for s in statuses) else "queued"
        c.execute("update synth_requests set status=? where id=?", (status, request_id))
        return None

    def finalize_request(self, request_id: int) -> None:
        with self.db.conn() as c:
            r = c.execute("select * from synth_requests where id=?", (request_id,)).fetchone()
            jobs = c.execute("select * from jobs where request_id=? order by chunk_index", (request_id,)).fetchall()
        if r is None or r["status"] in ("done", "failed", "canceled"):
            return
        dest = self.settings.audio_dir / "takes" / f"{request_id}.wav"
        try:
            parts = [(self.path(j["result_path"]), CHUNK_PAUSE_MS) for j in jobs]
            if len(parts) == 1:
                shutil.copyfile(parts[0][0], dest)
                info = audio.wav_info(dest)
            else:
                info = audio.concat_wavs(parts, dest, self.settings.ffmpeg)
        except (audio.AudioError, StudioError, OSError) as e:
            log.error("join of request %s failed: %s", request_id, e)
            self.db.run("update synth_requests set status='failed', error=?, finished_at=? where id=?", (f"сборка: {e}"[:500], now(), request_id))
            return
        sha = audio.sha256_file(dest)
        with self.db.tx() as c:
            r = c.execute("select * from synth_requests where id=?", (request_id,)).fetchone()
            if r["status"] in ("done", "failed", "canceled"):
                dest.unlink(missing_ok=True)
                return
            cur = c.execute(
                "insert into takes(user_id,request_id,project_id,line_id,kind,audio_path,audio_bytes,sha256,duration_ms,sample_rate,text,voice_id,mood,params_json,created_at)"
                " values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (r["user_id"], request_id, r["project_id"], r["line_id"], r["purpose"], self.rel(dest), dest.stat().st_size, sha,
                 info.duration_ms, info.rate, r["text_original"], r["voice_id"], r["mood"], r["params_json"], now()))
            take_id = cur.lastrowid
            c.execute("update synth_requests set status='done', take_id=?, finished_at=? where id=?", (take_id, now(), request_id))
            if r["purpose"] == "line" and r["line_id"]:
                c.execute("update lines set selected_take_id=? where id=?", (take_id, r["line_id"]))
            chunk_files = [j["result_path"] for j in jobs if j["result_path"]]
            c.execute("update jobs set result_path=null where request_id=?", (request_id,))
        for f in chunk_files:
            self.remove_file(f)
        self._usage_cache = (0.0, 0)

    # ---------- PC state ----------

    def update_worker_status(self, worker_id: int, status: dict[str, Any]) -> None:
        slim = {k: status.get(k) for k in ("state", "message", "worker_version", "gpu", "capabilities", "active_job_id", "models") if k in status}
        self.db.run("update workers set last_seen=?, status_json=? where id=?", (now(), json.dumps(slim, ensure_ascii=False)[:20000], worker_id))

    def touch_worker(self, worker_id: int) -> None:
        self.db.run("update workers set last_seen=? where id=?", (now(), worker_id))

    def pc_status(self) -> dict[str, Any]:
        w = self.db.one("select * from workers where revoked=0 order by last_seen desc limit 1")
        queued = self.db.one("select count(*) n, coalesce(sum(chars),0) chars from jobs where status='queued'")
        running = self.db.one("select count(*) n from jobs where status='leased'")
        speed = self.db.one("select coalesce(sum(chars),0) chars, coalesce(sum(elapsed_ms),0) ms from (select chars, elapsed_ms from jobs where kind='synth' and status='done' and elapsed_ms>0 order by id desc limit 30)")
        cps = (speed["chars"] / (speed["ms"] / 1000)) if speed and speed["ms"] else None
        state: dict[str, Any] = {}
        if w is not None and w["status_json"]:
            try:
                state = json.loads(w["status_json"])
            except ValueError:
                state = {}
        online = bool(w is not None and w["last_seen"] and now() - w["last_seen"] <= self.settings.worker_online_s)
        return {
            "registered": w is not None,
            "online": online,
            "last_seen": w["last_seen"] if w is not None else None,
            "state": state.get("state") if online else "offline",
            "message": state.get("message"),
            "gpu": state.get("gpu"),
            "capabilities": state.get("capabilities") or {},
            "queued_jobs": queued["n"],
            "running_jobs": running["n"],
            "eta_s": int(queued["chars"] / cps) if cps and queued["chars"] else None,
            "chars_per_s": round(cps, 1) if cps else None,
        }

    def param_limits(self) -> dict[str, Any]:
        """Bounds for the advanced settings: what the PC reported, else the contract defaults."""
        caps = (self.pc_status().get("capabilities") or {}).get("params") or {}
        out = {"guidance_scale": {"min": 1.0, "max": 3.0, "default": 2.0, "step": 0.1},
               "num_step": {"min": 4, "max": 30, "default": 10, "step": 1}}
        for k in out:
            if isinstance(caps.get(k), dict):
                for f in ("min", "max", "default"):
                    if isinstance(caps[k].get(f), (int, float)):
                        out[k][f] = caps[k][f]
        return out

    # ---------- housekeeping ----------

    def cleanup(self) -> dict[str, int]:
        cutoff = now() - self.settings.take_retention_days * 86400
        removed = 0
        with self.db.tx() as c:
            stale = c.execute(
                "select id, audio_path from takes where deleted_at is null and keep=0 and created_at < ? and ("
                " kind='preview' or (kind='line' and id not in (select selected_take_id from lines where selected_take_id is not null)))",
                (cutoff,)).fetchall()
            for t in stale:
                c.execute("update takes set deleted_at=? where id=?", (now(), t["id"]))
            c.execute("delete from sessions where expires_at < ?", (now(),))
            c.execute("delete from invites where expires_at < ? and used_at is null", (now() - 86400,))
            orphan_chunks = c.execute(
                "select j.id, j.result_path from jobs j join synth_requests r on r.id=j.request_id where j.result_path is not null and r.status in ('failed','canceled','done')").fetchall()
            for j in orphan_chunks:
                c.execute("update jobs set result_path=null where id=?", (j["id"],))
        for t in stale:
            self.remove_file(t["audio_path"])
            removed += 1
        for j in orphan_chunks:
            self.remove_file(j["result_path"])
        incoming = self.settings.audio_dir / "incoming"
        for f in incoming.iterdir():
            try:
                if time.time() - f.stat().st_mtime > 3600:
                    f.unlink()
            except OSError:
                pass
        self._usage_cache = (0.0, 0)
        return {"takes_removed": removed, "chunks_removed": len(orphan_chunks)}

    def backup(self) -> Path:
        target = self.settings.backups_dir / time.strftime("studio-%Y%m%d-%H%M%S.db", time.gmtime())
        self.db.backup(target)
        backups = sorted(self.settings.backups_dir.glob("studio-*.db"))
        for old in backups[:-7]:
            old.unlink(missing_ok=True)
        return target
