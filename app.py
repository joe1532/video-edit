from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import streamlit as st

from video_engine import VideoProcessingError, get_duration, trim_video
from video_marker import video_marker


SUPPORTED_FORMATS = ["mp4", "mov", "mkv", "webm", "avi", "m4v"]

MIME_TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".avi": "video/x-msvideo",
}


def format_time(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def save_upload(uploaded_file, destination: Path) -> None:
    uploaded_file.seek(0)
    with destination.open("wb") as target:
        shutil.copyfileobj(uploaded_file, target, length=1024 * 1024)


st.set_page_config(page_title="Video-værksted", page_icon="🎬", layout="centered")

st.title("🎬 Video-værksted")
st.write("Upload en video med drag and drop, markér et udsnit, og hent det i samme kvalitet.")

if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
    st.error(
        "FFmpeg og FFprobe blev ikke fundet. Installér FFmpeg, og sørg for, "
        "at begge programmer er tilgængelige i PATH."
    )
    st.stop()

uploaded_file = st.file_uploader(
    "Træk en videofil hertil, eller klik for at vælge den",
    type=SUPPORTED_FORMATS,
    max_upload_size=4096,
    help="Maksimal filstørrelse: 4 GB.",
)

if uploaded_file is None:
    st.info("Understøttede formater: MP4, MOV, MKV, WebM, AVI og M4V.")
    st.stop()

size_mb = uploaded_file.size / (1024 * 1024)
st.caption(f"{uploaded_file.name} · {size_mb:,.1f} MB")

file_signature = (uploaded_file.name, uploaded_file.size)
if st.session_state.get("file_signature") != file_signature:
    st.session_state.file_signature = file_signature
    st.session_state.pop("duration", None)
    st.session_state.pop("result", None)
    st.session_state.pop("result_name", None)
    st.session_state.pop("result_mime", None)
    st.session_state.pop("clip_start", None)
    st.session_state.pop("clip_end", None)
    st.session_state.pop("last_marker_event", None)
    st.session_state.pop("marker_error", None)

if "duration" not in st.session_state:
    suffix = Path(uploaded_file.name).suffix.lower() or ".video"
    try:
        with st.spinner("Videoen analyseres. Store filer kan tage lidt tid …"):
            with tempfile.TemporaryDirectory(prefix="video_upload_") as temp_dir:
                input_path = Path(temp_dir) / f"input{suffix}"
                save_upload(uploaded_file, input_path)
                st.session_state.duration = get_duration(input_path)
    except VideoProcessingError as error:
        st.error(str(error))
        st.stop()

duration = float(st.session_state.duration)
st.success(f"Upload gennemført · Videoens længde: {format_time(duration)}")
st.session_state.setdefault("clip_start", 0.0)
st.session_state.setdefault("clip_end", duration)

st.subheader("2. Marker start og slut i videoen")
st.caption(
    "Brug musen på videoens tidslinje. Klik **Marker start her**, flyt videre i videoen, "
    "og klik derefter **Marker slut her**."
)

suffix = Path(uploaded_file.name).suffix.lower() or ".mp4"
uploaded_file.seek(0)
st.video(
    uploaded_file,
    format=MIME_TYPES.get(suffix, uploaded_file.type or "video/mp4"),
    start_time=float(st.session_state.clip_start),
)

marker_event = video_marker(
    start_seconds=float(st.session_state.clip_start),
    end_seconds=float(st.session_state.clip_end),
    duration=duration,
    key=f"marker_{uploaded_file.name}_{uploaded_file.size}",
)

if marker_event and marker_event.get("event_id") != st.session_state.get("last_marker_event"):
    st.session_state.last_marker_event = marker_event.get("event_id")
    marker_time = min(duration, max(0.0, float(marker_event.get("time", 0.0))))
    st.session_state.pop("marker_error", None)

    if marker_event.get("action") == "start":
        if marker_time >= float(st.session_state.clip_end):
            st.session_state.marker_error = "Startpunktet skal ligge før slutpunktet."
        else:
            st.session_state.clip_start = marker_time
    elif marker_event.get("action") == "end":
        if marker_time <= float(st.session_state.clip_start):
            st.session_state.marker_error = "Slutpunktet skal ligge efter startpunktet."
        else:
            st.session_state.clip_end = marker_time
    st.rerun()

if st.session_state.get("marker_error"):
    st.warning(st.session_state.marker_error)

selected_duration = float(st.session_state.clip_end) - float(st.session_state.clip_start)
st.info(
    f"Valgt klip: {format_time(float(st.session_state.clip_start))} → "
    f"{format_time(float(st.session_state.clip_end))} · Varighed {format_time(selected_duration)}"
)
st.caption(
    "Klipningen genkoder ikke videoen. Output bevarer derfor inputfilens kvalitet, "
    "opløsning, codec og lyd. Startpunktet kan flytte sig lidt til nærmeste keyframe."
)

submitted = st.button("Klip det markerede område", type="primary", use_container_width=True)

if submitted:
    if float(st.session_state.clip_end) <= float(st.session_state.clip_start):
        st.error("Sluttiden skal være senere end starttiden.")
    else:
        try:
            with st.spinner("Videoen behandles …"):
                with tempfile.TemporaryDirectory(prefix="video_trim_") as temp_dir:
                    input_path = Path(temp_dir) / f"input{suffix}"
                    output_path = Path(temp_dir) / f"klippet_video{suffix}"
                    save_upload(uploaded_file, input_path)
                    trim_video(
                        input_path,
                        output_path,
                        start_seconds=float(st.session_state.clip_start),
                        end_seconds=float(st.session_state.clip_end),
                    )
                    st.session_state.result = output_path.read_bytes()
                    original_stem = Path(uploaded_file.name).stem
                    st.session_state.result_name = f"{original_stem}_klip{suffix}"
                    st.session_state.result_mime = MIME_TYPES.get(suffix, "application/octet-stream")
            st.success("Videoen er klar.")
        except VideoProcessingError as error:
            st.error(str(error))

if st.session_state.get("result"):
    st.subheader("3. Dit klip er klar")
    st.video(st.session_state.result, format=st.session_state.result_mime)
    st.download_button(
        "Download klippet video",
        data=st.session_state.result,
        file_name=st.session_state.result_name,
        mime=st.session_state.result_mime,
        use_container_width=True,
    )
