from __future__ import annotations

import json
import subprocess
from pathlib import Path


class VideoProcessingError(RuntimeError):
    """An error that can safely be shown in the app."""


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as error:
        raise VideoProcessingError(f"Programmet '{command[0]}' blev ikke fundet.") from error
    except subprocess.CalledProcessError as error:
        details = (error.stderr or error.stdout or "Ukendt FFmpeg-fejl").strip()
        last_line = details.splitlines()[-1] if details else "Ukendt FFmpeg-fejl"
        raise VideoProcessingError(f"Videoen kunne ikke behandles: {last_line}") from error


def get_duration(input_path: Path) -> float:
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(input_path),
        ]
    )
    try:
        duration = float(json.loads(result.stdout)["format"]["duration"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise VideoProcessingError("Videoens varighed kunne ikke aflæses.") from error

    if duration <= 0:
        raise VideoProcessingError("Videoens varighed er ugyldig.")
    return duration


def trim_video(
    input_path: Path,
    output_path: Path,
    *,
    start_seconds: float,
    end_seconds: float,
) -> None:
    if start_seconds < 0 or end_seconds <= start_seconds:
        raise VideoProcessingError("Det valgte tidsinterval er ugyldigt.")

    clip_duration = end_seconds - start_seconds
    _run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{start_seconds:.3f}",
            "-i",
            str(input_path),
            "-t",
            f"{clip_duration:.3f}",
            "-map",
            "0:v?",
            "-map",
            "0:a?",
            "-map",
            "0:s?",
            "-c",
            "copy",
            "-avoid_negative_ts",
            "make_zero",
            str(output_path),
        ]
    )

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise VideoProcessingError("FFmpeg oprettede ikke en gyldig outputfil.")
