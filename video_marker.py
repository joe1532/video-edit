from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit.components.v1 as components


_FRONTEND = Path(__file__).parent / "video_marker_frontend"
_video_marker = components.declare_component("video_marker", path=_FRONTEND)


def video_marker(
    *,
    start_seconds: float,
    end_seconds: float,
    duration: float,
    key: str,
) -> dict[str, Any] | None:
    """Show buttons that capture the current time of the preceding video player."""

    return _video_marker(
        start_seconds=start_seconds,
        end_seconds=end_seconds,
        duration=duration,
        key=key,
        default=None,
    )
