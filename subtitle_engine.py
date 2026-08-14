from __future__ import annotations

import html
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path


class SubtitleError(RuntimeError):
    """An error that can safely be shown in the desktop app."""


@dataclass(frozen=True)
class SubtitleCue:
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class SubtitleJob:
    command: list[str]
    work_directory: Path


@dataclass(frozen=True)
class GraphicOverlay:
    image_path: Path
    start: float
    end: float
    x: int
    y: int


SUPPORTED_SUBTITLE_FORMATS = {".srt", ".vtt"}

OUTPUT_EXTENSIONS = {
    "MKV": ".mkv",
    "MP4": ".mp4",
}

QUALITY_CRF = {
    "Høj": 18,
    "Balanceret": 23,
    "Mindre fil": 28,
}

FONT_SCALE = {
    "Lille": 0.048,
    "Mellem": 0.060,
    "Stor": 0.075,
}

LANGUAGE_CODES = {
    "Dansk": "dan",
    "Engelsk": "eng",
    "Norsk": "nor",
    "Svensk": "swe",
    "Tysk": "deu",
    "Andet/ukendt": "und",
}

SOFT_SUBTITLE_MODE = "Valgfrit undertekstspor"
BURN_SUBTITLE_MODE = "Brænd ind i billedet"

_TIMESTAMP_PATTERN = re.compile(
    r"^(?:(?P<hours>\d+):)?(?P<minutes>\d{2}):(?P<seconds>\d{2})"
    r"[,.](?P<milliseconds>\d{3})$"
)
_TAG_PATTERN = re.compile(r"<[^>]+>")


def parse_subtitle_timestamp(value: str) -> float:
    match = _TIMESTAMP_PATTERN.match(value.strip())
    if not match:
        raise SubtitleError(f"Ugyldig tidskode: {value}")
    hours = int(match.group("hours") or 0)
    minutes = int(match.group("minutes"))
    seconds = int(match.group("seconds"))
    milliseconds = int(match.group("milliseconds"))
    if minutes >= 60 or seconds >= 60:
        raise SubtitleError(f"Ugyldig tidskode: {value}")
    return hours * 3600 + minutes * 60 + seconds + milliseconds / 1000


def plain_subtitle_text(value: str) -> str:
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.IGNORECASE)
    value = _TAG_PATTERN.sub("", value)
    return html.unescape(value).strip()


def parse_subtitle_text(content: str) -> list[SubtitleCue]:
    normalized = content.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    blocks = re.split(r"\n\s*\n", normalized)
    cues: list[SubtitleCue] = []
    for block in blocks:
        lines = [line.rstrip() for line in block.splitlines()]
        while lines and not lines[0].strip():
            lines.pop(0)
        if not lines:
            continue
        first = lines[0].strip()
        if first == "WEBVTT" or first.startswith(("NOTE", "STYLE", "REGION")):
            continue

        time_index = next((index for index, line in enumerate(lines[:2]) if "-->" in line), -1)
        if time_index < 0:
            continue
        timing = lines[time_index].split("-->", maxsplit=1)
        start_value = timing[0].strip().split()[0]
        end_value = timing[1].strip().split()[0]
        try:
            start = parse_subtitle_timestamp(start_value)
            end = parse_subtitle_timestamp(end_value)
        except SubtitleError:
            raise
        if end <= start:
            raise SubtitleError(f"Sluttiden skal ligge efter starttiden: {lines[time_index]}")
        text = plain_subtitle_text("\n".join(lines[time_index + 1 :]))
        if text:
            cues.append(SubtitleCue(start=start, end=end, text=text))

    if not cues:
        raise SubtitleError("Undertekstfilen indeholder ingen læsbare tekstafsnit.")
    cues.sort(key=lambda cue: (cue.start, cue.end))
    return cues


def read_subtitle_file(path: Path) -> list[SubtitleCue]:
    if not path.is_file():
        raise SubtitleError("Undertekstfilen blev ikke fundet.")
    if path.suffix.lower() not in SUPPORTED_SUBTITLE_FORMATS:
        raise SubtitleError("Undertekstformatet skal være SRT eller VTT.")
    try:
        try:
            content = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            content = path.read_text(encoding="cp1252")
    except OSError as error:
        raise SubtitleError(f"Undertekstfilen kunne ikke læses: {error}") from error
    return parse_subtitle_text(content)


def _srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    total_seconds, millis = divmod(milliseconds, 1000)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def write_normalized_srt(path: Path, cues: list[SubtitleCue]) -> None:
    blocks = []
    for index, cue in enumerate(cues, start=1):
        blocks.append(
            f"{index}\n{_srt_timestamp(cue.start)} --> {_srt_timestamp(cue.end)}\n{cue.text}"
        )
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def _ass_timestamp(seconds: float) -> str:
    centiseconds = max(0, round(seconds * 100))
    total_seconds, centis = divmod(centiseconds, 100)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def _escape_ass_text(text: str) -> str:
    return (
        text.replace("\\", "／")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\n", r"\N")
    )


def write_ass_file(
    path: Path,
    cues: list[SubtitleCue],
    *,
    width: int,
    height: int,
    font_size: str,
    position: str,
) -> None:
    if font_size not in FONT_SCALE:
        raise SubtitleError(f"Ukendt skriftstørrelse: {font_size}")
    if position not in {"Nederst", "Øverst"}:
        raise SubtitleError(f"Ukendt placering: {position}")
    play_width = max(320, width)
    play_height = max(180, height)
    size = max(16, round(play_height * FONT_SCALE[font_size]))
    box_padding = max(4, round(play_height * 0.008))
    margin_v = max(18, round(play_height * 0.055))
    alignment = 2 if position == "Nederst" else 8
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {play_width}\n"
        f"PlayResY: {play_height}\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding\n"
        f"Style: Default,Arial,{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,"
        f"0,0,0,0,100,100,0,0,3,{box_padding},0,{alignment},35,35,{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    dialogue = "\n".join(
        f"Dialogue: 0,{_ass_timestamp(cue.start)},{_ass_timestamp(cue.end)},"
        f"Default,,0,0,0,,{_escape_ass_text(cue.text)}"
        for cue in cues
    )
    path.write_text(header + dialogue + "\n", encoding="utf-8-sig")


def active_subtitle_text(cues: list[SubtitleCue], seconds: float) -> str:
    return "\n".join(cue.text for cue in cues if cue.start <= seconds < cue.end)


def create_subtitle_work_directory() -> Path:
    return Path(tempfile.mkdtemp(prefix="video-vaerksted-subtitles-"))


def prepare_subtitle_job(
    input_path: Path,
    output_path: Path,
    cues: list[SubtitleCue],
    *,
    mode: str,
    output_format: str,
    quality: str,
    font_size: str,
    position: str,
    language: str,
    width: int,
    height: int,
) -> SubtitleJob:
    if not input_path.is_file():
        raise SubtitleError("Videofilen blev ikke fundet.")
    if not cues:
        raise SubtitleError("Der er ingen undertekster at gemme.")
    if output_format not in OUTPUT_EXTENSIONS:
        raise SubtitleError(f"Ukendt outputformat: {output_format}")
    if output_path.suffix.lower() != OUTPUT_EXTENSIONS[output_format]:
        raise SubtitleError("Outputfilens filtype passer ikke til det valgte format.")
    if language not in LANGUAGE_CODES:
        raise SubtitleError(f"Ukendt undertekstsprog: {language}")

    work_directory = create_subtitle_work_directory()
    try:
        normalized_srt = work_directory / "subtitles.srt"
        write_normalized_srt(normalized_srt, cues)
        base = ["ffmpeg", "-hide_banner", "-y", "-i", str(input_path)]

        if mode == SOFT_SUBTITLE_MODE:
            subtitle_codec = "mov_text" if output_format == "MP4" else "srt"
            command = base + [
                "-i",
                str(normalized_srt),
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-map",
                "1:0",
                "-map_metadata",
                "0",
                "-c:v",
                "copy",
                "-c:a",
                "copy",
                "-c:s",
                subtitle_codec,
                "-metadata:s:s:0",
                f"language={LANGUAGE_CODES[language]}",
                "-metadata:s:s:0",
                "title=Undertekster",
                "-disposition:s:0",
                "default",
            ]
        elif mode == BURN_SUBTITLE_MODE:
            if quality not in QUALITY_CRF:
                raise SubtitleError(f"Ukendt kvalitetsniveau: {quality}")
            ass_path = work_directory / "subtitles.ass"
            write_ass_file(
                ass_path,
                cues,
                width=width,
                height=height,
                font_size=font_size,
                position=position,
            )
            command = base + [
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-map_metadata",
                "0",
                "-vf",
                "ass=filename=subtitles.ass",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                str(QUALITY_CRF[quality]),
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-sn",
            ]
        else:
            raise SubtitleError(f"Ukendt undertekstmetode: {mode}")

        if output_format == "MP4":
            command.extend(["-movflags", "+faststart"])
        command.extend(["-progress", "pipe:1", "-nostats", str(output_path)])
        return SubtitleJob(command=command, work_directory=work_directory)
    except Exception:
        shutil.rmtree(work_directory, ignore_errors=True)
        raise


def prepare_graphic_overlay_job(
    input_path: Path,
    output_path: Path,
    overlays: list[GraphicOverlay],
    *,
    output_format: str,
    quality: str,
    work_directory: Path,
    base_ass_path: Path | None = None,
) -> SubtitleJob:
    if not input_path.is_file():
        raise SubtitleError("Videofilen blev ikke fundet.")
    if not overlays:
        raise SubtitleError("Der er ingen tekstbokse at brænde på videoen.")
    if output_format not in OUTPUT_EXTENSIONS:
        raise SubtitleError(f"Ukendt outputformat: {output_format}")
    if output_path.suffix.lower() != OUTPUT_EXTENSIONS[output_format]:
        raise SubtitleError("Outputfilens filtype passer ikke til det valgte format.")
    if quality not in QUALITY_CRF:
        raise SubtitleError(f"Ukendt kvalitetsniveau: {quality}")
    if not work_directory.is_dir():
        raise SubtitleError("Den midlertidige overlaymappe blev ikke fundet.")

    command = ["ffmpeg", "-hide_banner", "-y", "-i", str(input_path)]
    for overlay in overlays:
        if not overlay.image_path.is_file():
            raise SubtitleError(f"Overlaybilledet blev ikke fundet: {overlay.image_path.name}")
        if overlay.end <= overlay.start:
            raise SubtitleError("En tekstboks har en ugyldig varighed.")
        command.extend(["-i", str(overlay.image_path)])

    filters: list[str] = []
    current = "[0:v]"
    if base_ass_path is not None:
        if not base_ass_path.is_file():
            raise SubtitleError("Den almindelige undertekstfil til jobbet blev ikke fundet.")
        filters.append("[0:v]ass=filename=base_subtitles.ass[video0]")
        current = "[video0]"
    for index, overlay in enumerate(overlays, start=1):
        overlay_label = f"[overlay{index}]"
        output_label = f"[video{index}]"
        filters.append(f"[{index}:v]format=rgba{overlay_label}")
        enable = f"between(t,{overlay.start:.3f},{overlay.end:.3f})"
        filters.append(
            f"{current}{overlay_label}overlay=x={overlay.x}:y={overlay.y}:"
            f"enable='{enable}':eof_action=repeat:shortest=0{output_label}"
        )
        current = output_label

    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            current,
            "-map",
            "0:a?",
            "-map_metadata",
            "0",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            str(QUALITY_CRF[quality]),
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-sn",
        ]
    )
    if output_format == "MP4":
        command.extend(["-movflags", "+faststart"])
    command.extend(["-progress", "pipe:1", "-nostats", str(output_path)])
    return SubtitleJob(command=command, work_directory=work_directory)


def cleanup_subtitle_job(work_directory: Path | None) -> None:
    if not work_directory:
        return
    try:
        resolved = work_directory.resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
    except OSError:
        return
    if resolved.parent != temp_root or not resolved.name.startswith(
        "video-vaerksted-subtitles-"
    ):
        return
    shutil.rmtree(resolved, ignore_errors=True)
