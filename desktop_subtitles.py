from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QProcess, QRect, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QFontDatabase,
    QImage,
    QMouseEvent,
    QPainter,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from conversion_engine import ConversionError, MediaInfo, probe_media
from desktop_transcribe import (
    TranscriptTimelineSlider,
    TranscriptionVideoCanvas,
    VIDEO_FORMATS,
    format_duration,
    format_size,
    format_timestamp,
)
from subtitle_engine import (
    BURN_SUBTITLE_MODE,
    FONT_SCALE,
    GraphicOverlay,
    LANGUAGE_CODES,
    OUTPUT_EXTENSIONS,
    QUALITY_CRF,
    SOFT_SUBTITLE_MODE,
    SUPPORTED_SUBTITLE_FORMATS,
    SubtitleCue,
    SubtitleError,
    cleanup_subtitle_job,
    create_subtitle_work_directory,
    parse_subtitle_timestamp,
    prepare_graphic_overlay_job,
    prepare_subtitle_job,
    read_subtitle_file,
    write_ass_file,
)


@dataclass(frozen=True)
class OverlayGeometry:
    x: float
    y: float
    width: float
    height: float

    def normalized(self) -> "OverlayGeometry":
        width = min(1.0, max(0.08, self.width))
        height = min(1.0, max(0.06, self.height))
        return OverlayGeometry(
            x=min(1.0 - width, max(0.0, self.x)),
            y=min(1.0 - height, max(0.0, self.y)),
            width=width,
            height=height,
        )

    def as_dict(self) -> dict[str, float]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }

    @classmethod
    def from_value(cls, value: object) -> "OverlayGeometry | None":
        if not isinstance(value, dict):
            return None
        try:
            return cls(
                x=float(value["x"]),
                y=float(value["y"]),
                width=float(value["width"]),
                height=float(value["height"]),
            ).normalized()
        except (KeyError, TypeError, ValueError):
            return None


CUSTOM_OVERLAY_ROLE = int(Qt.ItemDataRole.UserRole) + 1
CUSTOM_OVERLAY_STYLE_ROLE = int(Qt.ItemDataRole.UserRole) + 2
CUSTOM_OVERLAY_WHOLE_VIDEO_ROLE = int(Qt.ItemDataRole.UserRole) + 3
WHITE_ON_BLACK_STYLE = "Hvid tekst på sort boks"
BLACK_TRANSPARENT_STYLE = "Sort tekst uden baggrund"
CUSTOM_OVERLAY_STYLES = (WHITE_ON_BLACK_STYLE, BLACK_TRANSPARENT_STYLE)
WHOLE_VIDEO_DURATION = "whole_video"
_OVERLAY_FONT_FAMILY = "Arial"
_OVERLAY_FONT_LOADED = False


def _ensure_overlay_font() -> str:
    global _OVERLAY_FONT_LOADED, _OVERLAY_FONT_FAMILY
    if _OVERLAY_FONT_LOADED:
        return _OVERLAY_FONT_FAMILY
    for font_path in (
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/segoeui.ttf"),
    ):
        if not font_path.is_file():
            continue
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        families = QFontDatabase.applicationFontFamilies(font_id) if font_id >= 0 else []
        if families:
            _OVERLAY_FONT_FAMILY = families[0]
            break
    _OVERLAY_FONT_LOADED = True
    return _OVERLAY_FONT_FAMILY


def manual_cue_bounds(
    *, duration_ms: int, position_ms: int, duration_choice: object
) -> tuple[float, float]:
    duration = max(0.001, duration_ms / 1000)
    if duration_choice == WHOLE_VIDEO_DURATION:
        return 0.0, duration
    try:
        seconds = float(duration_choice)
    except (TypeError, ValueError):
        seconds = 3.0
    start = max(0.0, min(position_ms / 1000, duration))
    end = min(duration, start + max(0.25, seconds))
    if end - start < 0.25:
        start = max(0.0, end - min(3.0, duration))
    return start, end


def _draw_text_in_box(
    painter: QPainter,
    box: QRect,
    text: str,
    *,
    preferred_font_size: int,
    overlay_style: str = WHITE_ON_BLACK_STYLE,
    selected: bool = False,
) -> None:
    if overlay_style not in CUSTOM_OVERLAY_STYLES:
        overlay_style = WHITE_ON_BLACK_STYLE
    if overlay_style == WHITE_ON_BLACK_STYLE:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 255))
        painter.drawRect(box)
        text_color = QColor("#ffffff")
    else:
        text_color = QColor("#000000")

    padding = max(5, round(min(box.width(), box.height()) * 0.06))
    text_rect = box.adjusted(padding, padding, -padding, -padding)
    flags = (
        Qt.AlignmentFlag.AlignCenter
        | Qt.TextFlag.TextWordWrap
        | Qt.TextFlag.TextDontClip
    )
    font = QFont(_ensure_overlay_font())
    font_size = max(10, preferred_font_size)
    while font_size > 9:
        font.setPixelSize(font_size)
        painter.setFont(font)
        measured = painter.boundingRect(text_rect, flags, text)
        if measured.width() <= text_rect.width() and measured.height() <= text_rect.height():
            break
        font_size -= 1
    painter.setPen(text_color)
    painter.drawText(text_rect, flags, text)

    if selected:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QColor("#ff4b4b"))
        painter.drawRect(box.adjusted(0, 0, -1, -1))
        handle = max(9, min(16, round(min(box.width(), box.height()) * 0.14)))
        painter.fillRect(
            QRect(box.right() - handle + 1, box.bottom() - handle + 1, handle, handle),
            QColor("#ff4b4b"),
        )


class SubtitlePreviewCanvas(TranscriptionVideoCanvas):
    """Video canvas with a draggable and resizable text overlay."""

    geometryChanged = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._subtitle_text = ""
        self._font_size = "Mellem"
        self._subtitle_position = "Nederst"
        self._overlay_geometry: OverlayGeometry | None = None
        self._overlay_selected = False
        self._preview_entries: list[tuple[str, OverlayGeometry, bool, str]] = []
        self._drag_mode: str | None = None
        self._drag_origin_x = 0.0
        self._drag_origin_y = 0.0
        self._drag_start_geometry: OverlayGeometry | None = None
        self.setMouseTracking(True)

    def set_subtitle_text(self, text: str) -> None:
        if text == self._subtitle_text:
            return
        self._subtitle_text = text
        if not text:
            self._preview_entries = []
        self.update()

    def set_overlay_previews(
        self, entries: list[tuple[str, OverlayGeometry, bool, str]]
    ) -> None:
        self._preview_entries = entries
        self._subtitle_text = ""
        selected = next(
            (geometry for _text, geometry, active, _style in entries if active), None
        )
        if selected is not None:
            self._overlay_geometry = selected.normalized()
            self._overlay_selected = True
        else:
            self._overlay_geometry = None
            self._overlay_selected = False
            self._drag_mode = None
            self._drag_start_geometry = None
            self.unsetCursor()
        self.update()

    def set_subtitle_style(self, font_size: str, position: str) -> None:
        self._font_size = font_size if font_size in FONT_SCALE else "Mellem"
        self._subtitle_position = position if position in {"Nederst", "Øverst"} else "Nederst"
        self.update()

    def set_overlay_geometry(
        self, geometry: OverlayGeometry | None, *, selected: bool = True
    ) -> None:
        self._overlay_geometry = geometry.normalized() if geometry else None
        self._overlay_selected = selected and geometry is not None
        self.update()

    def _video_rect(self) -> QRect:
        if self._image.isNull():
            return self.rect()
        image_size = self._image.size()
        image_size.scale(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect(0, 0, image_size.width(), image_size.height())
        target.moveCenter(self.rect().center())
        return target

    def _overlay_rect(self) -> QRect | None:
        if not self._overlay_geometry:
            return None
        video = self._video_rect()
        geometry = self._overlay_geometry
        return QRect(
            video.x() + round(geometry.x * video.width()),
            video.y() + round(geometry.y * video.height()),
            max(20, round(geometry.width * video.width())),
            max(16, round(geometry.height * video.height())),
        )

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().paintEvent(event)
        if not self._subtitle_text and not self._preview_entries:
            return
        painter = QPainter(self)
        video = self._video_rect()
        preferred = max(12, round(video.height() * FONT_SCALE[self._font_size]))
        if self._preview_entries:
            for text, geometry, selected, overlay_style in self._preview_entries:
                drawn_geometry = (
                    self._overlay_geometry
                    if selected and self._overlay_geometry is not None
                    else geometry
                )
                box = QRect(
                    video.x() + round(drawn_geometry.x * video.width()),
                    video.y() + round(drawn_geometry.y * video.height()),
                    max(20, round(drawn_geometry.width * video.width())),
                    max(16, round(drawn_geometry.height * video.height())),
                )
                _draw_text_in_box(
                    painter,
                    box,
                    text,
                    preferred_font_size=preferred,
                    overlay_style=overlay_style,
                    selected=selected,
                )
            return
        box = self._overlay_rect()
        if box is None:
            width = max(120, round(video.width() * 0.72))
            height = max(42, round(video.height() * 0.15))
            x = video.x() + (video.width() - width) // 2
            margin = max(12, round(video.height() * 0.055))
            y = video.y() + margin if self._subtitle_position == "Øverst" else video.bottom() - height - margin
            box = QRect(x, y, width, height)
        _draw_text_in_box(
            painter,
            box,
            self._subtitle_text,
            preferred_font_size=preferred,
            selected=self._overlay_selected,
        )

    def _is_resize_handle(self, position_x: float, position_y: float) -> bool:
        box = self._overlay_rect()
        if not box:
            return False
        handle = 20
        return (
            box.right() - handle <= position_x <= box.right() + 4
            and box.bottom() - handle <= position_y <= box.bottom() + 4
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        box = self._overlay_rect()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and box
            and self._overlay_geometry
            and self._overlay_selected
            and box.adjusted(-2, -2, 5, 5).contains(event.position().toPoint())
        ):
            self._drag_mode = (
                "resize"
                if self._is_resize_handle(event.position().x(), event.position().y())
                else "move"
            )
            self._drag_origin_x = event.position().x()
            self._drag_origin_y = event.position().y()
            self._drag_start_geometry = self._overlay_geometry
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        video = self._video_rect()
        if self._drag_mode and self._drag_start_geometry and video.width() and video.height():
            delta_x = (event.position().x() - self._drag_origin_x) / video.width()
            delta_y = (event.position().y() - self._drag_origin_y) / video.height()
            start = self._drag_start_geometry
            if self._drag_mode == "move":
                geometry = OverlayGeometry(
                    start.x + delta_x,
                    start.y + delta_y,
                    start.width,
                    start.height,
                )
            else:
                geometry = OverlayGeometry(
                    start.x,
                    start.y,
                    min(1.0 - start.x, max(0.08, start.width + delta_x)),
                    min(1.0 - start.y, max(0.06, start.height + delta_y)),
                )
            self._overlay_geometry = geometry.normalized()
            self.geometryChanged.emit(self._overlay_geometry)
            self.update()
            event.accept()
            return
        self.setCursor(
            Qt.CursorShape.SizeFDiagCursor
            if self._overlay_selected
            and self._is_resize_handle(event.position().x(), event.position().y())
            else (
                Qt.CursorShape.SizeAllCursor
                if (
                    self._overlay_selected
                    and self._overlay_rect()
                    and self._overlay_rect().contains(event.position().toPoint())
                )
                else Qt.CursorShape.ArrowCursor
            )
        )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_mode:
            self._drag_mode = None
            self._drag_start_geometry = None
            if self._overlay_geometry:
                self.geometryChanged.emit(self._overlay_geometry)
            event.accept()
            return
        super().mouseReleaseEvent(event)


def render_graphic_overlay(
    path: Path,
    cue: SubtitleCue,
    geometry: OverlayGeometry,
    *,
    video_width: int,
    video_height: int,
    font_size: str,
    overlay_style: str = WHITE_ON_BLACK_STYLE,
) -> GraphicOverlay:
    geometry = geometry.normalized()
    x = round(geometry.x * video_width)
    y = round(geometry.y * video_height)
    width = max(40, min(video_width - x, round(geometry.width * video_width)))
    height = max(24, min(video_height - y, round(geometry.height * video_height)))
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        preferred = max(12, round(video_height * FONT_SCALE.get(font_size, 0.060)))
        _draw_text_in_box(
            painter,
            QRect(0, 0, width, height),
            cue.text,
            preferred_font_size=preferred,
            overlay_style=overlay_style,
        )
    finally:
        painter.end()
    if not image.save(str(path), "PNG"):
        raise SubtitleError(f"Tekstboksen kunne ikke gemmes midlertidigt: {path.name}")
    return GraphicOverlay(
        image_path=path,
        start=cue.start,
        end=cue.end,
        x=x,
        y=y,
    )


class SubtitlePage(QWidget):
    statusMessage = Signal(str)
    sendToClipRequested = Signal(str)
    sendToConvertRequested = Signal(str)
    sendToJoinRequested = Signal(str)
    sendToTranscribeRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.video_path: Path | None = None
        self.subtitle_path: Path | None = None
        self.output_path: Path | None = None
        self.media_info: MediaInfo | None = None
        self.cues: list[SubtitleCue] = []
        self.duration_ms = 0
        self.process: QProcess | None = None
        self._work_directory: Path | None = None
        self._progress_buffer = ""
        self._error_buffer = ""
        self._cancel_requested = False
        self._selected_playback_end_ms: int | None = None
        self._table_update_in_progress = False
        self._preview_preroll_pending = False
        self._preview_source: Path | None = None
        self._media_error_shown = False

        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.8)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)
        self.setAcceptDrops(True)
        self._build_ui()
        self._connect_signals()
        self._update_method_options()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        title = QLabel("💬 Undertekster")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        subtitle = QLabel(
            "Importér SRT/VTT eller skriv din egen tekst. Placér og skalér boksen "
            "direkte med musen, og gem teksten som et valgfrit spor eller permanent i billedet."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        input_row = QHBoxLayout()
        self.video_frame = QFrame()
        self.video_frame.setObjectName("dropFrame")
        video_layout = QHBoxLayout(self.video_frame)
        video_layout.setContentsMargins(12, 7, 12, 7)
        self.video_label = QLabel("Slip en video her")
        self.video_label.setWordWrap(True)
        video_layout.addWidget(self.video_label, 1)
        self.open_video_button = QPushButton("Vælg video …")
        video_layout.addWidget(self.open_video_button)
        input_row.addWidget(self.video_frame, 1)

        self.subtitle_frame = QFrame()
        self.subtitle_frame.setObjectName("dropFrame")
        subtitle_layout = QHBoxLayout(self.subtitle_frame)
        subtitle_layout.setContentsMargins(12, 7, 12, 7)
        self.subtitle_label = QLabel(
            "Slip en SRT/VTT her. En egen tekstboks kan tilføjes særskilt ved behov"
        )
        self.subtitle_label.setWordWrap(True)
        subtitle_layout.addWidget(self.subtitle_label, 1)
        self.open_subtitle_button = QPushButton("Vælg tekst …")
        subtitle_layout.addWidget(self.open_subtitle_button)
        input_row.addWidget(self.subtitle_frame, 1)
        layout.addLayout(input_row)

        self.info_frame = QFrame()
        self.info_frame.setObjectName("infoFrame")
        info_layout = QHBoxLayout(self.info_frame)
        info_layout.setContentsMargins(12, 6, 12, 6)
        self.video_info_label = QLabel("Ingen video valgt")
        self.video_info_label.setObjectName("mediaInfo")
        info_layout.addWidget(self.video_info_label, 1)
        self.subtitle_info_label = QLabel("Ingen undertekstfil valgt")
        self.subtitle_info_label.setObjectName("mediaInfo")
        self.subtitle_info_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        info_layout.addWidget(self.subtitle_info_label, 1)
        layout.addWidget(self.info_frame)

        self.options_group = QGroupBox("Outputindstillinger")
        options = QGridLayout(self.options_group)
        options.setHorizontalSpacing(12)
        options.setVerticalSpacing(6)

        options.addWidget(QLabel("Metode"), 0, 0)
        self.method_combo = QComboBox()
        self.method_combo.addItems([SOFT_SUBTITLE_MODE, BURN_SUBTITLE_MODE])
        options.addWidget(self.method_combo, 1, 0)

        options.addWidget(QLabel("Format"), 0, 1)
        self.format_combo = QComboBox()
        options.addWidget(self.format_combo, 1, 1)

        options.addWidget(QLabel("Sprog"), 0, 2)
        self.language_combo = QComboBox()
        self.language_combo.addItems(LANGUAGE_CODES.keys())
        self.language_combo.setCurrentText("Engelsk")
        options.addWidget(self.language_combo, 1, 2)

        self.quality_label = QLabel("Kvalitet")
        options.addWidget(self.quality_label, 0, 3)
        self.quality_combo = QComboBox()
        self.quality_combo.addItems(QUALITY_CRF.keys())
        self.quality_combo.setCurrentText("Balanceret")
        options.addWidget(self.quality_combo, 1, 3)

        self.font_size_label = QLabel("Tekststørrelse")
        options.addWidget(self.font_size_label, 0, 4)
        self.font_size_combo = QComboBox()
        self.font_size_combo.addItems(FONT_SCALE.keys())
        self.font_size_combo.setCurrentText("Mellem")
        options.addWidget(self.font_size_combo, 1, 4)

        self.position_label = QLabel("Placering")
        options.addWidget(self.position_label, 0, 5)
        self.position_combo = QComboBox()
        self.position_combo.addItems(["Nederst", "Øverst"])
        options.addWidget(self.position_combo, 1, 5)

        self.method_note = QLabel()
        self.method_note.setObjectName("note")
        self.method_note.setWordWrap(True)
        options.addWidget(self.method_note, 2, 0, 1, 6)
        layout.addWidget(self.options_group)

        workspace = QSplitter(Qt.Orientation.Horizontal)
        workspace.setChildrenCollapsible(False)
        preview_panel = QWidget()
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(0, 0, 4, 0)
        preview_layout.setSpacing(7)
        preview_title = QLabel("Forhåndsvisning")
        preview_title.setObjectName("previewLabel")
        preview_layout.addWidget(preview_title)
        self.video_canvas = SubtitlePreviewCanvas()
        self.video_canvas.setToolTip(
            "Kun egne tekstbokse kan flyttes. Opret en med knappen til højre, træk "
            "boksen for at flytte den, og træk i det røde hjørne for at ændre størrelse."
        )
        self.video_sink = QVideoSink(self)
        self.video_sink.videoFrameChanged.connect(self.video_canvas.present_frame)
        self.player.setVideoSink(self.video_sink)
        preview_layout.addWidget(self.video_canvas, 1)

        player_buttons = QHBoxLayout()
        self.play_button = QPushButton("▶  Afspil")
        self.play_button.setEnabled(False)
        self.play_button.setFixedWidth(88)
        player_buttons.addWidget(self.play_button)
        self.play_cue_button = QPushButton("Afspil valgt afsnit")
        self.play_cue_button.setEnabled(False)
        player_buttons.addWidget(self.play_cue_button)
        player_buttons.addStretch(1)
        preview_layout.addLayout(player_buttons)
        self.timeline = TranscriptTimelineSlider()
        self.timeline.setRange(0, 0)
        self.timeline.setEnabled(False)
        preview_layout.addWidget(self.timeline)
        self.time_label = QLabel("00:00:00.000 / 00:00:00.000")
        self.time_label.setObjectName("timeLabel")
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview_layout.addWidget(self.time_label)
        workspace.addWidget(preview_panel)

        cue_panel = QWidget()
        cue_layout = QVBoxLayout(cue_panel)
        cue_layout.setContentsMargins(4, 0, 0, 0)
        cue_layout.setSpacing(7)
        cue_header = QHBoxLayout()
        cue_title = QLabel("Undertekster")
        cue_title.setObjectName("previewLabel")
        cue_header.addWidget(cue_title)
        cue_header.addStretch(1)
        cue_header.addWidget(QLabel("Egen tekstboks (valgfrit) varer"))
        self.new_cue_duration_combo = QComboBox()
        self.new_cue_duration_combo.addItem("3 sekunder", 3.0)
        self.new_cue_duration_combo.addItem("5 sekunder", 5.0)
        self.new_cue_duration_combo.addItem("10 sekunder", 10.0)
        self.new_cue_duration_combo.addItem("Hele videoen", WHOLE_VIDEO_DURATION)
        self.new_cue_duration_combo.setFixedWidth(120)
        cue_header.addWidget(self.new_cue_duration_combo)
        self.add_cue_button = QPushButton("+ Tilføj egen tekst")
        self.add_cue_button.setToolTip(
            "Opret et nyt tekstfelt fra den aktuelle afspilningstid"
        )
        self.add_cue_button.setEnabled(False)
        cue_header.addWidget(self.add_cue_button)
        cue_layout.addLayout(cue_header)

        cue_tools = QHBoxLayout()
        self.overlay_style_label = QLabel("Udseende")
        self.overlay_style_label.setEnabled(False)
        cue_tools.addWidget(self.overlay_style_label)
        self.overlay_style_combo = QComboBox()
        self.overlay_style_combo.addItems(CUSTOM_OVERLAY_STYLES)
        self.overlay_style_combo.setToolTip(
            "Gælder kun den valgte tekstboks, som du selv har tilføjet"
        )
        self.overlay_style_combo.setEnabled(False)
        self.overlay_style_combo.setMinimumWidth(190)
        cue_tools.addWidget(self.overlay_style_combo)
        self.set_start_button = QPushButton("Start = position")
        self.set_start_button.setEnabled(False)
        cue_tools.addWidget(self.set_start_button)
        self.set_end_button = QPushButton("Slut = position")
        self.set_end_button.setEnabled(False)
        cue_tools.addWidget(self.set_end_button)
        self.delete_cue_button = QPushButton("Slet")
        self.delete_cue_button.setEnabled(False)
        cue_tools.addWidget(self.delete_cue_button)
        cue_tools.addStretch(1)
        cue_layout.addLayout(cue_tools)
        self.cue_table = QTableWidget(0, 3)
        self.cue_table.setObjectName("transcriptTable")
        self.cue_table.setHorizontalHeaderLabels(["Start", "Slut", "Tekst"])
        self.cue_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.cue_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.cue_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self.cue_table.verticalHeader().setVisible(False)
        self.cue_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cue_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.cue_table.setAlternatingRowColors(True)
        self.cue_table.setWordWrap(False)
        cue_layout.addWidget(self.cue_table, 1)
        workspace.addWidget(cue_panel)
        workspace.setStretchFactor(0, 4)
        workspace.setStretchFactor(1, 6)
        workspace.setSizes([420, 620])
        layout.addWidget(workspace, 1)

        actions = QHBoxLayout()
        self.stage_label = QLabel("Vælg en video og en SRT/VTT-fil")
        self.stage_label.setObjectName("note")
        actions.addWidget(self.stage_label, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setVisible(False)
        self.progress.setMaximumWidth(240)
        actions.addWidget(self.progress)
        self.open_output_button = QPushButton("Åbn outputmappe")
        self.open_output_button.setObjectName("linkButton")
        self.open_output_button.setVisible(False)
        actions.addWidget(self.open_output_button)
        self.result_button = QPushButton("Brug resultat i …")
        self.result_button.setVisible(False)
        result_menu = QMenu(self.result_button)
        self.send_to_clip_action = result_menu.addAction("✂ Klip")
        self.send_to_convert_action = result_menu.addAction("🔄 Konvertér")
        self.send_to_join_action = result_menu.addAction("🔗 Saml")
        self.send_to_transcribe_action = result_menu.addAction("📝 Transskription")
        self.result_button.setMenu(result_menu)
        actions.addWidget(self.result_button)
        self.cancel_button = QPushButton("Annullér")
        self.cancel_button.setVisible(False)
        actions.addWidget(self.cancel_button)
        self.save_button = QPushButton("Gem video …")
        self.save_button.setObjectName("primaryButton")
        self.save_button.setFixedWidth(170)
        self.save_button.setEnabled(False)
        actions.addWidget(self.save_button)
        layout.addLayout(actions)

    def _connect_signals(self) -> None:
        self.open_video_button.clicked.connect(self.choose_video)
        self.open_subtitle_button.clicked.connect(self.choose_subtitle)
        self.method_combo.currentTextChanged.connect(self._update_method_options)
        self.font_size_combo.currentTextChanged.connect(self._update_preview_style)
        self.position_combo.currentTextChanged.connect(self._update_preview_style)
        self.video_canvas.geometryChanged.connect(self._on_overlay_geometry_changed)
        self.overlay_style_combo.currentTextChanged.connect(
            self._on_overlay_style_changed
        )
        self.play_button.clicked.connect(self.toggle_playback)
        self.play_cue_button.clicked.connect(self.play_selected_cue)
        self.timeline.seekRequested.connect(self.seek_preview)
        self.cue_table.cellClicked.connect(self.seek_to_cue)
        self.cue_table.itemChanged.connect(self._on_cue_item_changed)
        self.cue_table.itemSelectionChanged.connect(self._update_cue_buttons)
        self.cue_table.currentItemChanged.connect(self._on_current_cue_item_changed)
        self.add_cue_button.clicked.connect(self.add_manual_cue)
        self.set_start_button.clicked.connect(self.set_cue_start_from_player)
        self.set_end_button.clicked.connect(self.set_cue_end_from_player)
        self.delete_cue_button.clicked.connect(self.delete_selected_cues)
        self.save_button.clicked.connect(self.choose_output_and_start)
        self.cancel_button.clicked.connect(self.cancel_operation)
        self.open_output_button.clicked.connect(self.open_output_folder)
        self.send_to_clip_action.triggered.connect(self.request_send_to_clip)
        self.send_to_convert_action.triggered.connect(self.request_send_to_convert)
        self.send_to_join_action.triggered.connect(self.request_send_to_join)
        self.send_to_transcribe_action.triggered.connect(self.request_send_to_transcribe)
        self.player.positionChanged.connect(self._on_player_position_changed)
        self.player.durationChanged.connect(self._on_player_duration_changed)
        self.player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.errorOccurred.connect(self._on_media_error)
        self.video_sink.videoFrameChanged.connect(self._on_video_frame_changed)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.process is not None:
            return
        supported = VIDEO_FORMATS | SUPPORTED_SUBTITLE_FORMATS
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if any(path.is_file() and path.suffix.lower() in supported for path in paths):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if self.load_paths(paths):
            event.acceptProposedAction()

    def load_paths(self, paths: list[Path]) -> bool:
        changed = False
        for path in paths:
            suffix = path.suffix.lower()
            if suffix in VIDEO_FORMATS:
                changed = self.load_video(path) or changed
            elif suffix in SUPPORTED_SUBTITLE_FORMATS:
                changed = self.load_subtitle(path) or changed
        return changed

    @Slot()
    def choose_video(self) -> None:
        if self.process is not None:
            return
        start = self.video_path.parent if self.video_path else Path.home()
        file_name, _ = QFileDialog.getOpenFileName(
            self,
            "Vælg video til undertekster",
            str(start),
            "Videofiler (*.mp4 *.mov *.mkv *.webm *.avi *.m4v);;Alle filer (*.*)",
        )
        if file_name:
            self.load_video(Path(file_name))

    @Slot()
    def choose_subtitle(self) -> None:
        if self.process is not None:
            return
        start = self.subtitle_path.parent if self.subtitle_path else (
            self.video_path.parent if self.video_path else Path.home()
        )
        file_name, _ = QFileDialog.getOpenFileName(
            self,
            "Vælg undertekstfil",
            str(start),
            "Undertekster (*.srt *.vtt);;Alle filer (*.*)",
        )
        if file_name:
            self.load_subtitle(Path(file_name))

    def load_video(self, path: Path) -> bool:
        if self.process is not None:
            return False
        if not path.is_file() or path.suffix.lower() not in VIDEO_FORMATS:
            QMessageBox.warning(self, "Format understøttes ikke", f"Kan ikke åbne: {path.name}")
            return False
        self.statusMessage.emit(f"Analyserer {path.name} …")
        try:
            info = probe_media(path)
        except ConversionError as error:
            QMessageBox.critical(self, "Videoen kunne ikke læses", str(error))
            return False

        resolved_path = path.resolve()
        replacing_video = self.video_path is not None and self.video_path != resolved_path
        if replacing_video:
            self._clear_text_for_new_video()

        self.player.stop()
        self.video_path = resolved_path
        self.media_info = info
        self.output_path = None
        self.duration_ms = max(1, round(info.duration_seconds * 1000))
        self._selected_playback_end_ms = None
        self._media_error_shown = False
        self._preview_source = self.video_path
        self._preview_preroll_pending = True
        self.audio_output.setMuted(True)
        self.video_canvas.clear_frame("Indlæser forhåndsvisning …")
        self.video_canvas.set_subtitle_text("")
        self.player.setSource(QUrl.fromLocalFile(str(self.video_path)))
        self.timeline.setRange(0, self.duration_ms)
        self.timeline.setValue(0)
        self.timeline.set_selection(0, 0)
        self.timeline.setEnabled(True)
        self.play_button.setEnabled(True)
        self.video_label.setText(f"{path.name}\n{path.parent}")
        fps = f" · {info.frame_rate:.2f} fps" if info.frame_rate else ""
        self.video_info_label.setText(
            f"{format_duration(info.duration_seconds)} · {info.width}×{info.height}{fps} · "
            f"{format_size(info.size_bytes)}"
        )
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self._update_time_label(0)
        self._update_subtitle_preview(0)
        self._update_ready_state()
        expected_source = self.video_path
        QTimer.singleShot(5000, lambda: self._on_preview_timeout(expected_source))
        self.statusMessage.emit(f"Video klar: {path.name}")
        return True

    def _clear_text_for_new_video(self) -> None:
        """Start a clean subtitle project when another video replaces the current one."""
        self.cues = []
        self.subtitle_path = None
        self.output_path = None
        self._table_update_in_progress = True
        self.cue_table.setRowCount(0)
        self._table_update_in_progress = False
        self.subtitle_label.setText(
            "Valgfrit: Slip en SRT/VTT her, eller tilføj en enkelt tekstboks"
        )
        self.subtitle_info_label.setText("Ingen undertekstfil valgt")
        self.video_canvas.set_overlay_previews([])
        self.video_canvas.set_overlay_geometry(None)
        self.timeline.set_selection(0, 0)
        self.method_combo.setCurrentText(SOFT_SUBTITLE_MODE)
        self.position_combo.setCurrentText("Nederst")
        self.language_combo.setCurrentText("Engelsk")

    def load_subtitle(self, path: Path) -> bool:
        if self.process is not None:
            return False
        try:
            cues = read_subtitle_file(path)
        except SubtitleError as error:
            QMessageBox.critical(self, "Undertekstfilen kunne ikke læses", str(error))
            return False
        self.subtitle_path = path.resolve()
        self.cues = cues
        self.output_path = None
        self.subtitle_label.setText(f"{path.name}\n{path.parent}")
        self._table_update_in_progress = True
        self.cue_table.setRowCount(0)
        for cue in cues:
            self._append_cue_row(cue)
        self._table_update_in_progress = False
        self.cue_table.setCurrentCell(0, 2)
        self.cue_table.selectRow(0)
        self._highlight_cue(0)
        self._update_cue_summary()
        self._update_subtitle_preview(self.player.position())
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self._update_ready_state()
        self.statusMessage.emit(f"Undertekster klar: {path.name}")
        return True

    def _default_overlay_geometry(self) -> OverlayGeometry:
        return OverlayGeometry(
            x=0.16,
            y=0.08 if self.position_combo.currentText() == "Øverst" else 0.76,
            width=0.68,
            height=0.16,
        )

    def _append_cue_row(
        self,
        cue: SubtitleCue,
        geometry: OverlayGeometry | None = None,
        *,
        custom_overlay: bool = False,
        overlay_style: str = WHITE_ON_BLACK_STYLE,
        whole_video: bool = False,
    ) -> int:
        row = self.cue_table.rowCount()
        self.cue_table.insertRow(row)
        start_item = QTableWidgetItem(format_timestamp(cue.start))
        start_item.setData(Qt.ItemDataRole.UserRole, cue.start)
        end_item = QTableWidgetItem(format_timestamp(cue.end))
        end_item.setData(Qt.ItemDataRole.UserRole, cue.end)
        self.cue_table.setItem(row, 0, start_item)
        self.cue_table.setItem(row, 1, end_item)
        text_item = QTableWidgetItem(cue.text.replace("\n", " "))
        text_item.setData(
            Qt.ItemDataRole.UserRole,
            (
                (geometry or self._default_overlay_geometry()).normalized().as_dict()
                if custom_overlay
                else None
            ),
        )
        text_item.setData(CUSTOM_OVERLAY_ROLE, custom_overlay)
        text_item.setData(
            CUSTOM_OVERLAY_STYLE_ROLE,
            overlay_style if overlay_style in CUSTOM_OVERLAY_STYLES else WHITE_ON_BLACK_STYLE,
        )
        text_item.setData(
            CUSTOM_OVERLAY_WHOLE_VIDEO_ROLE,
            bool(custom_overlay and whole_video),
        )
        self.cue_table.setItem(row, 2, text_item)
        return row

    def _overlay_geometry_for_row(self, row: int) -> OverlayGeometry:
        item = self.cue_table.item(row, 2)
        if not item or not bool(item.data(CUSTOM_OVERLAY_ROLE)):
            return self._default_overlay_geometry()
        geometry = OverlayGeometry.from_value(
            item.data(Qt.ItemDataRole.UserRole)
        )
        return geometry or self._default_overlay_geometry()

    def _overlay_style_for_row(self, row: int) -> str:
        item = self.cue_table.item(row, 2)
        if not item or not bool(item.data(CUSTOM_OVERLAY_ROLE)):
            return WHITE_ON_BLACK_STYLE
        style = item.data(CUSTOM_OVERLAY_STYLE_ROLE)
        return style if style in CUSTOM_OVERLAY_STYLES else WHITE_ON_BLACK_STYLE

    def _set_overlay_geometry_for_row(
        self, row: int, geometry: OverlayGeometry
    ) -> None:
        item = self.cue_table.item(row, 2)
        if not item:
            return
        self._table_update_in_progress = True
        item.setData(Qt.ItemDataRole.UserRole, geometry.normalized().as_dict())
        item.setData(CUSTOM_OVERLAY_ROLE, True)
        self._table_update_in_progress = False

    @Slot(object)
    def _on_overlay_geometry_changed(self, value: object) -> None:
        geometry = value if isinstance(value, OverlayGeometry) else None
        row = self.cue_table.currentRow()
        if geometry is None or row < 0 or self.process is not None:
            return
        item = self.cue_table.item(row, 2)
        if not item or not bool(item.data(CUSTOM_OVERLAY_ROLE)):
            return
        self._set_overlay_geometry_for_row(row, geometry)
        self.subtitle_path = None
        self.subtitle_label.setText("Egne eller redigerede tekster i tabellen")
        self.output_path = None
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self.statusMessage.emit("Tekstboksens placering og størrelse er opdateret")

    @Slot(str)
    def _on_overlay_style_changed(self, style: str) -> None:
        if self._table_update_in_progress or style not in CUSTOM_OVERLAY_STYLES:
            return
        row = self.cue_table.currentRow()
        item = self.cue_table.item(row, 2) if row >= 0 else None
        if not item or not bool(item.data(CUSTOM_OVERLAY_ROLE)):
            return
        self._table_update_in_progress = True
        item.setData(CUSTOM_OVERLAY_STYLE_ROLE, style)
        self._table_update_in_progress = False
        self.subtitle_path = None
        self.output_path = None
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self._update_subtitle_preview(self.player.position())
        self.statusMessage.emit(f"Tekstboksens udseende er ændret til: {style}")

    def _update_cue_summary(self) -> None:
        if not self.cues:
            self.subtitle_info_label.setText("Ingen tekstfelter endnu")
            return
        last_end = max(cue.end for cue in self.cues)
        self.subtitle_info_label.setText(
            f"{len(self.cues)} tekstfelter · slutter {format_timestamp(last_end)}"
        )

    def _read_cues_from_table(self, *, show_error: bool) -> list[SubtitleCue] | None:
        cues: list[SubtitleCue] = []
        first_error = ""
        self._table_update_in_progress = True
        try:
            for row in range(self.cue_table.rowCount()):
                start_item = self.cue_table.item(row, 0)
                end_item = self.cue_table.item(row, 1)
                text_item = self.cue_table.item(row, 2)
                if not start_item or not end_item or not text_item:
                    first_error = f"Tekstfelt {row + 1} er ufuldstændigt."
                    break
                for item in (start_item, end_item, text_item):
                    item.setBackground(QColor(Qt.GlobalColor.transparent))
                whole_video = bool(
                    text_item.data(CUSTOM_OVERLAY_WHOLE_VIDEO_ROLE)
                )
                if whole_video and self.duration_ms:
                    start = 0.0
                    end = self.duration_ms / 1000
                    start_item.setText(format_timestamp(start))
                    end_item.setText(format_timestamp(end))
                else:
                    try:
                        start = parse_subtitle_timestamp(start_item.text())
                    except SubtitleError:
                        start_item.setBackground(QColor("#6b2020"))
                        first_error = (
                            f"Starttiden i tekstfelt {row + 1} skal skrives som "
                            "00:00:00.000."
                        )
                        break
                    try:
                        end = parse_subtitle_timestamp(end_item.text())
                    except SubtitleError:
                        end_item.setBackground(QColor("#6b2020"))
                        first_error = (
                            f"Sluttiden i tekstfelt {row + 1} skal skrives som "
                            "00:00:00.000."
                        )
                        break
                if end <= start:
                    start_item.setBackground(QColor("#6b2020"))
                    end_item.setBackground(QColor("#6b2020"))
                    first_error = f"Sluttiden i tekstfelt {row + 1} skal ligge efter starttiden."
                    break
                if self.duration_ms and end * 1000 > self.duration_ms + 50:
                    end_item.setBackground(QColor("#6b2020"))
                    first_error = f"Tekstfelt {row + 1} slutter efter videoens slutning."
                    break
                text = text_item.text().strip()
                if not text:
                    text_item.setBackground(QColor("#6b2020"))
                    first_error = f"Skriv tekst i tekstfelt {row + 1}."
                    break
                start_item.setData(Qt.ItemDataRole.UserRole, start)
                end_item.setData(Qt.ItemDataRole.UserRole, end)
                cues.append(SubtitleCue(start=start, end=end, text=text))
        finally:
            self._table_update_in_progress = False
        if first_error:
            if show_error:
                QMessageBox.warning(self, "Ret tekstfeltet", first_error)
            return None
        return cues

    def _sync_cues_from_table(self, *, show_error: bool = False) -> bool:
        cues = self._read_cues_from_table(show_error=show_error)
        if cues is None:
            self.save_button.setEnabled(False)
            self.stage_label.setText("Ret den markerede fejl i teksttabellen")
            return False
        self.cues = cues
        self._update_cue_summary()
        self._update_subtitle_preview(self.player.position())
        self._update_ready_state()
        return True

    @Slot(QTableWidgetItem)
    def _on_cue_item_changed(self, item: QTableWidgetItem) -> None:
        if self._table_update_in_progress:
            return
        if item.column() in (0, 1):
            text_item = self.cue_table.item(item.row(), 2)
            if text_item and bool(
                text_item.data(CUSTOM_OVERLAY_WHOLE_VIDEO_ROLE)
            ):
                self._table_update_in_progress = True
                text_item.setData(CUSTOM_OVERLAY_WHOLE_VIDEO_ROLE, False)
                self._table_update_in_progress = False
        self.subtitle_path = None
        self.subtitle_label.setText("Egne eller redigerede tekster i tabellen")
        self.output_path = None
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self._sync_cues_from_table()

    @Slot()
    def add_manual_cue(self) -> None:
        if not self.video_path or self.process is not None:
            return
        duration_choice = self.new_cue_duration_combo.currentData()
        whole_video = duration_choice == WHOLE_VIDEO_DURATION
        start, end = manual_cue_bounds(
            duration_ms=self.duration_ms,
            position_ms=self.player.position(),
            duration_choice=duration_choice,
        )
        cue = SubtitleCue(start=start, end=end, text="Skriv din tekst her")
        self._table_update_in_progress = True
        row = self._append_cue_row(
            cue,
            self._default_overlay_geometry(),
            custom_overlay=True,
            whole_video=whole_video,
        )
        self._table_update_in_progress = False
        self.subtitle_path = None
        self.subtitle_label.setText("Egne tekster i tabellen")
        self.method_combo.setCurrentText(BURN_SUBTITLE_MODE)
        self.cue_table.setCurrentCell(row, 2)
        self.cue_table.selectRow(row)
        self._sync_cues_from_table()
        self._highlight_cue(row)
        self.player.setPosition(round(start * 1000))
        text_item = self.cue_table.item(row, 2)
        if text_item:
            self.cue_table.editItem(text_item)
        self.statusMessage.emit(
            "Nyt tekstfelt oprettet for hele videoen"
            if whole_video
            else f"Nyt tekstfelt oprettet ved {format_timestamp(start)}"
        )

    @Slot()
    def set_cue_start_from_player(self) -> None:
        row = self.cue_table.currentRow()
        bounds = self._cue_bounds_ms(row)
        if not bounds:
            return
        position = self.player.position()
        if position >= bounds[1]:
            QMessageBox.warning(
                self, "Ugyldigt startpunkt", "Startpunktet skal ligge før sluttiden."
            )
            return
        item = self.cue_table.item(row, 0)
        if item:
            item.setText(format_timestamp(position / 1000))

    @Slot()
    def set_cue_end_from_player(self) -> None:
        row = self.cue_table.currentRow()
        bounds = self._cue_bounds_ms(row)
        if not bounds:
            return
        position = self.player.position()
        if position <= bounds[0]:
            QMessageBox.warning(
                self, "Ugyldigt slutpunkt", "Slutpunktet skal ligge efter starttiden."
            )
            return
        item = self.cue_table.item(row, 1)
        if item:
            item.setText(format_timestamp(position / 1000))

    @Slot()
    def delete_selected_cues(self) -> None:
        if self.process is not None:
            return
        rows = sorted(
            {index.row() for index in self.cue_table.selectionModel().selectedRows()},
            reverse=True,
        )
        if not rows and self.cue_table.currentRow() >= 0:
            rows = [self.cue_table.currentRow()]
        if not rows:
            return
        self._table_update_in_progress = True
        for row in rows:
            self.cue_table.removeRow(row)
        self._table_update_in_progress = False
        self.subtitle_path = None
        self.subtitle_label.setText("Egne eller redigerede tekster i tabellen")
        self._sync_cues_from_table()
        if self.cue_table.rowCount():
            next_row = min(rows[-1], self.cue_table.rowCount() - 1)
            self.cue_table.setCurrentCell(next_row, 2)
            self.cue_table.selectRow(next_row)
            self._highlight_cue(next_row)
        else:
            self.timeline.set_selection(0, 0)
            self.video_canvas.set_subtitle_text("")
        self.statusMessage.emit(f"{len(rows)} tekstfelt slettet")

    @Slot()
    def _update_cue_buttons(self) -> None:
        has_video = self.video_path is not None
        current_row = self.cue_table.currentRow()
        has_row = current_row >= 0
        current_item = self.cue_table.item(current_row, 2) if has_row else None
        has_custom_overlay = bool(
            current_item and current_item.data(CUSTOM_OVERLAY_ROLE)
        )
        idle = self.process is None
        self.add_cue_button.setEnabled(has_video and idle)
        self.set_start_button.setEnabled(has_video and has_row and idle)
        self.set_end_button.setEnabled(has_video and has_row and idle)
        self.delete_cue_button.setEnabled(has_row and idle)
        self.overlay_style_combo.blockSignals(True)
        self.overlay_style_combo.setCurrentText(
            self._overlay_style_for_row(current_row)
            if has_custom_overlay
            else WHITE_ON_BLACK_STYLE
        )
        self.overlay_style_combo.blockSignals(False)
        self.overlay_style_label.setEnabled(has_custom_overlay and idle)
        self.overlay_style_combo.setEnabled(has_custom_overlay and idle)

    @Slot(QTableWidgetItem, QTableWidgetItem)
    def _on_current_cue_item_changed(
        self, current: QTableWidgetItem | None, _previous: QTableWidgetItem | None
    ) -> None:
        if current and not self._table_update_in_progress:
            self._highlight_cue(current.row())
            self._update_subtitle_preview(self.player.position())
        self._update_cue_buttons()

    def _update_ready_state(self) -> None:
        ready = self.video_path is not None and bool(self.cues)
        self.save_button.setEnabled(ready and self.process is None)
        self.options_group.setEnabled(self.process is None)
        self.play_cue_button.setEnabled(
            self.video_path is not None and self.cue_table.currentRow() >= 0
        )
        self.stage_label.setText(
            "Klar til at gemme videoen"
            if ready
            else (
                "Vælg en SRT/VTT-fil, eller tilføj en valgfri tekstboks"
                if self.video_path
                else "Vælg en video og en SRT/VTT-fil"
            )
        )
        self._update_cue_buttons()

    @Slot()
    def _update_method_options(self) -> None:
        burned = self.method_combo.currentText() == BURN_SUBTITLE_MODE
        self.format_combo.blockSignals(True)
        self.format_combo.clear()
        self.format_combo.addItems(["MP4", "MKV"] if burned else ["MKV", "MP4"])
        self.format_combo.blockSignals(False)
        for widget in (
            self.quality_label,
            self.quality_combo,
            self.font_size_label,
            self.font_size_combo,
            self.position_label,
            self.position_combo,
        ):
            widget.setEnabled(burned)
        self.method_note.setText(
            "Video og lyd genkodes ikke. MKV anbefales, fordi formatet kan rumme "
            "flest codec-kombinationer og et almindeligt SRT-spor. Manuel placering "
            "og boksstørrelse bruges kun ved indbrænding."
            if not burned
            else "Teksten bliver en permanent del af billedet. Videoen genkodes som "
                "H.264; lyd gemmes som AAC. Forhåndsvisningen viser placering og størrelse "
            "vejledende. Træk boksen med musen, og træk i det røde hjørne for at "
            "ændre størrelsen. FFmpeg gemmer hvid tekst i en massiv sort boks."
        )
        self._update_preview_style()

    @Slot()
    def _update_preview_style(self) -> None:
        self.video_canvas.set_subtitle_style(
            self.font_size_combo.currentText(), self.position_combo.currentText()
        )
        self._update_subtitle_preview(self.player.position())

    def _prepare_user_playback(self) -> None:
        if self._preview_preroll_pending:
            self._preview_preroll_pending = False
            self.audio_output.setMuted(False)

    @Slot()
    def toggle_playback(self) -> None:
        if not self.video_path:
            return
        self._prepare_user_playback()
        self._selected_playback_end_ms = None
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if self.duration_ms and self.player.position() >= self.duration_ms - 25:
                self.player.setPosition(0)
            self.player.play()

    @Slot(int)
    def seek_preview(self, position: int) -> None:
        if not self.video_path:
            return
        self._prepare_user_playback()
        self._selected_playback_end_ms = None
        self.player.setPosition(position)

    def _cue_bounds_ms(self, row: int) -> tuple[int, int] | None:
        if row < 0 or row >= self.cue_table.rowCount():
            return None
        start_item = self.cue_table.item(row, 0)
        end_item = self.cue_table.item(row, 1)
        if not start_item or not end_item:
            return None
        try:
            start = parse_subtitle_timestamp(start_item.text())
            end = parse_subtitle_timestamp(end_item.text())
        except SubtitleError:
            return None
        return round(start * 1000), round(end * 1000)

    def _highlight_cue(self, row: int) -> None:
        bounds = self._cue_bounds_ms(row)
        if not bounds:
            return
        if self.cue_table.currentRow() != row:
            self.cue_table.setCurrentCell(row, 2)
            self.cue_table.selectRow(row)
        item = self.cue_table.item(row, 2)
        if item:
            self.cue_table.scrollToItem(item, QAbstractItemView.ScrollHint.PositionAtCenter)
        self.timeline.set_selection(*bounds)
        custom_overlay = bool(item and item.data(CUSTOM_OVERLAY_ROLE))
        self.video_canvas.set_overlay_geometry(
            self._overlay_geometry_for_row(row), selected=custom_overlay
        )
        self.play_cue_button.setEnabled(self.video_path is not None and self.process is None)

    @Slot(int, int)
    def seek_to_cue(self, row: int, _column: int) -> None:
        bounds = self._cue_bounds_ms(row)
        if not bounds or not self.video_path:
            return
        self._prepare_user_playback()
        self._selected_playback_end_ms = None
        self._highlight_cue(row)
        self.player.setPosition(bounds[0])

    @Slot()
    def play_selected_cue(self) -> None:
        self._play_cue(self.cue_table.currentRow())

    @Slot(int, int)
    def play_cue_from_row(self, row: int, _column: int) -> None:
        self._play_cue(row)

    def _play_cue(self, row: int) -> None:
        bounds = self._cue_bounds_ms(row)
        if not bounds or not self.video_path:
            return
        self._prepare_user_playback()
        self._highlight_cue(row)
        self._selected_playback_end_ms = bounds[1]
        self.player.setPosition(bounds[0])
        self.player.play()

    @Slot(int)
    def _on_player_position_changed(self, position: int) -> None:
        self.timeline.setValue(position)
        self._update_time_label(position)
        self._update_subtitle_preview(position)
        selected_end = self._selected_playback_end_ms
        if selected_end is not None and position >= selected_end:
            self._selected_playback_end_ms = None
            self.player.pause()
            if position != selected_end:
                self.player.setPosition(selected_end)

    def _update_subtitle_preview(self, position: int) -> None:
        active_rows = [
            row
            for row, cue in enumerate(self.cues)
            if cue.start * 1000 <= position < cue.end * 1000
        ]
        current_row = self.cue_table.currentRow()
        if active_rows and current_row not in active_rows:
            current_row = active_rows[0]
            self._highlight_cue(current_row)
        entries = [
            (
                self.cues[row].text,
                self._overlay_geometry_for_row(row),
                row == current_row
                and bool(
                    self.cue_table.item(row, 2)
                    and self.cue_table.item(row, 2).data(CUSTOM_OVERLAY_ROLE)
                ),
                self._overlay_style_for_row(row),
            )
            for row in active_rows
        ]
        self.video_canvas.set_overlay_previews(entries)

    @Slot(int)
    def _on_player_duration_changed(self, duration: int) -> None:
        probed_duration = (
            round(self.media_info.duration_seconds * 1000)
            if self.media_info and self.media_info.duration_seconds > 0
            else 0
        )
        effective_duration = probed_duration or duration
        if effective_duration > 0:
            duration_changed = effective_duration != self.duration_ms
            self.duration_ms = effective_duration
            self.timeline.setRange(0, effective_duration)
            self._update_time_label()
            has_whole_video_cue = any(
                bool(
                    self.cue_table.item(row, 2)
                    and self.cue_table.item(row, 2).data(
                        CUSTOM_OVERLAY_WHOLE_VIDEO_ROLE
                    )
                )
                for row in range(self.cue_table.rowCount())
            )
            if duration_changed and has_whole_video_cue:
                self._sync_cues_from_table()

    @Slot(QMediaPlayer.PlaybackState)
    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        self.play_button.setText(
            "⏸  Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "▶  Afspil"
        )

    @Slot(QMediaPlayer.MediaStatus)
    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if self._preview_preroll_pending and status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        ):
            self.player.play()
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._cancel_preview_preroll()

    @Slot(QVideoFrame)
    def _on_video_frame_changed(self, frame: QVideoFrame) -> None:
        if not self._preview_preroll_pending or not frame.isValid():
            return
        self._preview_preroll_pending = False
        self.player.pause()
        self.player.setPosition(0)
        self.audio_output.setMuted(False)

    def _cancel_preview_preroll(self) -> None:
        self._preview_preroll_pending = False
        self.audio_output.setMuted(False)

    def _on_preview_timeout(self, expected_source: Path) -> None:
        if not self._preview_preroll_pending or self._preview_source != expected_source:
            return
        self.player.pause()
        self._cancel_preview_preroll()
        self.video_canvas.clear_frame(
            "Videoen kan behandles med FFmpeg, men dens codec kunne ikke forhåndsvises."
        )

    @Slot(QMediaPlayer.Error, str)
    def _on_media_error(self, _error: QMediaPlayer.Error, message: str) -> None:
        self._cancel_preview_preroll()
        self.video_canvas.clear_frame(
            "Videoen kan behandles med FFmpeg, men kunne ikke afspilles i Qt."
        )
        if message:
            self.statusMessage.emit(f"Afspillerfejl: {message}")
        if not self._media_error_shown:
            self._media_error_shown = True
            QMessageBox.warning(
                self,
                "Videoen kan ikke forhåndsvises",
                "Qt-afspilleren kunne ikke vise videoens codec. Underteksterne kan "
                "stadig gemmes med FFmpeg."
                + (f"\n\n{message}" if message else ""),
            )

    def _update_time_label(self, position: int | None = None) -> None:
        if position is None:
            position = self.player.position()
        self.time_label.setText(
            f"{format_timestamp(position / 1000)} / {format_timestamp(self.duration_ms / 1000)}"
        )

    def pause_preview(self) -> None:
        self.player.pause()
        self._selected_playback_end_ms = None
        if self._preview_preroll_pending:
            self._cancel_preview_preroll()

    def _prepare_output_job(self, output_path: Path, output_format: str):
        assert self.video_path is not None
        assert self.media_info is not None
        custom_rows = [
            row
            for row in range(self.cue_table.rowCount())
            if bool(
                self.cue_table.item(row, 2)
                and self.cue_table.item(row, 2).data(CUSTOM_OVERLAY_ROLE)
            )
        ]
        if self.method_combo.currentText() != BURN_SUBTITLE_MODE or not custom_rows:
            return prepare_subtitle_job(
                self.video_path,
                output_path,
                self.cues,
                mode=self.method_combo.currentText(),
                output_format=output_format,
                quality=self.quality_combo.currentText(),
                font_size=self.font_size_combo.currentText(),
                position=self.position_combo.currentText(),
                language=self.language_combo.currentText(),
                width=self.media_info.width,
                height=self.media_info.height,
            )

        work_directory = create_subtitle_work_directory()
        try:
            overlays: list[GraphicOverlay] = []
            base_cues: list[SubtitleCue] = []
            for row, cue in enumerate(self.cues):
                if row in custom_rows:
                    overlays.append(
                        render_graphic_overlay(
                            work_directory / f"overlay-{row:04d}.png",
                            cue,
                            self._overlay_geometry_for_row(row),
                            video_width=self.media_info.width,
                            video_height=self.media_info.height,
                            font_size=self.font_size_combo.currentText(),
                            overlay_style=self._overlay_style_for_row(row),
                        )
                    )
                else:
                    base_cues.append(cue)
            base_ass_path = None
            if base_cues:
                base_ass_path = work_directory / "base_subtitles.ass"
                write_ass_file(
                    base_ass_path,
                    base_cues,
                    width=self.media_info.width,
                    height=self.media_info.height,
                    font_size=self.font_size_combo.currentText(),
                    position=self.position_combo.currentText(),
                )
            return prepare_graphic_overlay_job(
                self.video_path,
                output_path,
                overlays,
                output_format=output_format,
                quality=self.quality_combo.currentText(),
                work_directory=work_directory,
                base_ass_path=base_ass_path,
            )
        except Exception:
            cleanup_subtitle_job(work_directory)
            raise

    @Slot()
    def choose_output_and_start(self) -> None:
        if not self.video_path or not self.media_info or self.process:
            return
        if not self._sync_cues_from_table(show_error=True) or not self.cues:
            return
        output_format = self.format_combo.currentText()
        extension = OUTPUT_EXTENSIONS[output_format]
        suggested = self.video_path.with_name(
            f"{self.video_path.stem}_med_undertekster{extension}"
        )
        output_name, _ = QFileDialog.getSaveFileName(
            self,
            "Gem video med undertekster",
            str(suggested),
            f"{output_format}-video (*{extension})",
        )
        if not output_name:
            return
        output_path = Path(output_name)
        if output_path.suffix.lower() != extension:
            output_path = output_path.with_suffix(extension)
        if output_path.resolve() == self.video_path.resolve():
            QMessageBox.warning(self, "Vælg et andet filnavn", "Inputfilen må ikke overskrives.")
            return
        try:
            job = self._prepare_output_job(output_path, output_format)
        except (SubtitleError, OSError) as error:
            QMessageBox.critical(self, "Jobbet kunne ikke startes", str(error))
            return
        self.output_path = output_path
        self._work_directory = job.work_directory
        self._start_process(job.command)

    def _start_process(self, command: list[str]) -> None:
        self.pause_preview()
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        if self._work_directory:
            self.process.setWorkingDirectory(str(self._work_directory))
        self.process.readyReadStandardOutput.connect(self._read_progress)
        self.process.readyReadStandardError.connect(self._read_errors)
        self.process.finished.connect(self._process_finished)
        self.process.errorOccurred.connect(self._process_error)
        self._progress_buffer = ""
        self._error_buffer = ""
        self._cancel_requested = False
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.cancel_button.setVisible(True)
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self._set_running(True)
        self.statusMessage.emit("Gemmer video med undertekster …")
        self.process.start(command[0], command[1:])

    def _set_running(self, running: bool) -> None:
        self.open_video_button.setEnabled(not running)
        self.open_subtitle_button.setEnabled(not running)
        self.new_cue_duration_combo.setEnabled(not running)
        self.options_group.setEnabled(not running)
        self.save_button.setEnabled(
            not running and self.video_path is not None and bool(self.cues)
        )
        self.play_cue_button.setEnabled(
            not running and self.video_path is not None and self.cue_table.currentRow() >= 0
        )
        self.cue_table.setEnabled(not running)
        self._update_cue_buttons()

    @Slot()
    def _read_progress(self) -> None:
        if not self.process or not self.media_info:
            return
        self._progress_buffer += bytes(self.process.readAllStandardOutput()).decode(
            "utf-8", errors="replace"
        )
        lines = self._progress_buffer.split("\n")
        self._progress_buffer = lines.pop()
        for line in lines:
            key, separator, value = line.strip().partition("=")
            if not separator:
                continue
            if key in {"out_time_us", "out_time_ms"}:
                try:
                    elapsed = int(value)
                except ValueError:
                    continue
                total = max(1, round(self.media_info.duration_seconds * 1_000_000))
                self.progress.setValue(min(99, round(elapsed / total * 100)))
            elif key == "progress" and value == "end":
                self.progress.setValue(100)

    @Slot()
    def _read_errors(self) -> None:
        if self.process:
            self._error_buffer += bytes(self.process.readAllStandardError()).decode(
                "utf-8", errors="replace"
            )
            self._error_buffer = self._error_buffer[-16000:]

    @Slot(int, QProcess.ExitStatus)
    def _process_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        process = self.process
        self.process = None
        self.cancel_button.setVisible(False)
        self._set_running(False)
        cleanup_subtitle_job(self._work_directory)
        self._work_directory = None
        if self._cancel_requested:
            self._remove_partial_output()
            self.progress.setVisible(False)
            self.stage_label.setText("Handlingen blev annulleret")
            self.statusMessage.emit("Undertekstjobbet blev annulleret")
        elif exit_code == 0 and self.output_path and self.output_path.exists():
            self.progress.setValue(100)
            self.open_output_button.setVisible(True)
            self.result_button.setVisible(True)
            method = self.method_combo.currentText().lower()
            self.stage_label.setText(f"Færdig · {method}")
            self.statusMessage.emit(f"Video med undertekster er gemt: {self.output_path.name}")
            QMessageBox.information(
                self,
                "Videoen er klar",
                f"Videoen er gemt som:\n\n{self.output_path}",
            )
        else:
            self._remove_partial_output()
            self.progress.setVisible(False)
            details = self._error_buffer.strip().splitlines()
            message = details[-1] if details else "FFmpeg returnerede en ukendt fejl."
            self.stage_label.setText("Undertekstjobbet mislykkedes")
            self.statusMessage.emit("Undertekstjobbet mislykkedes")
            QMessageBox.critical(self, "Videoen kunne ikke gemmes", message)
        if process:
            process.deleteLater()

    @Slot(QProcess.ProcessError)
    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error != QProcess.ProcessError.FailedToStart or not self.process:
            return
        process = self.process
        self.process = None
        cleanup_subtitle_job(self._work_directory)
        self._work_directory = None
        self.cancel_button.setVisible(False)
        self.progress.setVisible(False)
        self._set_running(False)
        self._remove_partial_output()
        QMessageBox.critical(
            self,
            "FFmpeg kunne ikke startes",
            "Kontrollér, at FFmpeg er installeret og tilgængeligt i PATH.",
        )
        process.deleteLater()

    @Slot()
    def cancel_operation(self) -> None:
        if self.process:
            self._cancel_requested = True
            self.statusMessage.emit("Annullerer undertekstjobbet …")
            self.process.kill()

    def _remove_partial_output(self) -> None:
        if self.output_path and self.output_path.exists():
            try:
                self.output_path.unlink()
            except OSError:
                pass

    @Slot()
    def open_output_folder(self) -> None:
        if self.output_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output_path.parent.resolve())))

    @Slot()
    def request_send_to_clip(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToClipRequested.emit(str(self.output_path.resolve()))

    @Slot()
    def request_send_to_convert(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToConvertRequested.emit(str(self.output_path.resolve()))

    @Slot()
    def request_send_to_join(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToJoinRequested.emit(str(self.output_path.resolve()))

    @Slot()
    def request_send_to_transcribe(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToTranscribeRequested.emit(str(self.output_path.resolve()))
