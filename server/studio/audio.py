"""Audio helpers: WAV checks and joining in pure Python, ffmpeg for conversion when it is installed."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path


class AudioError(Exception):
    pass


@dataclass(frozen=True)
class WavInfo:
    channels: int
    sample_width: int
    rate: int
    frames: int

    @property
    def duration_ms(self) -> int:
        return int(self.frames * 1000 / self.rate) if self.rate else 0

    @property
    def params(self) -> tuple[int, int, int]:
        return (self.channels, self.sample_width, self.rate)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def wav_info(path: Path) -> WavInfo:
    try:
        with wave.open(str(path), "rb") as w:
            return WavInfo(w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes())
    except (wave.Error, EOFError, OSError) as e:
        raise AudioError(f"не WAV PCM: {e}") from e


def cut_wav(src: Path, dest: Path, length_ms: int | None = None) -> WavInfo:
    """Copy the first length_ms of a WAV PCM file (all of it when length_ms is None)."""
    try:
        with wave.open(str(src), "rb") as r:
            params = r.getparams()
            frames = r.getnframes() if length_ms is None else min(r.getnframes(), int(r.getframerate() * length_ms / 1000))
            data = r.readframes(frames)
        with wave.open(str(dest), "wb") as w:
            w.setparams(params)
            w.writeframes(data)
    except (wave.Error, EOFError) as e:
        raise AudioError(f"не WAV PCM: {e}") from e
    return wav_info(dest)


def ffmpeg_path(ffmpeg: str) -> str | None:
    if os.path.sep in ffmpeg:
        return ffmpeg if os.access(ffmpeg, os.X_OK) else None
    return shutil.which(ffmpeg)


def _run_ffmpeg(ffmpeg: str, args: list[str], timeout: int = 180) -> None:
    exe = ffmpeg_path(ffmpeg)
    if not exe:
        raise AudioError("ffmpeg не установлен на VPS")
    proc = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
                          capture_output=True, timeout=timeout)
    if proc.returncode != 0:
        raise AudioError("ffmpeg: " + proc.stderr.decode(errors="replace")[-500:])


def to_pcm_wav(ffmpeg: str, src: Path, out: Path, rate: int, channels: int = 1) -> WavInfo:
    _run_ffmpeg(ffmpeg, ["-i", str(src), "-vn", "-ac", str(channels), "-ar", str(rate), "-sample_fmt", "s16", "-f", "wav", str(out)])
    return wav_info(out)


def concat_wavs(parts: list[tuple[Path, int]], out: Path, ffmpeg: str) -> WavInfo:
    """Join WAV files; each part is (path, pause after it in ms). Converts with ffmpeg if formats differ."""
    if not parts:
        raise AudioError("нечего собирать")
    infos = [wav_info(p) for p, _ in parts]
    target = infos[0].params
    tmpdir = None
    try:
        if any(i.params != target or i.sample_width != 2 for i in infos):
            tmpdir = Path(tempfile.mkdtemp(prefix="concat-", dir=out.parent))
            rate = max(i.rate for i in infos)
            converted = []
            for n, (p, pause) in enumerate(parts):
                dst = tmpdir / f"{n}.wav"
                to_pcm_wav(ffmpeg, p, dst, rate)
                converted.append((dst, pause))
            parts = converted
            target = (1, 2, rate)
        channels, width, rate = target
        tmp_out = out.with_suffix(".part")
        frames_total = 0
        with wave.open(str(tmp_out), "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(width)
            w.setframerate(rate)
            for n, (p, pause) in enumerate(parts):
                with wave.open(str(p), "rb") as r:
                    while True:
                        chunk = r.readframes(65536)
                        if not chunk:
                            break
                        w.writeframes(chunk)
                    frames_total += r.getnframes()
                if pause > 0 and n < len(parts) - 1:
                    silence_frames = int(rate * pause / 1000)
                    w.writeframes(b"\x00" * silence_frames * channels * width)
                    frames_total += silence_frames
        os.replace(tmp_out, out)
        return WavInfo(channels, width, rate, frames_total)
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)


def to_mp3(ffmpeg: str, wav: Path, out: Path) -> None:
    tmp = out.with_suffix(".part.mp3")
    _run_ffmpeg(ffmpeg, ["-i", str(wav), "-codec:a", "libmp3lame", "-q:a", "2", str(tmp)])
    os.replace(tmp, out)


TRIM = ("silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.15,areverse,"
        "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.15,areverse")


def prepare_sample(ffmpeg: str, src: Path, out: Path, rate: int = 48000) -> WavInfo:
    """Turn an uploaded or recorded sample into mono 16-bit WAV with the edges' silence trimmed."""
    if ffmpeg_path(ffmpeg):
        _run_ffmpeg(ffmpeg, ["-i", str(src), "-vn", "-af", TRIM, "-ac", "1", "-ar", str(rate), "-sample_fmt", "s16", "-f", "wav", str(out)])
        return wav_info(out)
    info = wav_info(src)  # without ffmpeg only WAV PCM is accepted as is
    shutil.copyfile(src, out)
    return info
