from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class JoinError(RuntimeError):
    """An error that can safely be shown in the desktop app."""


@dataclass(frozen=True)
class JoinClipInfo:
    path: Path
    duration_seconds: float
    width: int
    height: int
    video_codec: str
    video_profile: str
    pixel_format: str
    frame_rate: float | None
    audio_codec: str | None
    audio_sample_rate: int | None
    audio_channels: int | None


AUTO_OUTPUT_EXTENSIONS = {
    "MP4": ".mp4",
    "MKV": ".mkv",
    "MOV": ".mov",
}

AUTO_RESOLUTIONS = {
    "Som første klip": None,
    "1080p": (1920, 1080),
    "720p": (1280, 720),
    "480p": (854, 480),
}

AUTO_FRAME_RATES = {
    "Som første klip": None,
    "24 fps": 24.0,
    "25 fps": 25.0,
    "30 fps": 30.0,
    "50 fps": 50.0,
    "60 fps": 60.0,
}

AUTO_QUALITY_CRF = {
    "Høj": 18,
    "Balanceret": 23,
    "Mindre fil": 28,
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


def probe_join_clip(path: Path) -> JoinClipInfo:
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
        raise JoinError("FFprobe blev ikke fundet i PATH.") from error
    except subprocess.CalledProcessError as error:
        details = (error.stderr or "Ukendt FFprobe-fejl").strip()
        last_line = details.splitlines()[-1] if details else "Ukendt FFprobe-fejl"
        raise JoinError(f"{path.name} kunne ikke analyseres: {last_line}") from error

    try:
        payload = json.loads(result.stdout)
        streams = payload.get("streams", [])
        video = next(stream for stream in streams if stream.get("codec_type") == "video")
        audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
        media_format = payload["format"]
        duration = float(media_format.get("duration") or video.get("duration"))
    except (KeyError, StopIteration, TypeError, ValueError, json.JSONDecodeError) as error:
        raise JoinError(f"{path.name} har ikke læsbare videooplysninger.") from error

    sample_rate: int | None = None
    channels: int | None = None
    if audio:
        try:
            sample_rate = int(audio["sample_rate"]) if audio.get("sample_rate") else None
            channels = int(audio["channels"]) if audio.get("channels") else None
        except (TypeError, ValueError):
            sample_rate = None
            channels = None

    return JoinClipInfo(
        path=path.resolve(),
        duration_seconds=duration,
        width=int(video["width"]),
        height=int(video["height"]),
        video_codec=str(video.get("codec_name") or "ukendt"),
        video_profile=str(video.get("profile") or "ukendt"),
        pixel_format=str(video.get("pix_fmt") or "ukendt"),
        frame_rate=_parse_frame_rate(video.get("avg_frame_rate")),
        audio_codec=str(audio.get("codec_name")) if audio and audio.get("codec_name") else None,
        audio_sample_rate=sample_rate,
        audio_channels=channels,
    )


def compatibility_issues(clips: list[JoinClipInfo]) -> list[str]:
    if len(clips) < 2:
        return ["Tilføj mindst to videoklip."]

    reference = clips[0]
    issues: list[str] = []
    for clip in clips[1:]:
        differences: list[str] = []
        if clip.path.suffix.lower() != reference.path.suffix.lower():
            differences.append(f"format {clip.path.suffix.lower()} / {reference.path.suffix.lower()}")
        if clip.video_codec != reference.video_codec:
            differences.append(f"videocodec {clip.video_codec} / {reference.video_codec}")
        if clip.video_profile != reference.video_profile:
            differences.append(
                f"videoprofil {clip.video_profile} / {reference.video_profile}"
            )
        if (clip.width, clip.height) != (reference.width, reference.height):
            differences.append(
                f"opløsning {clip.width}×{clip.height} / {reference.width}×{reference.height}"
            )
        if clip.pixel_format != reference.pixel_format:
            differences.append(f"pixelformat {clip.pixel_format} / {reference.pixel_format}")
        if (
            clip.frame_rate is None
            or reference.frame_rate is None
            or abs(clip.frame_rate - reference.frame_rate) > 0.01
        ):
            clip_fps = "ukendt" if clip.frame_rate is None else f"{clip.frame_rate:.2f}"
            reference_fps = (
                "ukendt" if reference.frame_rate is None else f"{reference.frame_rate:.2f}"
            )
            differences.append(f"billedrate {clip_fps} / {reference_fps} fps")
        if clip.audio_codec != reference.audio_codec:
            differences.append(
                f"lydcodec {clip.audio_codec or 'ingen'} / {reference.audio_codec or 'ingen'}"
            )
        if clip.audio_sample_rate != reference.audio_sample_rate:
            differences.append(
                f"lydfrekvens {clip.audio_sample_rate or 'ingen'} / "
                f"{reference.audio_sample_rate or 'ingen'} Hz"
            )
        if clip.audio_channels != reference.audio_channels:
            differences.append(
                f"lydkanaler {clip.audio_channels or 'ingen'} / "
                f"{reference.audio_channels or 'ingen'}"
            )

        if differences:
            issues.append(f"{clip.path.name}: " + ", ".join(differences))

    return issues


def resolve_auto_target(
    clips: list[JoinClipInfo], resolution: str, frame_rate: str
) -> tuple[int, int, float]:
    if not clips:
        raise JoinError("Tilføj mindst ét videoklip.")
    if resolution not in AUTO_RESOLUTIONS:
        raise JoinError(f"Ukendt opløsning: {resolution}")
    if frame_rate not in AUTO_FRAME_RATES:
        raise JoinError(f"Ukendt billedrate: {frame_rate}")

    target_size = AUTO_RESOLUTIONS[resolution]
    if target_size is None:
        width = max(2, clips[0].width - clips[0].width % 2)
        height = max(2, clips[0].height - clips[0].height % 2)
    else:
        width, height = target_size

    target_frame_rate = AUTO_FRAME_RATES[frame_rate]
    if target_frame_rate is None:
        target_frame_rate = clips[0].frame_rate or 30.0
    return width, height, target_frame_rate


def create_join_work_directory(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=".video_join_work_", dir=directory))


def build_normalize_command(
    clip: JoinClipInfo,
    output_path: Path,
    *,
    target_width: int,
    target_height: int,
    target_frame_rate: float,
    quality: str,
) -> list[str]:
    if target_width < 2 or target_height < 2 or target_width % 2 or target_height % 2:
        raise JoinError("Målopløsningen skal bestå af positive, lige pixelmål.")
    if target_frame_rate <= 0:
        raise JoinError("Billedraten skal være større end nul.")
    if quality not in AUTO_QUALITY_CRF:
        raise JoinError(f"Ukendt kvalitetsniveau: {quality}")

    command = ["ffmpeg", "-hide_banner", "-y", "-i", str(clip.path)]
    if clip.audio_codec is None:
        command.extend(
            [
                "-f",
                "lavfi",
                "-t",
                f"{clip.duration_seconds:.6f}",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000",
            ]
        )

    command.extend(["-map", "0:v:0", "-map", "0:a:0" if clip.audio_codec else "1:a:0"])
    video_filter = (
        f"scale={target_width}:{target_height}:force_original_aspect_ratio=decrease:"
        "force_divisible_by=2:flags=lanczos,"
        f"pad={target_width}:{target_height}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"setsar=1,fps={target_frame_rate:g},format=yuv420p,setpts=PTS-STARTPTS,"
        "tpad=stop_mode=clone:stop_duration=1"
    )
    command.extend(
        [
            "-vf",
            video_filter,
            "-af",
            "asetpts=PTS-STARTPTS,aresample=48000:async=1:first_pts=0,apad",
            "-t",
            f"{clip.duration_seconds:.6f}",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            str(AUTO_QUALITY_CRF[quality]),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-sn",
            "-dn",
            "-movflags",
            "+faststart",
            "-progress",
            "pipe:1",
            "-nostats",
            str(output_path),
        ]
    )
    return command


def create_concat_manifest(paths: list[Path], directory: Path) -> Path:
    file_descriptor, manifest_name = tempfile.mkstemp(
        prefix=".video_join_", suffix=".ffconcat", dir=directory
    )
    os.close(file_descriptor)
    manifest_path = Path(manifest_name)
    lines = ["ffconcat version 1.0"]
    for path in paths:
        normalized = path.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{normalized}'")
    manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return manifest_path


def build_join_command(manifest_path: Path, output_path: Path) -> list[str]:
    command = [
        "ffmpeg",
        "-hide_banner",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(manifest_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-c",
        "copy",
        "-sn",
        "-dn",
        "-avoid_negative_ts",
        "make_zero",
    ]
    if output_path.suffix.lower() in {".mp4", ".mov", ".m4v"}:
        command.extend(["-movflags", "+faststart"])
    command.extend(["-progress", "pipe:1", "-nostats", str(output_path)])
    return command
