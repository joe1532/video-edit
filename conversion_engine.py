from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


class ConversionError(RuntimeError):
    """An error that can safely be shown in the desktop app."""


@dataclass(frozen=True)
class MediaInfo:
    duration_seconds: float
    width: int
    height: int
    video_codec: str
    audio_codec: str | None
    frame_rate: float | None
    container: str
    size_bytes: int


CONTAINER_EXTENSIONS = {
    "MP4": ".mp4",
    "MOV": ".mov",
    "MKV": ".mkv",
    "WebM": ".webm",
    "AVI": ".avi",
}

CONTAINER_CODECS = {
    "MP4": ["H.264", "H.265"],
    "MOV": ["H.264", "H.265"],
    "MKV": ["H.264", "H.265", "VP9", "AV1"],
    "WebM": ["VP9", "AV1"],
    "AVI": ["MPEG-4", "H.264"],
}

VIDEO_ENCODERS = {
    "H.264": "libx264",
    "H.265": "libx265",
    "VP9": "libvpx-vp9",
    "AV1": "libsvtav1",
    "MPEG-4": "mpeg4",
}

RESOLUTION_HEIGHTS = {
    "Original": None,
    "2160p (4K)": 2160,
    "1440p": 1440,
    "1080p": 1080,
    "720p": 720,
    "480p": 480,
}

QUALITY_CRF = {
    "H.264": {"Høj": 18, "Balanceret": 23, "Mindre fil": 28},
    "H.265": {"Høj": 20, "Balanceret": 25, "Mindre fil": 30},
    "VP9": {"Høj": 24, "Balanceret": 32, "Mindre fil": 40},
    "AV1": {"Høj": 22, "Balanceret": 30, "Mindre fil": 38},
    "MPEG-4": {"Høj": 2, "Balanceret": 5, "Mindre fil": 8},
}


def _parse_frame_rate(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        numerator, denominator = value.split("/", maxsplit=1)
        denominator_value = float(denominator)
        return float(numerator) / denominator_value if denominator_value else None
    except (ValueError, ZeroDivisionError):
        return None


def probe_media(path: Path) -> MediaInfo:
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
        raise ConversionError("FFprobe blev ikke fundet i PATH.") from error
    except subprocess.CalledProcessError as error:
        details = (error.stderr or "Ukendt FFprobe-fejl").strip()
        raise ConversionError(f"Videoen kunne ikke analyseres: {details.splitlines()[-1]}") from error

    try:
        payload = json.loads(result.stdout)
        streams = payload.get("streams", [])
        video = next(stream for stream in streams if stream.get("codec_type") == "video")
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
        media_format = payload["format"]
        duration = float(media_format.get("duration") or video.get("duration"))
        width = int(video["width"])
        height = int(video["height"])
    except (KeyError, StopIteration, TypeError, ValueError, json.JSONDecodeError) as error:
        raise ConversionError("Videoens tekniske oplysninger kunne ikke aflæses.") from error

    return MediaInfo(
        duration_seconds=duration,
        width=width,
        height=height,
        video_codec=str(video.get("codec_name") or "ukendt"),
        audio_codec=str(audio.get("codec_name")) if audio and audio.get("codec_name") else None,
        frame_rate=_parse_frame_rate(video.get("avg_frame_rate")),
        container=str(media_format.get("format_long_name") or media_format.get("format_name") or "ukendt"),
        size_bytes=path.stat().st_size,
    )


def build_conversion_command(
    input_path: Path,
    output_path: Path,
    *,
    container: str,
    video_codec: str,
    resolution: str,
    quality: str,
    keep_audio: bool,
) -> list[str]:
    if container not in CONTAINER_EXTENSIONS:
        raise ConversionError(f"Ukendt outputformat: {container}")
    if video_codec not in CONTAINER_CODECS[container]:
        raise ConversionError(f"{video_codec} kan ikke bruges i {container}-formatet.")
    if resolution not in RESOLUTION_HEIGHTS:
        raise ConversionError(f"Ukendt opløsning: {resolution}")
    if quality not in QUALITY_CRF[video_codec]:
        raise ConversionError(f"Ukendt kvalitetsniveau: {quality}")

    encoder = VIDEO_ENCODERS[video_codec]
    quality_value = QUALITY_CRF[video_codec][quality]
    command = [
        "ffmpeg",
        "-hide_banner",
        "-y",
        "-i",
        str(input_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-map_metadata",
        "0",
        "-c:v",
        encoder,
    ]

    if video_codec in {"H.264", "H.265"}:
        command.extend(
            ["-preset", "medium", "-crf", str(quality_value), "-pix_fmt", "yuv420p"]
        )
    elif video_codec == "VP9":
        command.extend(
            [
                "-crf",
                str(quality_value),
                "-b:v",
                "0",
                "-deadline",
                "good",
                "-cpu-used",
                "2",
                "-row-mt",
                "1",
            ]
        )
    elif video_codec == "AV1":
        command.extend(
            ["-preset", "8", "-crf", str(quality_value), "-pix_fmt", "yuv420p"]
        )
    else:  # MPEG-4 Part 2 for broadly compatible AVI files.
        command.extend(["-q:v", str(quality_value), "-pix_fmt", "yuv420p"])

    target_height = RESOLUTION_HEIGHTS[resolution]
    if target_height is not None:
        command.extend(["-vf", f"scale=-2:{target_height}:flags=lanczos"])

    if keep_audio:
        if container == "WebM":
            command.extend(["-c:a", "libopus", "-b:a", "128k"])
        elif container == "AVI":
            command.extend(["-c:a", "libmp3lame", "-b:a", "192k"])
        else:
            command.extend(["-c:a", "aac", "-b:a", "192k"])
    else:
        command.append("-an")

    command.append("-sn")
    if container in {"MP4", "MOV"}:
        command.extend(["-movflags", "+faststart"])

    command.extend(["-progress", "pipe:1", "-nostats", str(output_path)])
    return command
