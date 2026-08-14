from __future__ import annotations

import json
import importlib.util
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class TranscriptionError(RuntimeError):
    """An error that can safely be shown in the desktop app."""


class TranscriptionCancelled(RuntimeError):
    """Raised when a running transcription was cancelled by the user."""


@dataclass(frozen=True)
class TranscriptionMediaInfo:
    duration_seconds: float
    audio_codec: str
    size_bytes: int


@dataclass(frozen=True)
class TranscriptSegment:
    start: float
    end: float
    text: str


MODEL_OPTIONS = {
    "Tiny (hurtigst)": "tiny",
    "Base": "base",
    "Small (anbefalet)": "small",
    "Medium": "medium",
    "Turbo": "turbo",
    "Large v3 (mest præcis)": "large-v3",
}

LANGUAGE_OPTIONS = {
    "Automatisk registrering": None,
    "Dansk": "da",
    "Engelsk": "en",
    "Norsk": "no",
    "Svensk": "sv",
    "Tysk": "de",
    "Fransk": "fr",
    "Spansk": "es",
}

SUPPORTED_MEDIA_FORMATS = {
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
    ".m4v",
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".opus",
    ".wma",
}

_SYSTEM_TRUST_ENABLED = False


def enable_system_certificate_store() -> None:
    global _SYSTEM_TRUST_ENABLED
    if _SYSTEM_TRUST_ENABLED:
        return
    try:
        import truststore

        truststore.inject_into_ssl()
    except (ImportError, OSError) as error:
        raise TranscriptionError(
            "Windows' certifikatlager kunne ikke aktiveres til modeldownload."
        ) from error
    _SYSTEM_TRUST_ENABLED = True


def model_cache_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_app_data) if local_app_data else Path.home() / ".cache"
    return root / "Video-vaerksted" / "faster-whisper"


def probe_transcription_media(path: Path) -> TranscriptionMediaInfo:
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as error:
        raise TranscriptionError("FFprobe blev ikke fundet i PATH.") from error
    except subprocess.CalledProcessError as error:
        details = (error.stderr or "Ukendt FFprobe-fejl").strip()
        last_line = details.splitlines()[-1] if details else "Ukendt FFprobe-fejl"
        raise TranscriptionError(f"Mediefilen kunne ikke analyseres: {last_line}") from error

    try:
        payload = json.loads(result.stdout)
        streams = payload.get("streams", [])
        audio = next(stream for stream in streams if stream.get("codec_type") == "audio")
        media_format = payload["format"]
        duration = float(media_format.get("duration") or audio.get("duration"))
    except (KeyError, StopIteration, TypeError, ValueError, json.JSONDecodeError) as error:
        raise TranscriptionError("Filen indeholder ikke et læsbart lydspor.") from error

    if duration <= 0:
        raise TranscriptionError("Lydsporets varighed er ugyldig.")
    return TranscriptionMediaInfo(
        duration_seconds=duration,
        audio_codec=str(audio.get("codec_name") or "ukendt"),
        size_bytes=path.stat().st_size,
    )


def faster_whisper_available() -> bool:
    return importlib.util.find_spec("faster_whisper") is not None


def cuda_device_count() -> int:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count())
    except (ImportError, OSError, RuntimeError, ValueError):
        return 0


def resolve_device(device_choice: str) -> tuple[str, str, bool]:
    if device_choice == "CPU":
        return "cpu", "int8", False
    if device_choice == "NVIDIA GPU":
        if cuda_device_count() < 1:
            raise TranscriptionError("Der blev ikke fundet en tilgængelig NVIDIA-GPU.")
        return "cuda", "float16", False
    if device_choice == "Automatisk" and cuda_device_count() > 0:
        return "cuda", "float16", True
    return "cpu", "int8", False


def transcribe_media(
    input_path: Path,
    *,
    model_name: str,
    language: str | None,
    device_choice: str,
    strict_filter: bool,
    duration_seconds: float,
    should_cancel: Callable[[], bool],
    on_phase: Callable[[str], None],
    on_progress: Callable[[int], None],
    on_segment: Callable[[TranscriptSegment], None],
) -> tuple[list[TranscriptSegment], str, float, int]:
    enable_system_certificate_store()
    try:
        from faster_whisper import WhisperModel
    except (ImportError, OSError) as error:
        raise TranscriptionError(
            "Faster-Whisper er ikke installeret. Installér requirements-desktop.txt igen."
        ) from error

    if model_name not in MODEL_OPTIONS.values():
        raise TranscriptionError(f"Ukendt Whisper-model: {model_name}")

    device, compute_type, automatic_gpu = resolve_device(device_choice)
    cache_directory = model_cache_directory()
    try:
        cache_directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise TranscriptionError(f"Modelmappen kunne ikke oprettes: {error}") from error

    if should_cancel():
        raise TranscriptionCancelled()
    on_phase(
        f"Indlæser {model_name}-modellen på "
        f"{'NVIDIA GPU' if device == 'cuda' else 'CPU'} …"
    )
    try:
        model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            download_root=str(cache_directory),
        )
    except Exception as error:
        if device != "cuda" or not automatic_gpu:
            raise TranscriptionError(f"Whisper-modellen kunne ikke indlæses: {error}") from error
        on_phase("GPU kunne ikke startes; fortsætter automatisk på CPU …")
        try:
            model = WhisperModel(
                model_name,
                device="cpu",
                compute_type="int8",
                download_root=str(cache_directory),
            )
        except Exception as cpu_error:
            raise TranscriptionError(
                f"Whisper-modellen kunne ikke indlæses på CPU: {cpu_error}"
            ) from cpu_error

    if should_cancel():
        raise TranscriptionCancelled()
    on_phase("Transskriberer lydsporet …")
    try:
        generated_segments, info = model.transcribe(
            str(input_path),
            language=language,
            task="transcribe",
            beam_size=5,
            temperature=0.0,
            condition_on_previous_text=False,
            repetition_penalty=1.08,
            no_repeat_ngram_size=3,
            compression_ratio_threshold=2.2 if strict_filter else 2.4,
            log_prob_threshold=-0.8 if strict_filter else -1.0,
            no_speech_threshold=0.5 if strict_filter else 0.6,
            word_timestamps=True,
            hallucination_silence_threshold=1.5,
            language_detection_threshold=0.65,
            language_detection_segments=3,
            vad_filter=True,
            vad_parameters={
                "threshold": 0.65 if strict_filter else 0.5,
                "min_speech_duration_ms": 250,
                "min_silence_duration_ms": 700,
                "speech_pad_ms": 250,
            },
        )
        segments: list[TranscriptSegment] = []
        filtered_count = 0
        for generated in generated_segments:
            if should_cancel():
                raise TranscriptionCancelled()
            progress = int(
                min(99.0, float(generated.end) / max(duration_seconds, 0.001) * 100)
            )
            on_progress(progress)
            text = str(generated.text).strip()
            if not text:
                continue
            if strict_filter and (
                float(generated.no_speech_prob) >= 0.55
                or float(generated.avg_logprob) < -0.85
                or float(generated.compression_ratio) > 2.2
            ):
                filtered_count += 1
                continue
            segment = TranscriptSegment(
                start=max(0.0, float(generated.start)),
                end=max(float(generated.start), float(generated.end)),
                text=text,
            )
            segments.append(segment)
            on_segment(segment)
    except TranscriptionCancelled:
        raise
    except Exception as error:
        raise TranscriptionError(f"Transskriptionen mislykkedes: {error}") from error

    detected_language = str(getattr(info, "language", language or "ukendt"))
    language_probability = float(getattr(info, "language_probability", 0.0) or 0.0)
    on_progress(100)
    return segments, detected_language, language_probability, filtered_count


def _format_timestamp(seconds: float, *, decimal_marker: str) -> str:
    milliseconds = max(0, round(seconds * 1000))
    total_seconds, millis = divmod(milliseconds, 1000)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{decimal_marker}{millis:03d}"


def transcript_as_text(segments: list[TranscriptSegment]) -> str:
    return "\n".join(segment.text.strip() for segment in segments if segment.text.strip()) + "\n"


def transcript_as_srt(segments: list[TranscriptSegment]) -> str:
    blocks = []
    for index, segment in enumerate(segments, start=1):
        blocks.append(
            f"{index}\n"
            f"{_format_timestamp(segment.start, decimal_marker=',')} --> "
            f"{_format_timestamp(segment.end, decimal_marker=',')}\n"
            f"{segment.text.strip()}"
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def transcript_as_vtt(segments: list[TranscriptSegment]) -> str:
    blocks = ["WEBVTT"]
    for segment in segments:
        blocks.append(
            f"{_format_timestamp(segment.start, decimal_marker='.')} --> "
            f"{_format_timestamp(segment.end, decimal_marker='.')}\n"
            f"{segment.text.strip()}"
        )
    return "\n\n".join(blocks) + "\n"


def write_transcript(path: Path, format_name: str, segments: list[TranscriptSegment]) -> None:
    exporters = {
        "TXT": transcript_as_text,
        "SRT": transcript_as_srt,
        "VTT": transcript_as_vtt,
    }
    try:
        content = exporters[format_name](segments)
    except KeyError as error:
        raise TranscriptionError(f"Ukendt eksportformat: {format_name}") from error
    try:
        path.write_text(content, encoding="utf-8-sig" if format_name == "TXT" else "utf-8")
    except OSError as error:
        raise TranscriptionError(f"Transskriptionen kunne ikke gemmes: {error}") from error
