from __future__ import annotations

import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QRect, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QImage,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QShortcut,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from desktop_convert import ConversionPage
from desktop_join import JoinPage
from desktop_subtitles import SubtitlePage
from desktop_transcribe import SUPPORTED_MEDIA_FORMATS, TranscriptionPage
from subtitle_engine import SUPPORTED_SUBTITLE_FORMATS
from video_engine import VideoProcessingError, get_duration, trim_video


SUPPORTED_FORMATS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def format_time(milliseconds: int, *, show_milliseconds: bool = True) -> str:
    milliseconds = max(0, int(milliseconds))
    total_seconds, millis = divmod(milliseconds, 1000)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    value = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{value}.{millis:03d}" if show_milliseconds else value


class TimelineSlider(QSlider):
    """A seek slider that also paints the selected clip range."""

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
        painter.drawRoundedRect(start_x, groove.center().y() - 3, max(2, end_x - start_x), 6, 3, 3)


class VideoCanvas(QWidget):
    """Paint decoded video frames directly instead of using a native video overlay."""

    framePresented = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image = QImage()
        self._message = "Åbn eller slip en video for at se den her"
        self.setObjectName("videoCanvas")
        self.setMinimumHeight(360)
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
        self.framePresented.emit()

    def clear_frame(self, message: str = "") -> None:
        self._image = QImage()
        self._message = message
        self.update()

    @property
    def has_frame(self) -> bool:
        return not self._image.isNull()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#050608"))

        if self._image.isNull():
            painter.setPen(QColor("#89909d"))
            painter.drawText(
                self.rect().adjusted(24, 24, -24, -24),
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


class TrimWorker(QObject):
    finished = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        input_path: Path,
        output_path: Path,
        start_seconds: float,
        end_seconds: float,
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.output_path = output_path
        self.start_seconds = start_seconds
        self.end_seconds = end_seconds

    @Slot()
    def run(self) -> None:
        try:
            trim_video(
                self.input_path,
                self.output_path,
                start_seconds=self.start_seconds,
                end_seconds=self.end_seconds,
            )
        except VideoProcessingError as error:
            self.failed.emit(str(error))
        except Exception as error:  # Defensive boundary for the background thread.
            self.failed.emit(f"Uventet fejl: {error}")
        else:
            self.finished.emit(str(self.output_path))


class VideoEditorWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.input_path: Path | None = None
        self.output_path: Path | None = None
        self.duration_ms = 0
        self.clip_start_ms = 0
        self.clip_end_ms = 0
        self._thread: QThread | None = None
        self._worker: TrimWorker | None = None
        self._preview_preroll_pending = False
        self._preview_source: Path | None = None

        self.setWindowTitle("Video-værksted")
        self.setMinimumSize(940, 720)
        self.resize(1100, 820)
        self.setAcceptDrops(True)

        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.8)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)

        self._build_ui()
        self._connect_signals()
        self._install_shortcuts()
        self._check_requirements()

    def _build_ui(self) -> None:
        self.tabs = QTabWidget(self)
        self.tabs.setObjectName("mainTabs")
        self.setCentralWidget(self.tabs)

        self.clip_page = QWidget(self)
        self.tabs.addTab(self.clip_page, "✂  Klip")
        layout = QVBoxLayout(self.clip_page)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        title = QLabel("✂  Klip video")
        title.setObjectName("title")
        layout.addWidget(title)

        subtitle = QLabel(
            "Træk en video ind fra Stifinder, markér start og slut på tidslinjen, "
            "og gem klippet uden genkodning. Understøtter MP4, MOV, MKV, WebM, AVI og M4V."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.drop_frame = QFrame()
        self.drop_frame.setObjectName("dropFrame")
        drop_layout = QHBoxLayout(self.drop_frame)
        drop_layout.setContentsMargins(12, 6, 12, 6)

        self.file_label = QLabel("Slip en videofil her, eller vælg den fra computeren")
        self.file_label.setWordWrap(True)
        drop_layout.addWidget(self.file_label, 1)

        self.open_button = QPushButton("Åbn video …")
        self.open_button.setObjectName("secondaryButton")
        drop_layout.addWidget(self.open_button)
        layout.addWidget(self.drop_frame)

        preview_label = QLabel("Forhåndsvisning")
        preview_label.setObjectName("previewLabel")
        layout.addWidget(preview_label)

        self.video_canvas = VideoCanvas()
        self.video_sink = QVideoSink(self)
        self.video_sink.videoFrameChanged.connect(self.video_canvas.present_frame)
        self.player.setVideoSink(self.video_sink)
        layout.addWidget(self.video_canvas, 1)

        transport = QHBoxLayout()
        self.play_button = QPushButton("▶  Afspil")
        self.play_button.setObjectName("secondaryButton")
        self.play_button.setEnabled(False)
        self.play_button.setFixedWidth(82)
        transport.addWidget(self.play_button)

        self.timeline = TimelineSlider()
        self.timeline.setRange(0, 0)
        self.timeline.setEnabled(False)
        self.timeline.setToolTip("Klik eller træk med musen for at flytte afspilningspositionen")
        transport.addWidget(self.timeline, 1)

        self.position_label = QLabel("00:00:00.000 / 00:00:00.000")
        self.position_label.setObjectName("timeLabel")
        self.position_label.setFixedWidth(205)
        self.position_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        transport.addWidget(self.position_label)

        self.open_folder_button = QPushButton("Åbn outputmappe")
        self.open_folder_button.setObjectName("linkButton")
        self.open_folder_button.setVisible(False)
        transport.addWidget(self.open_folder_button)
        layout.addLayout(transport)

        marker_row = QHBoxLayout()
        marker_row.setSpacing(8)

        self.start_label = QLabel("START\n00:00:00.000")
        self.start_label.setObjectName("markerLabel")
        self.start_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.start_label.setFixedWidth(112)
        marker_row.addWidget(self.start_label)

        self.mark_start_button = QPushButton("Start her  [I]")
        self.mark_start_button.setObjectName("markerButton")
        self.mark_start_button.setEnabled(False)
        self.mark_start_button.setFixedWidth(118)
        marker_row.addWidget(self.mark_start_button)

        self.selection_label = QLabel("Intet klip valgt")
        self.selection_label.setObjectName("selectionLabel")
        self.selection_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        marker_row.addWidget(self.selection_label, 1)

        self.mark_end_button = QPushButton("Slut her  [O]")
        self.mark_end_button.setObjectName("markerButton")
        self.mark_end_button.setEnabled(False)
        self.mark_end_button.setFixedWidth(118)
        marker_row.addWidget(self.mark_end_button)

        self.end_label = QLabel("SLUT\n00:00:00.000")
        self.end_label.setObjectName("markerLabel")
        self.end_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.end_label.setFixedWidth(112)
        marker_row.addWidget(self.end_label)

        self.reset_markers_button = QPushButton("Nulstil")
        self.reset_markers_button.setObjectName("secondaryButton")
        self.reset_markers_button.setEnabled(False)
        self.reset_markers_button.setFixedWidth(82)
        marker_row.addWidget(self.reset_markers_button)
        layout.addLayout(marker_row)

        note = QLabel(
            "Samme kvalitet: Klipningen kopierer video- og lydstreams uden genkodning. "
            "Startpunktet kan derfor flytte sig en smule til nærmeste keyframe."
        )
        note.setObjectName("note")
        note.setWordWrap(True)

        action_row = QHBoxLayout()
        action_row.addWidget(note, 1)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setTextVisible(False)
        self.progress.setMaximumWidth(180)
        action_row.addWidget(self.progress)

        self.clip_result_button = QPushButton("Brug resultat i …")
        self.clip_result_button.setObjectName("secondaryButton")
        clip_result_menu = QMenu(self.clip_result_button)
        self.clip_send_to_convert_action = clip_result_menu.addAction("🔄 Konvertér")
        self.clip_send_to_join_action = clip_result_menu.addAction("🔗 Saml")
        self.clip_send_to_transcribe_action = clip_result_menu.addAction("📝 Transskription")
        self.clip_send_to_subtitles_action = clip_result_menu.addAction("💬 Undertekster")
        self.clip_result_button.setMenu(clip_result_menu)
        self.clip_result_button.setVisible(False)
        self.clip_result_button.setFixedWidth(150)
        action_row.addWidget(self.clip_result_button)

        self.trim_button = QPushButton("Gem klip …")
        self.trim_button.setObjectName("primaryButton")
        self.trim_button.setEnabled(False)
        self.trim_button.setFixedWidth(170)
        action_row.addWidget(self.trim_button)
        layout.addLayout(action_row)

        self.convert_page = ConversionPage()
        self.tabs.addTab(self.convert_page, "🔄  Konvertér")

        self.join_page = JoinPage()
        self.tabs.addTab(self.join_page, "🔗  Saml")

        self.transcription_page = TranscriptionPage()
        self.tabs.addTab(self.transcription_page, "📝  Transskription")

        self.subtitle_page = SubtitlePage()
        self.tabs.addTab(self.subtitle_page, "💬  Undertekster")

        self.statusBar().showMessage("Klar")
        self.setStyleSheet(
            """
            QMainWindow, QWidget { background: #101217; color: #f3f4f6; font-size: 14px; }
            QTabWidget#mainTabs::pane { border: 0; }
            QTabBar::tab {
                min-width: 120px; padding: 9px 18px; margin-right: 2px;
                border: 0; border-bottom: 2px solid transparent;
                background: #171a21; color: #aeb4c0; font-weight: 600;
            }
            QTabBar::tab:selected { color: #ffffff; border-bottom-color: #ff4b4b; }
            QTabBar::tab:hover:!selected { color: #ffffff; background: #1d2129; }
            QLabel#title { font-size: 24px; font-weight: 700; }
            QLabel#pageTitle { font-size: 24px; font-weight: 700; }
            QLabel#subtitle, QLabel#note { color: #aeb4c0; }
            QLabel#note { font-size: 11px; }
            QFrame#dropFrame {
                border: 2px dashed #4b5563; border-radius: 10px; background: #171a21;
            }
            QFrame#infoFrame {
                border: 1px solid #303642; border-radius: 8px; background: #171a21;
            }
            QLabel#mediaInfo { font-family: Consolas; color: #d7dbe2; }
            QGroupBox {
                margin-top: 10px; padding: 14px 12px 10px 12px;
                border: 1px solid #303642; border-radius: 8px; font-weight: 600;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 5px; }
            QComboBox {
                min-height: 30px; padding: 2px 8px; border: 1px solid #424957;
                border-radius: 6px; background: #232832;
            }
            QComboBox QAbstractItemView {
                color: #f3f4f6; background: #232832; selection-background-color: #ff4b4b;
            }
            QListWidget#clipList {
                border: 1px solid #303642; border-radius: 8px; background: #15181f;
                padding: 4px; outline: 0;
            }
            QListWidget#clipList::item {
                min-height: 43px; padding: 7px 9px; margin: 2px;
                border-radius: 6px; background: #1b1f27;
            }
            QListWidget#clipList::item:selected { background: #343a46; color: #ffffff; }
            QTableWidget#transcriptTable {
                border: 1px solid #303642; border-radius: 8px; background: #15181f;
                alternate-background-color: #1a1e26; gridline-color: #303642;
                selection-background-color: #343a46;
            }
            QTableWidget#transcriptTable QHeaderView::section {
                padding: 6px; border: 0; border-bottom: 1px solid #424957;
                background: #232832; color: #f3f4f6; font-weight: 600;
            }
            QMenu { border: 1px solid #424957; background: #232832; color: #f3f4f6; }
            QMenu::item { padding: 7px 24px 7px 10px; }
            QMenu::item:selected { background: #ff4b4b; color: #ffffff; }
            QCheckBox { spacing: 7px; }
            QLabel#previewLabel { font-size: 14px; font-weight: 600; }
            QWidget#videoCanvas { border: 1px solid #303642; }
            QPushButton {
                min-height: 30px; padding: 3px 10px; border-radius: 6px;
                border: 1px solid #424957; background: #232832; color: #f3f4f6;
            }
            QPushButton:hover:!disabled { border-color: #ff4b4b; color: #ffffff; }
            QPushButton:disabled { color: #6b7280; background: #181b22; }
            QPushButton#primaryButton {
                min-height: 34px; font-weight: 700; background: #ff4b4b; border-color: #ff4b4b;
            }
            QPushButton#primaryButton:hover:!disabled { background: #ff6262; }
            QPushButton#markerButton { font-size: 13px; font-weight: 600; }
            QPushButton#linkButton { border: 0; background: transparent; color: #70a7ff; }
            QLabel#markerLabel {
                padding: 4px; border-radius: 6px; background: #1b1f27;
                font-family: Consolas; font-size: 12px;
            }
            QLabel#selectionLabel { color: #ff8a8a; font-size: 12px; font-weight: 600; }
            QLabel#timeLabel { font-family: Consolas; font-size: 12px; color: #c7cbd3; }
            QSlider::groove:horizontal { height: 6px; background: #3b414d; border-radius: 3px; }
            QSlider::handle:horizontal {
                width: 18px; margin: -6px 0; border-radius: 9px; background: #f3f4f6;
            }
            QProgressBar { min-height: 8px; max-height: 8px; border: 0; background: #2b303a; }
            QProgressBar::chunk { background: #ff4b4b; }
            """
        )

    def _connect_signals(self) -> None:
        self.open_button.clicked.connect(self.choose_video)
        self.play_button.clicked.connect(self.toggle_playback)
        self.timeline.seekRequested.connect(self.player.setPosition)
        self.mark_start_button.clicked.connect(self.mark_start)
        self.mark_end_button.clicked.connect(self.mark_end)
        self.reset_markers_button.clicked.connect(self.reset_markers)
        self.trim_button.clicked.connect(self.choose_output_and_trim)
        self.open_folder_button.clicked.connect(self.open_output_folder)
        self.clip_send_to_convert_action.triggered.connect(self.send_clip_output_to_convert)
        self.clip_send_to_join_action.triggered.connect(self.add_clip_output_to_join)
        self.clip_send_to_transcribe_action.triggered.connect(
            self.send_clip_output_to_transcription
        )
        self.clip_send_to_subtitles_action.triggered.connect(
            self.send_clip_output_to_subtitles
        )
        self.convert_page.statusMessage.connect(self.statusBar().showMessage)
        self.convert_page.sendToClipRequested.connect(self.load_output_in_clip)
        self.convert_page.sendToJoinRequested.connect(self.add_output_to_join)
        self.convert_page.sendToTranscribeRequested.connect(
            self.load_output_in_transcription
        )
        self.convert_page.sendToSubtitlesRequested.connect(self.load_output_in_subtitles)
        self.join_page.statusMessage.connect(self.statusBar().showMessage)
        self.join_page.sendToClipRequested.connect(self.load_output_in_clip)
        self.join_page.sendToConvertRequested.connect(self.load_output_in_convert)
        self.join_page.sendToTranscribeRequested.connect(
            self.load_output_in_transcription
        )
        self.join_page.sendToSubtitlesRequested.connect(self.load_output_in_subtitles)
        self.transcription_page.statusMessage.connect(self.statusBar().showMessage)
        self.transcription_page.sendToSubtitlesRequested.connect(
            self.load_transcription_in_subtitles
        )
        self.subtitle_page.statusMessage.connect(self.statusBar().showMessage)
        self.subtitle_page.sendToClipRequested.connect(self.load_output_in_clip)
        self.subtitle_page.sendToConvertRequested.connect(self.load_output_in_convert)
        self.subtitle_page.sendToJoinRequested.connect(self.add_output_to_join)
        self.subtitle_page.sendToTranscribeRequested.connect(
            self.load_output_in_transcription
        )
        self.tabs.currentChanged.connect(self.on_tab_changed)

        self.player.positionChanged.connect(self.on_position_changed)
        self.player.durationChanged.connect(self.on_player_duration_changed)
        self.player.playbackStateChanged.connect(self.on_playback_state_changed)
        self.player.mediaStatusChanged.connect(self.on_media_status_changed)
        self.player.errorOccurred.connect(self.on_media_error)
        self.video_sink.videoFrameChanged.connect(self.on_video_frame_changed)

    def _install_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+O"), self, activated=self.choose_video_for_active_tab)
        QShortcut(QKeySequence("Space"), self, activated=self.toggle_playback)
        QShortcut(QKeySequence("I"), self, activated=self.mark_start)
        QShortcut(QKeySequence("O"), self, activated=self.mark_end)

    def _check_requirements(self) -> None:
        missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
        if missing:
            self._set_controls_enabled(False)
            self.convert_page.setEnabled(False)
            self.join_page.setEnabled(False)
            self.transcription_page.setEnabled(False)
            self.subtitle_page.setEnabled(False)
            QMessageBox.critical(
                self,
                "FFmpeg mangler",
                "FFmpeg og FFprobe blev ikke fundet i PATH. Luk appen, kontrollér "
                "installationen i en ny PowerShell, og start derefter appen igen.",
            )

    def _set_controls_enabled(self, enabled: bool) -> None:
        has_video = enabled and self.input_path is not None
        self.open_button.setEnabled(enabled and self._thread is None)
        self.play_button.setEnabled(has_video and self._thread is None)
        self.timeline.setEnabled(has_video and self._thread is None)
        self.mark_start_button.setEnabled(has_video and self._thread is None)
        self.mark_end_button.setEnabled(has_video and self._thread is None)
        self.reset_markers_button.setEnabled(has_video and self._thread is None)
        self.trim_button.setEnabled(has_video and self._thread is None)

    @Slot()
    def choose_video_for_active_tab(self) -> None:
        if self.tabs.currentWidget() is self.subtitle_page:
            self.subtitle_page.choose_video()
        elif self.tabs.currentWidget() is self.transcription_page:
            self.transcription_page.choose_media()
        elif self.tabs.currentWidget() is self.join_page:
            self.join_page.choose_videos()
        elif self.tabs.currentWidget() is self.convert_page:
            self.convert_page.choose_video()
        else:
            self.choose_video()

    @Slot()
    def choose_video(self) -> None:
        if self._thread is not None:
            return
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Vælg video",
            str(self.input_path.parent if self.input_path else Path.home()),
            "Videofiler (*.mp4 *.mov *.mkv *.webm *.avi *.m4v);;Alle filer (*.*)",
        )
        if file_path:
            self.load_video(Path(file_path))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if self.tabs.currentWidget() is self.subtitle_page:
            accepted_formats = SUPPORTED_FORMATS | SUPPORTED_SUBTITLE_FORMATS
        elif self.tabs.currentWidget() is self.transcription_page:
            accepted_formats = SUPPORTED_MEDIA_FORMATS
        else:
            accepted_formats = SUPPORTED_FORMATS
        if any(path.is_file() and path.suffix.lower() in accepted_formats for path in paths):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [
            Path(url.toLocalFile())
            for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        if self.tabs.currentWidget() is self.subtitle_page:
            accepted_formats = SUPPORTED_FORMATS | SUPPORTED_SUBTITLE_FORMATS
        elif self.tabs.currentWidget() is self.transcription_page:
            accepted_formats = SUPPORTED_MEDIA_FORMATS
        else:
            accepted_formats = SUPPORTED_FORMATS
        supported = [
            path
            for path in paths
            if path.is_file() and path.suffix.lower() in accepted_formats
        ]
        if not supported:
            return
        if self.tabs.currentWidget() is self.subtitle_page:
            self.subtitle_page.load_paths(supported)
        elif self.tabs.currentWidget() is self.transcription_page:
            self.transcription_page.load_media(supported[0])
        elif self.tabs.currentWidget() is self.join_page:
            self.join_page.add_videos(supported)
        elif self.tabs.currentWidget() is self.convert_page:
            self.convert_page.load_video(supported[0])
        else:
            self.load_video(supported[0])
        event.acceptProposedAction()

    @Slot(int)
    def on_tab_changed(self, index: int) -> None:
        if self.tabs.widget(index) is not self.clip_page:
            self.player.pause()
        if self.tabs.widget(index) is not self.transcription_page:
            self.transcription_page.pause_preview()
        if self.tabs.widget(index) is not self.subtitle_page:
            self.subtitle_page.pause_preview()
        if (
            self.tabs.widget(index) is self.convert_page
            and self.convert_page.input_path is None
            and self.input_path is not None
        ):
            self.convert_page.load_video(self.input_path)
        if (
            self.tabs.widget(index) is self.transcription_page
            and self.transcription_page.input_path is None
            and self.input_path is not None
        ):
            self.transcription_page.load_media(self.input_path)
        if (
            self.tabs.widget(index) is self.subtitle_page
            and self.subtitle_page.video_path is None
            and self.input_path is not None
        ):
            self.subtitle_page.load_video(self.input_path)

    def load_video(self, path: Path) -> None:
        if path.suffix.lower() not in SUPPORTED_FORMATS:
            QMessageBox.warning(self, "Format understøttes ikke", f"Kan ikke åbne: {path.name}")
            return

        try:
            duration_seconds = get_duration(path)
        except VideoProcessingError as error:
            QMessageBox.critical(self, "Videoen kunne ikke læses", str(error))
            return

        self.player.stop()
        self.input_path = path
        self.output_path = None
        self.duration_ms = max(1, round(duration_seconds * 1000))
        self.clip_start_ms = 0
        self.clip_end_ms = self.duration_ms

        self._preview_preroll_pending = True
        self._preview_source = path.resolve()
        self.video_canvas.clear_frame("Indlæser forhåndsvisning …")
        self.audio_output.setMuted(True)
        self.player.setSource(QUrl.fromLocalFile(str(path.resolve())))
        self.timeline.setRange(0, self.duration_ms)
        self.timeline.setValue(0)
        self.timeline.set_selection(self.clip_start_ms, self.clip_end_ms)
        self.file_label.setText(f"{path.name}\n{path.parent}")
        self.open_folder_button.setVisible(False)
        self.clip_result_button.setVisible(False)
        self._update_time_labels(0)
        self._set_controls_enabled(True)
        self.statusBar().showMessage(f"Forhåndsvisning indlæses: {path.name}")
        QTimer.singleShot(5000, self._on_preview_timeout)

    @Slot()
    def toggle_playback(self) -> None:
        if self.tabs.currentWidget() is self.subtitle_page:
            self.subtitle_page.toggle_playback()
            return
        if self.tabs.currentWidget() is self.transcription_page:
            self.transcription_page.toggle_playback()
            return
        if (
            self.tabs.currentWidget() is not self.clip_page
            or not self.input_path
            or self._thread is not None
        ):
            return
        if self._preview_preroll_pending:
            self._preview_preroll_pending = False
            self.audio_output.setMuted(False)
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if self.player.position() >= self.clip_end_ms:
                self.player.setPosition(self.clip_start_ms)
            self.player.play()

    @Slot(int)
    def on_position_changed(self, position: int) -> None:
        self.timeline.setValue(position)
        self._update_time_labels(position)

    @Slot(int)
    def on_player_duration_changed(self, duration: int) -> None:
        if duration > 0 and self.duration_ms <= 1:
            self.duration_ms = duration
            self.clip_end_ms = duration
            self.timeline.setRange(0, duration)
            self._update_selection()

    @Slot(QMediaPlayer.PlaybackState)
    def on_playback_state_changed(self, state: QMediaPlayer.PlaybackState) -> None:
        self.play_button.setText(
            "⏸  Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "▶  Afspil"
        )

    @Slot(QMediaPlayer.MediaStatus)
    def on_media_status_changed(self, status: QMediaPlayer.MediaStatus) -> None:
        if (
            self._preview_preroll_pending
            and status
            in (
                QMediaPlayer.MediaStatus.LoadedMedia,
                QMediaPlayer.MediaStatus.BufferingMedia,
                QMediaPlayer.MediaStatus.BufferedMedia,
            )
        ):
            # Qt paints its first frame only after decoding has started. Play muted
            # until the first valid frame arrives, then pause it for the preview.
            self.player.play()
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._cancel_preview_preroll()

    @Slot(QVideoFrame)
    def on_video_frame_changed(self, frame: QVideoFrame) -> None:
        if not self._preview_preroll_pending or not frame.isValid():
            return
        self._preview_preroll_pending = False
        self.player.pause()
        self.player.setPosition(0)
        self.audio_output.setMuted(False)
        if self.input_path:
            self.statusBar().showMessage(
                f"Video klar til afspilning: {self.input_path.name}", 5000
            )

    def _cancel_preview_preroll(self) -> None:
        self._preview_preroll_pending = False
        self.audio_output.setMuted(False)

    @Slot()
    def _on_preview_timeout(self) -> None:
        if not self._preview_preroll_pending:
            return
        if not self.input_path or self.input_path.resolve() != self._preview_source:
            return
        self.player.pause()
        self._cancel_preview_preroll()
        self.statusBar().showMessage(
            "Qt kunne ikke vise første videoframe. Prøv Afspil, eller kontrollér videoens codec."
        )
        self.video_canvas.clear_frame(
            "Videoens oplysninger kunne læses, men codec'et kunne ikke forhåndsvises."
        )

    @Slot(QMediaPlayer.Error, str)
    def on_media_error(self, _error: QMediaPlayer.Error, message: str) -> None:
        self._cancel_preview_preroll()
        if message:
            self.statusBar().showMessage(f"Afspillerfejl: {message}")
            self.video_canvas.clear_frame("Videoen kunne ikke forhåndsvises i Qt-afspilleren.")
            QMessageBox.warning(
                self,
                "Videoen kan ikke forhåndsvises",
                f"Qt-afspilleren kunne ikke vise videoen:\n\n{message}\n\n"
                "Filen kan muligvis stadig behandles med FFmpeg.",
            )

    @Slot()
    def mark_start(self) -> None:
        if (
            self.tabs.currentWidget() is not self.clip_page
            or not self.input_path
            or self._thread is not None
        ):
            return
        position = self.player.position()
        if position >= self.clip_end_ms:
            QMessageBox.warning(self, "Ugyldigt startpunkt", "Startpunktet skal ligge før slutpunktet.")
            return
        self.clip_start_ms = position
        self._update_selection()

    @Slot()
    def mark_end(self) -> None:
        if (
            self.tabs.currentWidget() is not self.clip_page
            or not self.input_path
            or self._thread is not None
        ):
            return
        position = self.player.position()
        if position <= self.clip_start_ms:
            QMessageBox.warning(self, "Ugyldigt slutpunkt", "Slutpunktet skal ligge efter startpunktet.")
            return
        self.clip_end_ms = position
        self._update_selection()

    @Slot()
    def reset_markers(self) -> None:
        if not self.input_path or self._thread is not None:
            return
        self.clip_start_ms = 0
        self.clip_end_ms = self.duration_ms
        self._update_selection()

    def _update_time_labels(self, position: int | None = None) -> None:
        if position is None:
            position = self.player.position()
        self.position_label.setText(
            f"{format_time(position)} / {format_time(self.duration_ms)}"
        )
        self.start_label.setText(f"START\n{format_time(self.clip_start_ms)}")
        self.end_label.setText(f"SLUT\n{format_time(self.clip_end_ms)}")
        selected = max(0, self.clip_end_ms - self.clip_start_ms)
        self.selection_label.setText(f"Valgt klip: {format_time(selected)}")

    def _update_selection(self) -> None:
        self.timeline.set_selection(self.clip_start_ms, self.clip_end_ms)
        self._update_time_labels()

    @Slot()
    def choose_output_and_trim(self) -> None:
        if not self.input_path or self._thread is not None:
            return
        if self.clip_end_ms <= self.clip_start_ms:
            QMessageBox.warning(self, "Ugyldigt klip", "Markér først et gyldigt start- og slutpunkt.")
            return

        source_suffix = self.input_path.suffix.lower()
        suggested = self.input_path.with_name(
            f"{self.input_path.stem}_klip{self.input_path.suffix}"
        )
        output_name, _ = QFileDialog.getSaveFileName(
            self,
            "Gem klippet video",
            str(suggested),
            f"Samme format (*{source_suffix})",
        )
        if not output_name:
            return

        output_path = Path(output_name)
        if output_path.suffix.lower() != source_suffix:
            output_path = output_path.with_suffix(source_suffix)
        if output_path.resolve() == self.input_path.resolve():
            QMessageBox.warning(self, "Vælg et andet filnavn", "Inputfilen må ikke overskrives.")
            return

        self.player.pause()
        self.output_path = output_path
        self.clip_result_button.setVisible(False)
        self._start_trim_worker(output_path)

    def _start_trim_worker(self, output_path: Path) -> None:
        assert self.input_path is not None
        self._thread = QThread(self)
        self._worker = TrimWorker(
            self.input_path,
            output_path,
            self.clip_start_ms / 1000,
            self.clip_end_ms / 1000,
        )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.finished.connect(self._on_trim_finished)
        self._worker.failed.connect(self._on_trim_failed)
        self._worker.finished.connect(self._thread.quit)
        self._worker.failed.connect(self._thread.quit)
        self._thread.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._on_thread_finished)

        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self._set_controls_enabled(False)
        self.statusBar().showMessage("Klipningen kører …")
        self._thread.start()

    @Slot(str)
    def _on_trim_finished(self, output_path: str) -> None:
        self.output_path = Path(output_path)
        self.open_folder_button.setVisible(True)
        self.clip_result_button.setVisible(True)
        self.statusBar().showMessage(f"Klippet er gemt: {self.output_path}")
        QMessageBox.information(
            self,
            "Klippet er klar",
            f"Videoen er gemt uden genkodning:\n\n{self.output_path}",
        )

    @Slot(str)
    def _on_trim_failed(self, message: str) -> None:
        self.statusBar().showMessage("Klipningen mislykkedes")
        QMessageBox.critical(self, "Videoen kunne ikke klippes", message)

    @Slot()
    def _on_thread_finished(self) -> None:
        self.progress.setVisible(False)
        self._thread = None
        self._worker = None
        self._set_controls_enabled(True)

    @Slot()
    def send_clip_output_to_convert(self) -> None:
        if not self.output_path or not self.output_path.exists():
            return
        self.load_output_in_convert(str(self.output_path.resolve()))

    @Slot()
    def add_clip_output_to_join(self) -> None:
        if self.output_path and self.output_path.exists():
            self.add_output_to_join(str(self.output_path.resolve()))

    @Slot()
    def send_clip_output_to_transcription(self) -> None:
        if self.output_path and self.output_path.exists():
            self.load_output_in_transcription(str(self.output_path.resolve()))

    @Slot()
    def send_clip_output_to_subtitles(self) -> None:
        if self.output_path and self.output_path.exists():
            self.load_output_in_subtitles(str(self.output_path.resolve()))

    @Slot(str)
    def load_output_in_convert(self, output_path: str) -> None:
        if self.convert_page.process is not None:
            QMessageBox.information(
                self,
                "Konvertering kører",
                "Vent til den igangværende konvertering er afsluttet eller annulleret.",
            )
            return

        path = Path(output_path)
        self.convert_page.load_video(path)
        if self.convert_page.input_path == path.resolve():
            self.tabs.setCurrentWidget(self.convert_page)

    @Slot(str)
    def load_output_in_clip(self, output_path: str) -> None:
        if self._thread is not None:
            QMessageBox.information(
                self,
                "Klipning kører",
                "Vent til den igangværende klipning er afsluttet.",
            )
            return

        path = Path(output_path)
        self.load_video(path)
        if self.input_path == path.resolve():
            self.tabs.setCurrentWidget(self.clip_page)

    @Slot(str)
    def add_output_to_join(self, output_path: str) -> None:
        if self.join_page.process is not None:
            QMessageBox.information(
                self,
                "Samling kører",
                "Vent til den igangværende samling er afsluttet eller annulleret.",
            )
            return

        if self.join_page.add_videos([Path(output_path)]):
            self.tabs.setCurrentWidget(self.join_page)

    @Slot(str)
    def load_output_in_transcription(self, output_path: str) -> None:
        if self.transcription_page.thread is not None:
            QMessageBox.information(
                self,
                "Transskription kører",
                "Vent til transskriptionen er afsluttet eller annulleret.",
            )
            return
        if self.transcription_page.load_media(Path(output_path)):
            self.tabs.setCurrentWidget(self.transcription_page)

    @Slot(str)
    def load_output_in_subtitles(self, output_path: str) -> None:
        if self.subtitle_page.process is not None:
            QMessageBox.information(
                self,
                "Undertekstjob kører",
                "Vent til videoen er gemt eller handlingen er annulleret.",
            )
            return
        if self.subtitle_page.load_video(Path(output_path)):
            self.tabs.setCurrentWidget(self.subtitle_page)

    @Slot(str, str)
    def load_transcription_in_subtitles(
        self, video_path: str, subtitle_path: str
    ) -> None:
        if self.subtitle_page.process is not None:
            QMessageBox.information(
                self,
                "Undertekstjob kører",
                "Vent til videoen er gemt eller handlingen er annulleret.",
            )
            return
        video_loaded = True
        if video_path:
            video_loaded = self.subtitle_page.load_video(Path(video_path))
        subtitle_loaded = self.subtitle_page.load_subtitle(Path(subtitle_path))
        if video_loaded and subtitle_loaded:
            self.tabs.setCurrentWidget(self.subtitle_page)

    @Slot()
    def open_output_folder(self) -> None:
        if self.output_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output_path.parent.resolve())))


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Video-værksted")
    app.setOrganizationName("Lokalt")
    window = VideoEditorWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
