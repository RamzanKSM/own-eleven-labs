"""Windows GPU worker for the studio v1 API."""
import hashlib
import io
import json
import msvcrt
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
import wave

import requests

FACTORY = Path(os.getenv("VIDEO_FACTORY", r"D:\DeveloperStaff\youtube"))
STATE = Path(os.environ["LOCALAPPDATA"]) / "LimanVoice"
BASE = "https://voice.rmzn.net/api/worker/v1"
LOCAL = "http://127.0.0.1:13900"
ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")


class Worker:
    def __init__(self):
        STATE.mkdir(exist_ok=True)
        self.cache = STATE / "voices"
        self.cache.mkdir(exist_ok=True)
        self.db = sqlite3.connect(STATE / "outbox.sqlite")
        self.db.execute("CREATE TABLE IF NOT EXISTS pending(job INTEGER PRIMARY KEY, route TEXT, meta TEXT, audio BLOB)")
        self.version = None
        self.job = None
        self.stage = "waiting_gpu"
        self.cancel = threading.Event()

    def api(self, method, path, **kwargs):
        token = (STATE / "token.txt").read_text(encoding="utf-8-sig").strip()
        return requests.request(method, BASE + path, headers={"Authorization": "Bearer " + token},
                                timeout=(8, 35), allow_redirects=False, **kwargs)

    def sample(self, sample):
        sha = sample["sha256"]
        if not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError("invalid digest")
        path = self.cache / (sha + ".wav")
        if not path.exists():
            url = sample["url"].removeprefix("/api/worker/v1")
            if not url.startswith("/voices/"):
                raise ValueError("invalid sample URL")
            response = self.api("GET", url)
            response.raise_for_status()
            if hashlib.sha256(response.content).hexdigest() != sha:
                raise ValueError("sample checksum mismatch")
            tmp = path.with_suffix(".part")
            tmp.write_bytes(response.content)
            tmp.replace(path)
        return path

    def status(self):
        job = self.job
        response = self.api("POST", "/status", json={
            "worker_version": "windows-1", "active_job_id": job and job["job_id"],
            "state": "gpu_busy" if job and self.stage == "waiting_gpu" else "busy" if job else "idle",
            "message": self.stage if job else "Свободен",
            "models": {"tts": "voxcpm2", "asr": "whisper-large-v3-turbo"},
            "capabilities": {"kinds": ["synth", "transcribe"]}})
        response.raise_for_status()
        return response.json()["voices_version"]

    def sync(self, version):
        if version == self.version:
            return
        response = self.api("GET", "/voices")
        response.raise_for_status()
        manifest = response.json()
        keep = {self.sample(sample) for sample in manifest["voices"]}
        for path in self.cache.glob("*.wav"):
            if path not in keep:
                path.unlink()
        self.version = manifest["voices_version"]

    def monitor(self, job, stop):
        while not stop.is_set():
            try:
                response = self.api("POST", f"/jobs/{job['job_id']}/heartbeat",
                                    json={"lease_id": job["lease_id"], "stage": self.stage})
                if response.ok and response.json().get("cancel"):
                    self.cancel.set()
                self.status()
            except requests.RequestException:
                pass
            stop.wait(10)

    def compute(self, job):
        p = job["payload"]
        voice = p["voice"]
        sample = self.sample(voice["sample"]) if voice["kind"] == "sample" else None
        with (FACTORY / ".locks/gpu.lock").open("a+b") as lock:
            while not self.cancel.is_set():
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    self.cancel.wait(1)
            if self.cancel.is_set():
                raise InterruptedError()
            # Release the video pipeline's idle model before loading our own.
            try:
                requests.post("http://127.0.0.1:3900/unload", timeout=60).raise_for_status()
            except requests.ConnectionError:
                pass
            if job["kind"] == "transcribe":
                self.stage = "transcribing"
                code = ("import whisper,sys,json; m=whisper.load_model(sys.argv[1],device='cuda'); "
                        "print(json.dumps(m.transcribe(sys.argv[2],language=sys.argv[3],fp16=False)['text']))")
                model = FACTORY.parent / "tools/models/whisper/large-v3-turbo.pt"
                env = dict(ENV, PATH=str(FACTORY.parent / "tools/ffmpeg/bin") + os.pathsep + ENV["PATH"])
                result = subprocess.check_output([sys.executable, "-c", code, str(model), str(sample), p["language"]],
                                                 env=env, timeout=600, stderr=subprocess.DEVNULL)
                return "transcript", {"text": json.loads(result.splitlines()[-1]), "language": p["language"]}, None
            self.stage = "loading_model"
            proc = subprocess.Popen([sys.executable, str(FACTORY / "tools/win/tts_server.py"), "--port", "13900"],
                                    env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for _ in range(120):
                    if self.cancel.is_set():
                        raise InterruptedError()
                    if proc.poll() is not None:
                        raise RuntimeError("TTS startup failed")
                    try:
                        requests.get(LOCAL + "/health", timeout=2).raise_for_status()
                        break
                    except requests.ConnectionError:
                        time.sleep(1)
                else:
                    raise TimeoutError("TTS startup")
                fields = {k: (None, str(v)) for k,v in p["params"].items() if k in ("seed","guidance_scale","num_step")}
                fields["text"] = (None, p["text"])
                if p.get("instruct"):
                    fields["instruct"] = (None, p["instruct"])
                if sample:
                    fields["ref_audio"] = ("ref.wav", sample.read_bytes(), "audio/wav")
                    if voice.get("transcript"):
                        fields["ref_text"] = (None, voice["transcript"])
                self.stage = "generating"
                res = requests.post(LOCAL + "/generate", files=fields, timeout=900)
                res.raise_for_status()
                with wave.open(io.BytesIO(res.content)) as wav:
                    rate = wav.getframerate()
                return "result", {"sha256": hashlib.sha256(res.content).hexdigest(), "sample_rate": rate,
                                  "model": "voxcpm2", "ignored": list(filter(None,res.headers.get("X-Ignored","").split(",")))}, res.content
            finally:
                proc.terminate()
                proc.wait()

    def perform(self, job):
        self.job = job
        self.stage = "waiting_gpu"
        self.cancel.clear()
        stop = threading.Event()
        monitor = threading.Thread(target=self.monitor, args=(job, stop))
        monitor.start()
        start = time.monotonic()
        try:
            route, meta, audio = self.compute(job)
            meta["elapsed_ms"] = round((time.monotonic()-start)*1000)
        except Exception as exc:
            route, meta, audio = "fail", {"error": type(exc).__name__, "retryable": True}, None
        finally:
            stop.set()
            monitor.join()
        if self.cancel.is_set():
            route, meta, audio = "fail", {"error": "canceled", "retryable": False}, None
        meta["lease_id"] = job["lease_id"]
        with self.db:
            self.db.execute("INSERT INTO pending VALUES (?,?,?,?)", (job["job_id"], route, json.dumps(meta), audio))
        self.job = None

    def flush(self):
        for job, route, meta, audio in self.db.execute("SELECT * FROM pending").fetchall():
            endpoint = f"/jobs/{job}/"
            if audio is None:
                res = self.api("POST", endpoint + route, json=json.loads(meta))
            else:
                for _ in range(2):
                    res = self.api("POST", endpoint + route, data={"meta":meta},files={"audio":("result.wav",audio,"audio/wav")})
                    if res.status_code != 422:
                        break
                if res.status_code == 422:
                    res = self.api("POST", endpoint+"fail",json={"lease_id":json.loads(meta)["lease_id"],"error":"WAV rejected","retryable":True})
            if res.status_code != 404 and not (route == "fail" and res.status_code == 409):
                res.raise_for_status()
                if res.json().get("ack") is not True:
                    raise ValueError("missing acknowledgement")
            with self.db:
                self.db.execute("DELETE FROM pending WHERE job=?", (job,))

    def run(self):
        delay = 2
        while True:
            try:
                self.flush()
                self.sync(self.status())
                r = self.api("POST","/lease",json={"wait_s":12,"kinds":["synth","transcribe"]})
                r.raise_for_status()
                if r.status_code != 204:
                    self.perform(r.json())
                delay = 2
            except (OSError, ValueError, requests.RequestException) as exc:
                print(time.strftime("%F %T"),type(exc).__name__,flush=True)
                unauthorized = getattr(getattr(exc,"response",None),"status_code",None) == 401
                time.sleep(300 if unauthorized else delay)
                delay = min(60,delay*2)


if __name__ == "__main__":
    Worker().run()
