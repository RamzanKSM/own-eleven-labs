"""Settings from the environment. Nothing secret lives in the repository."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    base_url: str
    cookie_secure: bool
    ffmpeg: str
    storage_cap_bytes: int
    take_retention_days: int
    lease_ttl_s: int
    max_attempts: int
    worker_online_s: int
    max_upload_bytes: int
    max_chunk_chars: int
    codex_enabled: bool
    codex_bin: str
    codex_home: Path
    codex_default_model: str
    codex_default_effort: str
    codex_idle_stop_s: int
    codex_turn_timeout_s: int
    moods: list[str] = field(default_factory=list)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "studio.db"

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def codex_workdir(self) -> Path:
        return self.data_dir / "codex-workdir"


DEFAULT_MOODS = ["нейтрально", "тепло", "радостно", "спокойно", "грустно", "взволнованно", "шёпотом", "торжественно"]


def load_settings() -> Settings:
    home = Path.home()
    data_dir = Path(os.environ.get("STUDIO_DATA_DIR", home / ".local/share/own-eleven-labs/data")).expanduser()
    codex_home = Path(os.environ.get("STUDIO_CODEX_HOME", home / ".local/share/own-eleven-labs/codex-home")).expanduser()
    moods = [m.strip() for m in os.environ.get("STUDIO_MOODS", "").split(",") if m.strip()] or DEFAULT_MOODS
    return Settings(
        data_dir=data_dir,
        base_url=os.environ.get("STUDIO_BASE_URL", "https://voice.rmzn.net").rstrip("/"),
        cookie_secure=_bool("STUDIO_COOKIE_SECURE", True),
        ffmpeg=os.environ.get("STUDIO_FFMPEG", "ffmpeg"),
        storage_cap_bytes=_int("STUDIO_STORAGE_CAP_BYTES", 3 * 1024**3),
        take_retention_days=_int("STUDIO_TAKE_RETENTION_DAYS", 30),
        lease_ttl_s=_int("STUDIO_LEASE_TTL_S", 60),
        max_attempts=_int("STUDIO_MAX_ATTEMPTS", 3),
        worker_online_s=_int("STUDIO_WORKER_ONLINE_S", 45),
        max_upload_bytes=_int("STUDIO_MAX_UPLOAD_BYTES", 60 * 1024**2),
        max_chunk_chars=_int("STUDIO_MAX_CHUNK_CHARS", 400),
        codex_enabled=_bool("STUDIO_CODEX_ENABLED", True),
        codex_bin=os.environ.get("STUDIO_CODEX_BIN", str(home / ".local/share/own-eleven-labs/bin/codex")),
        codex_home=codex_home,
        codex_default_model=os.environ.get("STUDIO_CODEX_MODEL", ""),
        codex_default_effort=os.environ.get("STUDIO_CODEX_EFFORT", "medium"),
        codex_idle_stop_s=_int("STUDIO_CODEX_IDLE_STOP_S", 600),
        codex_turn_timeout_s=_int("STUDIO_CODEX_TURN_TIMEOUT_S", 240),
        moods=moods,
    )
