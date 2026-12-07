"""A stand-in for the Windows node that follows docs/WORKER_CONTRACT.md.

It produces a quiet tone instead of speech, so the whole path (lease, heartbeat, cancel, upload with ack, outbox after a
lost connection, sample cache) can be checked on the VPS before the real node is ready, and the Windows agent has a
reference client to compare with.

    STUDIO_WORKER_TOKEN=… python -m tools.mock_worker --base-url http://127.0.0.1:8795 [--seconds-per-char 0.02] [--once]
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import os
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path

import httpx

VERSION = "mock-0.1.0"


def tone_wav(seconds: float, rate: int = 48000, freq: float = 440.0) -> bytes:
    frames = int(seconds * rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<h", int(1200 * math.sin(2 * math.pi * freq * n / rate))) for n in range(frames)))
    return buf.getvalue()


class MockWorker:
    def __init__(self, base_url: str, token: str, state_dir: Path, seconds_per_char: float):
        self.base = base_url.rstrip("/") + "/api/worker/v1"
        self.http = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=httpx.Timeout(40, connect=10))
        self.cache = state_dir / "voices"
        self.outbox = state_dir / "outbox"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.spc = seconds_per_char
        self.voices_version = None
        self.last_status = 0.0

    def log(self, *a) -> None:
        print(time.strftime("%H:%M:%S"), *a, flush=True)

    def status(self, state: str, message: str, job_id: int | None = None) -> None:
        r = self.http.post(self.base + "/status", json={
            "worker_version": VERSION, "state": state, "message": message, "active_job_id": job_id,
            "gpu": {"name": "mock", "lock": "studio" if state == "busy" else "free"},
            "models": {"tts": "mock-tone", "tts_loaded": state == "busy"},
            "capabilities": {"kinds": ["synth", "transcribe"], "output": {"format": "wav", "sample_rate": 48000, "channels": 1, "sample_format": "s16"},
                             "params": {"guidance_scale": {"min": 1.0, "max": 3.0, "default": 2.0}, "num_step": {"min": 4, "max": 30, "default": 10}}},
        })
        r.raise_for_status()
        self.last_status = time.time()
        if r.json().get("voices_version") != self.voices_version:
            self.sync_voices()

    def sync_voices(self) -> None:
        manifest = self.http.get(self.base + "/voices").json()
        wanted = {v["sha256"]: v for v in manifest["voices"]}
        for sha, v in wanted.items():
            target = self.cache / f"{sha}.wav"
            if target.exists():
                continue
            data = self.http.get(self.base.rsplit("/api/worker/v1", 1)[0] + v["url"]).content
            if hashlib.sha256(data).hexdigest() != sha:
                self.log("sample", v["voice_id"], "sha mismatch, skipped")
                continue
            tmp = target.with_suffix(".part")
            tmp.write_bytes(data)
            tmp.rename(target)
            self.log("cached sample of voice", v["voice_id"])
        for f in self.cache.glob("*.wav"):
            if f.stem not in wanted:
                f.unlink()
                self.log("removed sample", f.stem[:12])
        self.voices_version = manifest["voices_version"]

    def heartbeat(self, job: dict, stage: str, progress: float | None) -> bool:
        """Returns True when the job should stop (canceled)."""
        try:
            r = self.http.post(f"{self.base}/jobs/{job['job_id']}/heartbeat", json={"lease_id": job["lease_id"], "stage": stage, "progress": progress})
        except httpx.HTTPError as e:
            self.log("heartbeat failed:", e)
            return False
        if r.status_code == 409:
            self.log("lease lost for job", job["job_id"], "— finishing and uploading anyway")
            return False
        return bool(r.json().get("cancel"))

    def flush_outbox(self) -> None:
        for meta_file in sorted(self.outbox.glob("*.json")):
            meta = json.loads(meta_file.read_text())
            wav = meta_file.with_suffix(".wav")
            job_id = meta.pop("job_id")
            delay = 2
            while True:
                try:
                    with open(wav, "rb") as f:
                        r = self.http.post(f"{self.base}/jobs/{job_id}/result", data={"meta": json.dumps(meta)}, files={"audio": ("result.wav", f, "audio/wav")})
                    if r.status_code in (200, 404):
                        self.log("upload job", job_id, "→", r.status_code, r.text[:120])
                        wav.unlink(missing_ok=True)
                        meta_file.unlink(missing_ok=True)
                        break
                    if r.status_code == 422:
                        self.log("upload rejected:", r.text[:200])
                        self.http.post(f"{self.base}/jobs/{job_id}/fail", json={"lease_id": meta["lease_id"], "error": "upload rejected", "retryable": True})
                        wav.unlink(missing_ok=True)
                        meta_file.unlink(missing_ok=True)
                        break
                    self.log("upload job", job_id, "→", r.status_code, "retry in", delay)
                except httpx.HTTPError as e:
                    self.log("upload job", job_id, "network error:", e, "retry in", delay)
                time.sleep(delay)
                delay = min(60, delay * 2)

    def run_job(self, job: dict) -> None:
        p = job["payload"]
        self.log("job", job["job_id"], job["kind"], "attempt", job["attempt"])
        if job["kind"] == "transcribe":
            if self.heartbeat(job, "transcribing", 0.5):
                self.http.post(f"{self.base}/jobs/{job['job_id']}/fail", json={"lease_id": job["lease_id"], "error": "canceled", "retryable": False})
                return
            self.http.post(f"{self.base}/jobs/{job['job_id']}/transcript", json={"lease_id": job["lease_id"], "text": "Пробная расшифровка образца.", "elapsed_ms": 50})
            return
        voice = p["voice"]
        if voice["kind"] == "sample" and not (self.cache / f"{voice['sample']['sha256']}.wav").exists():
            self.sync_voices()
        seconds = max(0.4, len(p["text"]) * 0.06)
        work = max(0.2, len(p["text"]) * self.spc)
        started = time.time()
        steps = max(1, int(work / 2))
        for n in range(steps):
            if self.heartbeat(job, "generating", n / steps):
                self.log("job", job["job_id"], "canceled")
                self.http.post(f"{self.base}/jobs/{job['job_id']}/fail", json={"lease_id": job["lease_id"], "error": "canceled", "retryable": False})
                return
            time.sleep(work / steps)
        data = tone_wav(seconds, freq=330 + (p["params"].get("seed", 0) % 300))
        sha = hashlib.sha256(data).hexdigest()
        fd, path = tempfile.mkstemp(dir=self.outbox, suffix=".wav")
        os.close(fd)
        stem = Path(path).with_suffix("")
        Path(path).write_bytes(data)
        (stem.with_suffix(".json")).write_text(json.dumps({"job_id": job["job_id"], "lease_id": job["lease_id"], "sha256": sha,
                                                           "elapsed_ms": int((time.time() - started) * 1000), "model": "mock-tone", "sample_rate": 48000}))
        self.heartbeat(job, "uploading", 1.0)
        self.flush_outbox()

    def loop(self, once: bool) -> None:
        self.status("starting", "Запускается")
        self.flush_outbox()
        delay = 2
        while True:
            try:
                if time.time() - self.last_status > 15:
                    self.status("idle", "Свободен")
                r = self.http.post(self.base + "/lease", json={"wait_s": 25, "kinds": ["synth", "transcribe"]})
                if r.status_code == 401:
                    self.log("token rejected; sleeping 5 min")
                    time.sleep(300)
                    continue
                r.raise_for_status()
                delay = 2
                if r.status_code == 204:
                    if once:
                        return
                    continue
                job = r.json()
                self.status("busy", "Озвучивает", job["job_id"])
                self.run_job(job)
                self.status("idle", "Свободен")
            except httpx.HTTPError as e:
                self.log("network:", e, "retry in", delay)
                time.sleep(delay)
                delay = min(60, delay * 2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default=os.environ.get("STUDIO_URL", "http://127.0.0.1:8795"))
    ap.add_argument("--state-dir", default=os.environ.get("MOCK_WORKER_DIR", str(Path(tempfile.gettempdir()) / "oel-mock-worker")))
    ap.add_argument("--seconds-per-char", type=float, default=0.02)
    ap.add_argument("--once", action="store_true", help="exit when the queue is empty")
    args = ap.parse_args()
    token = os.environ.get("STUDIO_WORKER_TOKEN")
    if not token:
        print("set STUDIO_WORKER_TOKEN", file=sys.stderr)
        return 2
    MockWorker(args.base_url, token, Path(args.state_dir), args.seconds_per_char).loop(args.once)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
