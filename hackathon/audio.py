"""Audio transcription with a Groq Whisper provider and optional local fallback.

No transcript is fabricated when no engine is configured. Results are cached by
audio bytes and language, and long recordings are split into timed WAV parts.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = Path(os.environ.get("TRANSCRIPT_CACHE_DIR", ROOT / "parsed_docs" / ".audio_cache"))
MAX_INPUT_BYTES = int(os.environ.get("MAX_AUDIO_BYTES", 25 * 1024 * 1024))
_local_model: Any = None
_local_model_lock = threading.Lock()


class TranscriptionUnavailable(RuntimeError):
    pass


def _segments_from_response(result: Any, offset: float = 0.0) -> list[dict[str, Any]]:
    out = []
    for seg in getattr(result, "segments", []) or []:
        if isinstance(seg, dict):
            start, end, text = seg.get("start", 0), seg.get("end", 0), seg.get("text", "")
        else:
            start, end, text = getattr(seg, "start", 0), getattr(seg, "end", 0), getattr(seg, "text", "")
        text = str(text).strip()
        if text:
            out.append({"start": round(float(start) + offset, 1), "end": round(float(end) + offset, 1), "text": text})
    if not out:
        text = str(getattr(result, "text", "") or "").strip()
        if text:
            out.append({"start": round(offset, 1), "end": round(offset, 1), "text": text})
    return out


def _make_audio_parts(source: Path, work: Path) -> list[tuple[Path, float]]:
    """Decode to mono 16 kHz WAV in 5-minute parts when ffmpeg is available."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        if source.suffix.lower() in {".wav", ".mp3", ".m4a", ".ogg", ".webm", ".mp4", ".mov"}:
            return [(source, 0.0)]
        raise TranscriptionUnavailable("ffmpeg is needed to decode this audio format")
    pattern = work / "part_%03d.wav"
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
           "-vn", "-ac", "1", "-ar", "16000", "-f", "segment", "-segment_time", "300",
           "-reset_timestamps", "1", str(pattern)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    if proc.returncode:
        raise TranscriptionUnavailable("The uploaded audio could not be decoded")
    paths = sorted(work.glob("part_*.wav"))
    if not paths:
        raise TranscriptionUnavailable("The uploaded file contains no decodable audio")
    return [(path, index * 300.0) for index, path in enumerate(paths)]


def _transcribe_groq(parts: list[tuple[Path, float]], language: str | None) -> tuple[list[dict[str, Any]], str]:
    from groq import Groq

    client = Groq(api_key=os.environ["GROQ_API_KEY"], timeout=90, max_retries=2)
    model = os.environ.get("WHISPER_MODEL", "whisper-large-v3")
    segments: list[dict[str, Any]] = []
    for path, offset in parts:
        with path.open("rb") as stream:
            result = client.audio.transcriptions.create(
                file=(path.name, stream.read()), model=model,
                response_format="verbose_json", temperature=0.0,
                **({"language": language} if language else {}),
            )
        segments.extend(_segments_from_response(result, offset))
    return segments, "groq:" + model


def _transcribe_local(parts: list[tuple[Path, float]], language: str | None) -> tuple[list[dict[str, Any]], str]:
    global _local_model
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise TranscriptionUnavailable("No audio engine is available. Set GROQ_API_KEY or install requirements-audio.txt") from exc
    with _local_model_lock:
        if _local_model is None:
            model_name = os.environ.get("FASTER_WHISPER_MODEL", "small")
            _local_model = WhisperModel(model_name, device=os.environ.get("WHISPER_DEVICE", "cpu"),
                                        compute_type=os.environ.get("WHISPER_COMPUTE_TYPE", "int8"))
    segments: list[dict[str, Any]] = []
    for path, offset in parts:
        rows, _info = _local_model.transcribe(str(path), beam_size=5, vad_filter=True,
                                               language=language or None, condition_on_previous_text=False)
        for seg in rows:
            text = seg.text.strip()
            if text:
                segments.append({"start": round(float(seg.start) + offset, 1),
                                 "end": round(float(seg.end) + offset, 1), "text": text})
    return segments, "faster-whisper"


def transcribe_bytes(data: bytes, filename: str = "audio.wav", language: str | None = None,
                     use_cache: bool = True) -> dict[str, Any]:
    if not data:
        raise ValueError("The audio upload is empty")
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError(f"Audio exceeds the {MAX_INPUT_BYTES // (1024 * 1024)} MB upload limit")
    cache_scope = "|".join((language or "auto", os.environ.get("TRANSCRIBE_PROVIDER", "auto"),
                            os.environ.get("WHISPER_MODEL", "whisper-large-v3"),
                            os.environ.get("FASTER_WHISPER_MODEL", "small")))
    digest = hashlib.sha256(data + cache_scope.encode()).hexdigest()
    cache_file = CACHE_DIR / f"{digest}.json"
    if use_cache and cache_file.exists():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    suffix = Path(filename).suffix.lower()
    if suffix not in {".wav", ".mp3", ".m4a", ".ogg", ".webm", ".mp4", ".mov", ".mpeg", ".mpga"}:
        suffix = ".wav"
    errors = []
    provider = os.environ.get("TRANSCRIBE_PROVIDER", "auto").lower()
    if provider not in {"auto", "groq", "local"}:
        raise ValueError("TRANSCRIBE_PROVIDER must be auto, groq, or local")
    if provider == "groq" and not os.environ.get("GROQ_API_KEY"):
        raise TranscriptionUnavailable("GROQ_API_KEY is empty")
    with tempfile.TemporaryDirectory(prefix="lanesure-audio-") as tmp:
        work = Path(tmp)
        source = work / ("input" + suffix)
        source.write_bytes(data)
        parts = _make_audio_parts(source, work)
        if provider in {"auto", "groq"} and os.environ.get("GROQ_API_KEY"):
            try:
                segments, engine = _transcribe_groq(parts, language)
                provider = engine
            except Exception as exc:
                errors.append("Groq " + type(exc).__name__)
                if provider == "groq":
                    raise TranscriptionUnavailable("Groq transcription failed: " + type(exc).__name__) from exc
        else:
            segments = []
        if not segments and provider in {"auto", "local"}:
            try:
                segments, engine = _transcribe_local(parts, language)
                provider = engine
            except TranscriptionUnavailable:
                if provider == "local":
                    raise
                raise TranscriptionUnavailable("No audio transcription engine is available. Configure GROQ_API_KEY or install requirements-audio.txt")
            except Exception as exc:
                errors.append("Local " + type(exc).__name__)
                raise TranscriptionUnavailable("Local Whisper transcription failed: " + type(exc).__name__) from exc
    if not segments:
        raise TranscriptionUnavailable("No transcription engine returned speech")
    text = " ".join(s["text"] for s in segments).strip()
    if not text:
        raise TranscriptionUnavailable("No speech could be recognized in this audio")
    result = {"text": text, "segments": segments, "language": language or "auto", "provider": provider}
    if use_cache:
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            temp = cache_file.with_suffix(".tmp")
            temp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            temp.replace(cache_file)
        except OSError:
            pass
    return result


def transcribe_path(path: Path, language: str | None = None) -> dict[str, Any]:
    return transcribe_bytes(path.read_bytes(), path.name, language)
