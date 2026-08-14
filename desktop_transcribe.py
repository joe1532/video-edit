from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRect, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QImage,
    QMouseEvent,
    QPainter,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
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
    QSizePolicy,
    QSlider,
    QSplitter,
    QStyle,
    QStyleOptionSlider,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from transcription_engine import (
    LANGUAGE_OPTIONS,
    MODEL_OPTIONS,
    SUPPORTED_MEDIA_FORMATS,
    TranscriptSegment,
    TranscriptionCancelled,
    TranscriptionError,
    TranscriptionMediaInfo,
    faster_whisper_available,
    probe_transcription_media,
    transcribe_media,
    write_transcript,
)


VIDEO_FORMATS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


class TranscriptTimelineSlider(QSlider):
    """Click-to-seek timeline that highlights the active transcript segment."""

    seekRequested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self._selection_start = 0
        self._selection_end = 0
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setTracking(True)

    def set_selection(self, start: int, end: int) -> None:
        self._selection_start = max(self.minimum(), min(int(start), self.maximum()))
        self._selection_end = max(self.minimum(), min(int(end), self.maximum()))
        self.update()

    def _value_from_x(self, x_position: float) -> int:
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            option,
            QStyle.SubControl.SC_SliderGroove,
            self,
        )
        usable_width = max(1, groove.width())
        relative_x = max(0, min(int(x_position) - groove.x(), usable_width))
        return QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), relative_x, usable_width
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            value = self._value_from_x(event.position().x())
            self.setValue(value)
            self.seekRequested.emit(value)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton:
            value = self._value_from_x(event.position().x())
            self.setValue(value)
            self.seekRequested.emit(value)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            value = self._value_from_x(event.position().x())
            self.setValue(value)
            self.seekRequested.emit(value)
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().paintEvent(event)
        if self.maximum() <= self.minimum() or self._selection_end <= self._selection_start:
            return
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider,
            option,
            QStyle.SubControl.SC_SliderGroove,
            self,
        )
        start_x = groove.x() + QStyle.sliderPositionFromValue(
            self.minimum(), self.maximum(), self._selection_start, groove.width()
        )
        end_x = groove.x() + QStyle.sliderPositionFromValue(
            self.minimum(), self.maximum(), self._selection_end, groove.width()
        )
        painter = QPainter(self)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ff4b4b"))
        painter.drawRoundedRect(
            start_x, groove.center().y() - 3, max(2, end_x - start_x), 6, 3, 3
        )


class TranscriptionVideoCanvas(QWidget):
    """Paint video frames without relying on a native video overlay."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image = QImage()
        self._message = "Åbn en video for at se den her"
        self.setObjectName("videoCanvas")
        self.setMinimumHeight(210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    @Slot(QVideoFrame)
    def present_frame(self, frame: QVideoFrame) -> None:
        if not frame.isValid():
            return
        image = frame.toImage()
        if image.isNull():
            return
        self._image = image
        self._message = ""
        self.update()

    def clear_frame(self, message: str = "") -> None:
        self._image = QImage()
        self._message = message
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#050608"))
        if self._image.isNull():
            painter.setPen(QColor("#89909d"))
            painter.drawText(
                self.rect().adjusted(20, 20, -20, -20),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._message,
            )
            return
        image_size = self._image.size()
        image_size.scale(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRect(0, 0, image_size.width(), image_size.height())
        target.moveCenter(self.rect().center())
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(target, self._image)


def format_duration(seconds: float) -> str:
    total_seconds = max(0, round(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_size(size_bytes: int) -> str:
    size_mb = size_bytes / (1024 * 1024)
    return f"{size_mb / 1024:.2f} GB" if size_mb >= 1024 else f"{size_mb:.1f} MB"


def format_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    total_seconds, millis = divmod(milliseconds, 1000)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{millis:03d}"


class TranscriptionWorker(QObject):
    phaseChanged = Signal(str)
    progressChanged = Signal(int)
    segmentReady = Signal(object)
    finished = Signal(object, str, float, int)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        input_path: Path,
        *,
        model_name: str,
        language: str | None,
        device_choice: str,
        strict_filter: bool,
        duration_seconds: float,
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.model_name = model_name
        self.language = language
        self.device_choice = device_choice
        self.strict_filter = strict_filter
        self.duration_seconds = duration_seconds
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    @Slot()
    def run(self) -> None:
        try:
            segments, detected_language, probability, filtered_count = transcribe_media(
                self.input_path,
                model_name=self.model_name,
                language=self.language,
                device_choice=self.device_choice,
                strict_filter=self.strict_filter,
                duration_seconds=self.duration_seconds,
                should_cancel=self._cancel_event.is_set,
                on_phase=self.phaseChanged.emit,
                on_progress=self.progressChanged.emit,
                on_segment=self.segmentReady.emit,
            )
        except TranscriptionCancelled:
            self.cancelled.emit()
        except TranscriptionError as error:
            self.failed.emit(str(error))
        except Exception as error:  # Defensive boundary around the model runtime.
            self.failed.emit(f"Uventet transskriptionsfejl: {error}")
        else:
            self.finished.emit(segments, detected_language, probability, filtered_count)


class TranscriptionPage(QWidget):
    statusMessage = Signal(str)
    sendToSubtitlesRequested = Signal(str, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.input_path: Path | None = None
        self.media_info: TranscriptionMediaInfo | None = None
        self.segments: list[TranscriptSegment] = []
        self.last_export_path: Path | None = None
        self.thread: QThread | None = None
        self.worker: TranscriptionWorker | None = None
        self.duration_ms = 0
        self._selected_playback_end_ms: int | None = None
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
        self._update_runtime_note()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(9)

        title = QLabel("📝 Transskription")
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "Lav lokal tale-til-tekst med Faster-Whisper, ret teksten, og eksportér "
            "som TXT, SRT eller VTT. Video og lyd forlader ikke computeren."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.drop_frame = QFrame()
        self.drop_frame.setObjectName("dropFrame")
        drop_layout = QHBoxLayout(self.drop_frame)
        drop_layout.setContentsMargins(12, 7, 12, 7)
        self.file_label = QLabel("Slip en video- eller lydfil her, eller vælg den fra computeren")
        self.file_label.setWordWrap(True)
        drop_layout.addWidget(self.file_label, 1)
        self.open_button = QPushButton("Åbn mediefil …")
        drop_layout.addWidget(self.open_button)
        layout.addWidget(self.drop_frame)

        self.info_frame = QFrame()
        self.info_frame.setObjectName("infoFrame")
        info_layout = QVBoxLayout(self.info_frame)
        info_layout.setContentsMargins(12, 7, 12, 7)
        self.info_label = QLabel("Ingen mediefil valgt")
        self.info_label.setObjectName("mediaInfo")
        info_layout.addWidget(self.info_label)
        layout.addWidget(self.info_frame)

        self.options_group = QGroupBox("Whisper-indstillinger")
        self.options_group.setEnabled(False)
        options = QGridLayout(self.options_group)
        options.setHorizontalSpacing(14)
        options.setVerticalSpacing(7)

        options.addWidget(QLabel("Model"), 0, 0)
        self.model_combo = QComboBox()
        self.model_combo.addItems(MODEL_OPTIONS.keys())
        self.model_combo.setCurrentText("Small (anbefalet)")
        options.addWidget(self.model_combo, 1, 0)

        options.addWidget(QLabel("Sprog"), 0, 1)
        self.language_combo = QComboBox()
        self.language_combo.addItems(LANGUAGE_OPTIONS.keys())
        self.language_combo.setCurrentText("Engelsk")
        options.addWidget(self.language_combo, 1, 1)

        options.addWidget(QLabel("Beregning"), 0, 2)
        self.device_combo = QComboBox()
        self.device_combo.addItems(["Automatisk", "CPU", "NVIDIA GPU"])
        options.addWidget(self.device_combo, 1, 2)

        self.strict_filter_checkbox = QCheckBox(
            "Stærkt filter mod støj og opdigtet tekst"
        )
        self.strict_filter_checkbox.setChecked(True)
        self.strict_filter_checkbox.setToolTip(
            "Fjerner afsnit med lav sikkerhed og gør modellen mindre tilbøjelig til "
            "at opfinde tekst i stilhed, musik og støj."
        )
        options.addWidget(self.strict_filter_checkbox, 2, 0, 1, 3)

        self.runtime_label = QLabel()
        self.runtime_label.setObjectName("note")
        self.runtime_label.setWordWrap(True)
        options.addWidget(self.runtime_label, 3, 0, 1, 3)
        layout.addWidget(self.options_group)

        workspace = QSplitter(Qt.Orientation.Horizontal)
        workspace.setChildrenCollapsible(False)

        preview_panel = QWidget()
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(0, 0, 4, 0)
        preview_layout.setSpacing(7)
        preview_label = QLabel("Forhåndsvisning")
        preview_label.setObjectName("previewLabel")
        preview_layout.addWidget(preview_label)

        self.video_canvas = TranscriptionVideoCanvas()
        self.video_sink = QVideoSink(self)
        self.video_sink.videoFrameChanged.connect(self.video_canvas.present_frame)
        self.player.setVideoSink(self.video_sink)
        preview_layout.addWidget(self.video_canvas, 1)

        player_buttons = QHBoxLayout()
        self.play_button = QPushButton("▶  Afspil")
        self.play_button.setEnabled(False)
        self.play_button.setFixedWidth(88)
        player_buttons.addWidget(self.play_button)
        self.play_segment_button = QPushButton("Afspil valgt afsnit")
        self.play_segment_button.setEnabled(False)
        player_buttons.addWidget(self.play_segment_button)
        player_buttons.addStretch(1)
        preview_layout.addLayout(player_buttons)

        self.timeline = TranscriptTimelineSlider()
        self.timeline.setRange(0, 0)
        self.timeline.setEnabled(False)
        self.timeline.setToolTip("Klik eller træk for at flytte afspilningspositionen")
        preview_layout.addWidget(self.timeline)
        self.position_label = QLabel("00:00:00.000 / 00:00:00.000")
        self.position_label.setObjectName("timeLabel")
        self.position_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview_layout.addWidget(self.position_label)
        workspace.addWidget(preview_panel)

        transcript_panel = QWidget()
        transcript_layout = QVBoxLayout(transcript_panel)
        transcript_layout.setContentsMargins(4, 0, 0, 0)
        transcript_layout.setSpacing(7)
        result_header = QHBoxLayout()
        result_label = QLabel("Tekst og tidskoder")
        result_label.setObjectName("previewLabel")
        result_header.addWidget(result_label)
        result_header.addStretch(1)
        self.detected_language_label = QLabel("")
        self.detected_language_label.setObjectName("note")
        result_header.addWidget(self.detected_language_label)
        transcript_layout.addLayout(result_header)

        self.segment_table = QTableWidget(0, 3)
        self.segment_table.setObjectName("transcriptTable")
        self.segment_table.setHorizontalHeaderLabels(["Start", "Slut", "Tekst"])
        self.segment_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self.segment_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents
        )
        self.segment_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self.segment_table.verticalHeader().setVisible(False)
        self.segment_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.segment_table.setAlternatingRowColors(True)
        self.segment_table.setWordWrap(False)
        self.segment_table.setMinimumHeight(210)
        transcript_layout.addWidget(self.segment_table, 1)
        workspace.addWidget(transcript_panel)
        workspace.setStretchFactor(0, 4)
        workspace.setStretchFactor(1, 6)
        workspace.setSizes([420, 620])
        layout.addWidget(workspace, 1)

        action_row = QHBoxLayout()
        self.stage_label = QLabel("Klar")
        self.stage_label.setObjectName("note")
        self.stage_label.setWordWrap(True)
        action_row.addWidget(self.stage_label, 1)

        self.progress = QProgressBar()
        self.progress.setObjectName("transcriptionProgress")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setVisible(False)
        self.progress.setMinimumWidth(200)
        self.progress.setMaximumWidth(260)
        self.progress.setFixedHeight(20)
        self.progress.setStyleSheet(
            """
            QProgressBar#transcriptionProgress {
                min-height: 20px;
                max-height: 20px;
                border: 1px solid #4b5563;
                border-radius: 5px;
                background: #2b303a;
            }
            QProgressBar#transcriptionProgress::chunk {
                border-radius: 4px;
                background: #ff4b4b;
            }
            """
        )
        action_row.addWidget(self.progress)

        self.progress_percent_label = QLabel("0%")
        self.progress_percent_label.setObjectName("timeLabel")
        self.progress_percent_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.progress_percent_label.setFixedWidth(42)
        self.progress_percent_label.setVisible(False)
        action_row.addWidget(self.progress_percent_label)

        self.copy_button = QPushButton("Kopiér tekst")
        self.copy_button.setVisible(False)
        action_row.addWidget(self.copy_button)

        self.export_button = QPushButton("Eksportér …")
        self.export_button.setVisible(False)
        export_menu = QMenu(self.export_button)
        self.export_txt_action = export_menu.addAction("TXT – almindelig tekst")
        self.export_srt_action = export_menu.addAction("SRT – undertekster")
        self.export_vtt_action = export_menu.addAction("VTT – web-undertekster")
        export_menu.addSeparator()
        self.export_to_subtitles_action = export_menu.addAction(
            "SRT og åbn i Undertekster …"
        )
        self.export_button.setMenu(export_menu)
        action_row.addWidget(self.export_button)

        self.cancel_button = QPushButton("Annullér")
        self.cancel_button.setVisible(False)
        action_row.addWidget(self.cancel_button)

        self.transcribe_button = QPushButton("Transskriber …")
        self.transcribe_button.setObjectName("primaryButton")
        self.transcribe_button.setFixedWidth(170)
        self.transcribe_button.setEnabled(False)
        action_row.addWidget(self.transcribe_button)
        layout.addLayout(action_row)

    def _connect_signals(self) -> None:
        self.open_button.clicked.connect(self.choose_media)
        self.play_button.clicked.connect(self.toggle_playback)
        self.play_segment_button.clicked.connect(self.play_selected_segment)
        self.timeline.seekRequested.connect(self.seek_preview)
        self.segment_table.cellClicked.connect(self.seek_to_segment)
        self.segment_table.cellDoubleClicked.connect(self.play_segment_from_row)
        self.transcribe_button.clicked.connect(self.start_transcription)
        self.cancel_button.clicked.connect(self.cancel_transcription)
        self.copy_button.clicked.connect(self.copy_text)
        self.export_txt_action.triggered.connect(lambda: self.export_transcript("TXT"))
        self.export_srt_action.triggered.connect(lambda: self.export_transcript("SRT"))
        self.export_vtt_action.triggered.connect(lambda: self.export_transcript("VTT"))
        self.export_to_subtitles_action.triggered.connect(
            lambda: self.export_transcript("SRT", send_to_subtitles=True)
        )
        self.player.positionChanged.connect(self._on_player_position_changed)
        self.player.durationChanged.connect(self._on_player_duration_changed)
        self.player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.errorOccurred.connect(self._on_media_error)
        self.video_sink.videoFrameChanged.connect(self._on_video_frame_changed)

    def _update_runtime_note(self) -> None:
        if not faster_whisper_available():
            self.runtime_label.setText(
                "Faster-Whisper mangler. Installér requirements-desktop.txt før brug."
            )
            self.runtime_label.setStyleSheet("color: #ff8a8a;")
            return
        self.runtime_label.setText(
            "Automatisk kontrollerer NVIDIA-GPU ved start og bruger ellers CPU. "
            "Modellen hentes og gemmes lokalt ved første brug. Vælg videoens faktiske "
            "sprog; Tiny er primært beregnet til hurtige prøver."
        )
        self.runtime_label.setStyleSheet("color: #aeb4c0;")

    def _prepare_user_playback(self) -> None:
        if self._preview_preroll_pending:
            self._preview_preroll_pending = False
            self.audio_output.setMuted(False)

    @Slot()
    def toggle_playback(self) -> None:
        if not self.input_path:
            return
        self._prepare_user_playback()
        self._selected_playback_end_ms = None
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            return
        if self.duration_ms and self.player.position() >= self.duration_ms - 25:
            self.player.setPosition(0)
        self.player.play()

    @Slot(int)
    def seek_preview(self, position: int) -> None:
        if not self.input_path:
            return
        self._prepare_user_playback()
        self._selected_playback_end_ms = None
        self.player.setPosition(position)

    def _segment_bounds_ms(self, row: int) -> tuple[int, int] | None:
        if row < 0 or row >= self.segment_table.rowCount():
            return None
        start_item = self.segment_table.item(row, 0)
        end_item = self.segment_table.item(row, 1)
        if not start_item or not end_item:
            return None
        try:
            start_ms = round(float(start_item.data(Qt.ItemDataRole.UserRole)) * 1000)
            end_ms = round(float(end_item.data(Qt.ItemDataRole.UserRole)) * 1000)
        except (TypeError, ValueError):
            return None
        return max(0, start_ms), max(start_ms, end_ms)

    def _highlight_segment(self, row: int) -> bool:
        bounds = self._segment_bounds_ms(row)
        if not bounds:
            return False
        start_ms, end_ms = bounds
        self.segment_table.setCurrentCell(row, 2)
        self.segment_table.selectRow(row)
        text_item = self.segment_table.item(row, 2)
        if text_item:
            self.segment_table.scrollToItem(
                text_item, QAbstractItemView.ScrollHint.PositionAtCenter
            )
        self.timeline.set_selection(start_ms, end_ms)
        self.play_segment_button.setEnabled(self.thread is None and end_ms > start_ms)
        return True

    @Slot(int, int)
    def seek_to_segment(self, row: int, _column: int) -> None:
        bounds = self._segment_bounds_ms(row)
        if not bounds:
            return
        self._prepare_user_playback()
        self._selected_playback_end_ms = None
        self._highlight_segment(row)
        self.player.setPosition(bounds[0])
        self.statusMessage.emit(f"Hoppede til tekstafsnit {row + 1}")

    @Slot()
    def play_selected_segment(self) -> None:
        row = self.segment_table.currentRow()
        self._play_segment(row)

    @Slot(int, int)
    def play_segment_from_row(self, row: int, _column: int) -> None:
        self._play_segment(row)

    def _play_segment(self, row: int) -> None:
        bounds = self._segment_bounds_ms(row)
        if not self.input_path or not bounds or bounds[1] <= bounds[0]:
            return
        self._prepare_user_playback()
        self._highlight_segment(row)
        self._selected_playback_end_ms = bounds[1]
        self.player.setPosition(bounds[0])
        self.player.play()
        self.statusMessage.emit(f"Afspiller tekstafsnit {row + 1}")

    @Slot(int)
    def _on_player_position_changed(self, position: int) -> None:
        self.timeline.setValue(position)
        self._update_position_label(position)
        selected_end = self._selected_playback_end_ms
        if selected_end is not None and position >= selected_end:
            self._selected_playback_end_ms = None
            self.player.pause()
            if position != selected_end:
                self.player.setPosition(selected_end)
            return
        self._follow_active_segment(position)

    def _follow_active_segment(self, position: int) -> None:
        if self.segment_table.state() == QAbstractItemView.State.EditingState:
            return
        current_row = self.segment_table.currentRow()
        current_bounds = self._segment_bounds_ms(current_row)
        if current_bounds and current_bounds[0] <= position < current_bounds[1]:
            return
        for row in range(self.segment_table.rowCount()):
            bounds = self._segment_bounds_ms(row)
            if bounds and bounds[0] <= position < bounds[1]:
                self._highlight_segment(row)
                return

    @Slot(int)
    def _on_player_duration_changed(self, duration: int) -> None:
        if duration > 0:
            self.duration_ms = duration
            self.timeline.setRange(0, duration)
            self._update_position_label()

    @Slot(QMediaPlayer.PlaybackState)
    def _on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        self.play_button.setText(
            "⏸  Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "▶  Afspil"
        )

    @Slot(QMediaPlayer.MediaStatus)
    def _on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if (
            self._preview_preroll_pending
            and status
            in (
                QMediaPlayer.MediaStatus.LoadedMedia,
                QMediaPlayer.MediaStatus.BufferingMedia,
                QMediaPlayer.MediaStatus.BufferedMedia,
            )
        ):
            self.player.play()
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._cancel_preview_preroll()
            self.video_canvas.clear_frame(
                "Mediet kan transskriberes, men kunne ikke vises i Qt-afspilleren."
            )

    @Slot(QVideoFrame)
    def _on_video_frame_changed(self, frame: QVideoFrame) -> None:
        if not self._preview_preroll_pending or not frame.isValid():
            return
        self._preview_preroll_pending = False
        self.player.pause()
        self.player.setPosition(0)
        self.audio_output.setMuted(False)
        if self.input_path:
            self.statusMessage.emit(f"Medie klar til afspilning: {self.input_path.name}")

    def _cancel_preview_preroll(self) -> None:
        self._preview_preroll_pending = False
        self.audio_output.setMuted(False)

    def _on_preview_timeout(self, expected_source: Path) -> None:
        if not self._preview_preroll_pending:
            return
        if self._preview_source != expected_source:
            return
        self.player.pause()
        self._cancel_preview_preroll()
        self.video_canvas.clear_frame(
            "Mediet er klar til transskription, men videoens codec kunne ikke forhåndsvises."
        )
        self.statusMessage.emit("Videoens første billede kunne ikke vises")

    @Slot(QMediaPlayer.Error, str)
    def _on_media_error(self, _error: QMediaPlayer.Error, message: str) -> None:
        self._cancel_preview_preroll()
        self.video_canvas.clear_frame(
            "Mediet kan stadig transskriberes, men kunne ikke afspilles i Qt."
        )
        if message:
            self.statusMessage.emit(f"Afspillerfejl: {message}")
        if not self._media_error_shown:
            self._media_error_shown = True
            QMessageBox.warning(
                self,
                "Mediet kan ikke forhåndsvises",
                "Qt-afspilleren kunne ikke afspille filens codec. Faster-Whisper kan "
                "stadig transskribere lydsporet med FFmpeg."
                + (f"\n\n{message}" if message else ""),
            )

    def _update_position_label(self, position: int | None = None) -> None:
        if position is None:
            position = self.player.position()
        self.position_label.setText(
            f"{format_timestamp(position / 1000)} / {format_timestamp(self.duration_ms / 1000)}"
        )

    def pause_preview(self) -> None:
        self.player.pause()
        self._selected_playback_end_ms = None
        if self._preview_preroll_pending:
            self._cancel_preview_preroll()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.thread is not None:
            return
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if any(path.is_file() and path.suffix.lower() in SUPPORTED_MEDIA_FORMATS for path in paths):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_file() and path.suffix.lower() in SUPPORTED_MEDIA_FORMATS:
                self.load_media(path)
                event.acceptProposedAction()
                return

    @Slot()
    def choose_media(self) -> None:
        if self.thread is not None:
            return
        start_folder = self.input_path.parent if self.input_path else Path.home()
        file_name, _ = QFileDialog.getOpenFileName(
            self,
            "Vælg video eller lyd",
            str(start_folder),
            "Mediefiler (*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.mp3 *.wav *.m4a "
            "*.aac *.flac *.ogg *.opus *.wma);;Alle filer (*.*)",
        )
        if file_name:
            self.load_media(Path(file_name))

    def load_media(self, path: Path) -> bool:
        if self.thread is not None:
            return False
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_MEDIA_FORMATS:
            QMessageBox.warning(self, "Format understøttes ikke", f"Kan ikke åbne: {path.name}")
            return False
        self.statusMessage.emit(f"Analyserer lydsporet i {path.name} …")
        try:
            info = probe_transcription_media(path)
        except TranscriptionError as error:
            QMessageBox.critical(self, "Lydsporet kunne ikke læses", str(error))
            self.statusMessage.emit("Medieanalysen mislykkedes")
            return False

        self.player.stop()
        self.input_path = path.resolve()
        self.media_info = info
        self.segments = []
        self.last_export_path = None
        self.duration_ms = max(1, round(info.duration_seconds * 1000))
        self._selected_playback_end_ms = None
        self._media_error_shown = False
        self._preview_source = self.input_path
        self._preview_preroll_pending = path.suffix.lower() in VIDEO_FORMATS
        self.audio_output.setMuted(self._preview_preroll_pending)
        self.video_canvas.clear_frame(
            "Indlæser forhåndsvisning …"
            if self._preview_preroll_pending
            else "Lydfil klar til afspilning"
        )
        self.player.setSource(QUrl.fromLocalFile(str(self.input_path)))
        self.timeline.setRange(0, self.duration_ms)
        self.timeline.setValue(0)
        self.timeline.set_selection(0, 0)
        self.timeline.setEnabled(True)
        self.play_button.setEnabled(True)
        self.play_segment_button.setEnabled(False)
        self._update_position_label(0)
        self.file_label.setText(f"{path.name}\n{path.parent}")
        self.info_label.setText(
            f"{format_duration(info.duration_seconds)} · Lyd: {info.audio_codec.upper()} "
            f"· {format_size(info.size_bytes)}"
        )
        self.segment_table.setRowCount(0)
        self.detected_language_label.clear()
        self.options_group.setEnabled(True)
        self.transcribe_button.setEnabled(True)
        self.copy_button.setVisible(False)
        self.export_button.setVisible(False)
        self.progress.setVisible(False)
        self.progress_percent_label.setVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress_percent_label.setText("0%")
        self.stage_label.setText("Klar til transskription")
        self.statusMessage.emit(f"Klar til transskription: {path.name}")
        if self._preview_preroll_pending:
            expected_source = self.input_path
            QTimer.singleShot(5000, lambda: self._on_preview_timeout(expected_source))
        return True

    @Slot()
    def start_transcription(self) -> None:
        if not self.input_path or not self.media_info or self.thread is not None:
            return
        if not faster_whisper_available():
            QMessageBox.critical(
                self,
                "Faster-Whisper mangler",
                "Installér desktop-afhængighederne igen fra requirements-desktop.txt.",
            )
            return

        self.pause_preview()
        self.segments = []
        self.segment_table.setRowCount(0)
        self.timeline.set_selection(0, 0)
        self.play_segment_button.setEnabled(False)
        self.detected_language_label.clear()
        self.copy_button.setVisible(False)
        self.export_button.setVisible(False)
        self.last_export_path = None

        model_name = MODEL_OPTIONS[self.model_combo.currentText()]
        language = LANGUAGE_OPTIONS[self.language_combo.currentText()]
        self.thread = QThread(self)
        self.worker = TranscriptionWorker(
            self.input_path,
            model_name=model_name,
            language=language,
            device_choice=self.device_combo.currentText(),
            strict_filter=self.strict_filter_checkbox.isChecked(),
            duration_seconds=self.media_info.duration_seconds,
        )
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.phaseChanged.connect(self._on_phase_changed)
        self.worker.progressChanged.connect(self._on_progress_changed)
        self.worker.segmentReady.connect(self._on_segment_ready)
        self.worker.finished.connect(self._on_transcription_finished)
        self.worker.failed.connect(self._on_transcription_failed)
        self.worker.cancelled.connect(self._on_transcription_cancelled)
        self.worker.finished.connect(self.thread.quit)
        self.worker.failed.connect(self.thread.quit)
        self.worker.cancelled.connect(self.thread.quit)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self._on_thread_finished)

        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self.progress_percent_label.setText("…")
        self.progress_percent_label.setVisible(True)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setVisible(True)
        self._set_running(True)
        self.stage_label.setText("Starter Faster-Whisper …")
        self.statusMessage.emit("Starter transskriptionen …")
        self.thread.start()

    def _set_running(self, running: bool) -> None:
        self.open_button.setEnabled(not running)
        self.options_group.setEnabled(not running and self.input_path is not None)
        self.transcribe_button.setEnabled(not running and self.input_path is not None)
        self.segment_table.setEnabled(not running)
        self.play_segment_button.setEnabled(
            not running and self.segment_table.currentRow() >= 0
        )

    @Slot(str)
    def _on_phase_changed(self, message: str) -> None:
        self.stage_label.setText(message)
        self.statusMessage.emit(message)
        if message.startswith("Transskriberer"):
            self.progress.setRange(0, 100)
            self.progress.setValue(0)
            self.progress_percent_label.setText("0%")
        else:
            self.progress.setRange(0, 0)
            self.progress_percent_label.setText("…")

    @Slot(int)
    def _on_progress_changed(self, value: int) -> None:
        if self.progress.maximum() == 0:
            self.progress.setRange(0, 100)
        self.progress.setValue(value)
        self.progress_percent_label.setText(f"{value}%")

    @Slot(object)
    def _on_segment_ready(self, segment: TranscriptSegment) -> None:
        self.segments.append(segment)
        row = self.segment_table.rowCount()
        self.segment_table.insertRow(row)
        start_item = QTableWidgetItem(format_timestamp(segment.start))
        start_item.setData(Qt.ItemDataRole.UserRole, segment.start)
        start_item.setFlags(start_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        end_item = QTableWidgetItem(format_timestamp(segment.end))
        end_item.setData(Qt.ItemDataRole.UserRole, segment.end)
        end_item.setFlags(end_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        text_item = QTableWidgetItem(segment.text)
        self.segment_table.setItem(row, 0, start_item)
        self.segment_table.setItem(row, 1, end_item)
        self.segment_table.setItem(row, 2, text_item)
        self.segment_table.scrollToBottom()

    @Slot(object, str, float, int)
    def _on_transcription_finished(
        self,
        _segments: list[TranscriptSegment],
        language: str,
        probability: float,
        filtered_count: int,
    ) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.progress_percent_label.setText("100%")
        self.cancel_button.setVisible(False)
        has_segments = self.segment_table.rowCount() > 0
        self.copy_button.setVisible(has_segments)
        self.export_button.setVisible(has_segments)
        if has_segments:
            self._highlight_segment(0)
        confidence = f" · {probability * 100:.0f}%" if probability else ""
        self.detected_language_label.setText(f"Registreret sprog: {language}{confidence}")
        filter_note = f" · {filtered_count} usikre frasorteret" if filtered_count else ""
        self.stage_label.setText(
            f"Færdig · {self.segment_table.rowCount()} tekstafsnit{filter_note}"
        )
        self.statusMessage.emit("Transskriptionen er færdig")
        if has_segments:
            message = "Teksten kan nu rettes i tabellen og eksporteres som TXT, SRT eller VTT."
            if filtered_count:
                message += f"\n\n{filtered_count} usikre afsnit blev frasorteret."
        else:
            message = (
                "Der blev ikke fundet nogen tekst med tilstrækkelig sikkerhed. "
                "Kontrollér sproget og lydsporet. Slå kun det stærke filter fra, "
                "hvis tydelig tale også bliver fjernet."
            )
        QMessageBox.information(self, "Transskriptionen er færdig", message)

    @Slot(str)
    def _on_transcription_failed(self, message: str) -> None:
        self.cancel_button.setVisible(False)
        self.progress.setVisible(False)
        self.progress_percent_label.setVisible(False)
        self.stage_label.setText("Transskriptionen mislykkedes")
        self.statusMessage.emit("Transskriptionen mislykkedes")
        QMessageBox.critical(self, "Transskriptionen mislykkedes", message)

    @Slot()
    def _on_transcription_cancelled(self) -> None:
        self.cancel_button.setVisible(False)
        self.progress.setVisible(False)
        self.progress_percent_label.setVisible(False)
        self.stage_label.setText("Transskriptionen blev annulleret")
        self.statusMessage.emit("Transskriptionen blev annulleret")

    @Slot()
    def _on_thread_finished(self) -> None:
        self.thread = None
        self.worker = None
        self._set_running(False)

    @Slot()
    def cancel_transcription(self) -> None:
        if not self.worker:
            return
        self.worker.request_cancel()
        self.cancel_button.setEnabled(False)
        self.stage_label.setText("Annullerer efter det aktuelle tekstafsnit …")
        self.statusMessage.emit("Annullerer transskriptionen …")

    def edited_segments(self) -> list[TranscriptSegment]:
        edited: list[TranscriptSegment] = []
        for row in range(self.segment_table.rowCount()):
            start_item = self.segment_table.item(row, 0)
            end_item = self.segment_table.item(row, 1)
            text_item = self.segment_table.item(row, 2)
            if not start_item or not end_item or not text_item:
                continue
            text = text_item.text().strip()
            if not text:
                continue
            edited.append(
                TranscriptSegment(
                    start=float(start_item.data(Qt.ItemDataRole.UserRole)),
                    end=float(end_item.data(Qt.ItemDataRole.UserRole)),
                    text=text,
                )
            )
        return edited

    @Slot()
    def copy_text(self) -> None:
        segments = self.edited_segments()
        if segments:
            QApplication.clipboard().setText("\n".join(segment.text for segment in segments))
            self.statusMessage.emit("Teksten er kopieret")

    def export_transcript(self, format_name: str, *, send_to_subtitles: bool = False) -> None:
        if not self.input_path:
            return
        segments = self.edited_segments()
        if not segments:
            QMessageBox.warning(self, "Ingen tekst", "Der er ingen tekst at eksportere.")
            return
        extension = f".{format_name.lower()}"
        suggested = self.input_path.with_name(f"{self.input_path.stem}_transskription{extension}")
        output_name, _ = QFileDialog.getSaveFileName(
            self,
            f"Gem {format_name}",
            str(suggested),
            f"{format_name}-fil (*{extension})",
        )
        if not output_name:
            return
        output_path = Path(output_name)
        if output_path.suffix.lower() != extension:
            output_path = output_path.with_suffix(extension)
        try:
            write_transcript(output_path, format_name, segments)
        except TranscriptionError as error:
            QMessageBox.critical(self, "Eksporten mislykkedes", str(error))
            return
        self.last_export_path = output_path
        self.statusMessage.emit(f"Transskriptionen er gemt: {output_path.name}")
        if send_to_subtitles:
            video_path = str(self.input_path.resolve()) if self.input_path.suffix.lower() in VIDEO_FORMATS else ""
            self.sendToSubtitlesRequested.emit(video_path, str(output_path.resolve()))
        else:
            QMessageBox.information(
                self, "Eksporten er færdig", f"Filen er gemt som:\n\n{output_path}"
            )
