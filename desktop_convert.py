from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from conversion_engine import (
    CONTAINER_CODECS,
    CONTAINER_EXTENSIONS,
    RESOLUTION_HEIGHTS,
    ConversionError,
    MediaInfo,
    build_conversion_command,
    probe_media,
)


SUPPORTED_FORMATS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def format_duration(seconds: float) -> str:
    total_seconds = max(0, round(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def format_size(size_bytes: int) -> str:
    size_mb = size_bytes / (1024 * 1024)
    return f"{size_mb / 1024:.2f} GB" if size_mb >= 1024 else f"{size_mb:.1f} MB"


class ConversionPage(QWidget):
    statusMessage = Signal(str)
    sendToClipRequested = Signal(str)
    sendToJoinRequested = Signal(str)
    sendToTranscribeRequested = Signal(str)
    sendToSubtitlesRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.input_path: Path | None = None
        self.output_path: Path | None = None
        self.media_info: MediaInfo | None = None
        self.process: QProcess | None = None
        self._progress_buffer = ""
        self._error_buffer = ""
        self._cancel_requested = False
        self.setAcceptDrops(True)
        self._build_ui()
        self._connect_signals()
        self._update_codecs()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)

        title = QLabel("🔄 Konvertér format")
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "Vælg format, codec, opløsning og kvalitet. FFmpeg gemmer resultatet som en ny fil."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.drop_frame = QFrame()
        self.drop_frame.setObjectName("dropFrame")
        drop_layout = QHBoxLayout(self.drop_frame)
        drop_layout.setContentsMargins(12, 8, 12, 8)
        self.file_label = QLabel("Slip en video her, eller vælg den fra computeren")
        self.file_label.setWordWrap(True)
        drop_layout.addWidget(self.file_label, 1)
        self.open_button = QPushButton("Åbn video …")
        drop_layout.addWidget(self.open_button)
        layout.addWidget(self.drop_frame)

        self.info_frame = QFrame()
        self.info_frame.setObjectName("infoFrame")
        info_layout = QVBoxLayout(self.info_frame)
        info_layout.setContentsMargins(14, 10, 14, 10)
        self.info_label = QLabel("Ingen video valgt")
        self.info_label.setObjectName("mediaInfo")
        self.info_label.setWordWrap(True)
        info_layout.addWidget(self.info_label)
        layout.addWidget(self.info_frame)

        self.options_group = QGroupBox("Outputindstillinger")
        self.options_group.setEnabled(False)
        options = QGridLayout(self.options_group)
        options.setHorizontalSpacing(16)
        options.setVerticalSpacing(10)

        options.addWidget(QLabel("Format"), 0, 0)
        self.container_combo = QComboBox()
        self.container_combo.addItems(CONTAINER_EXTENSIONS.keys())
        options.addWidget(self.container_combo, 1, 0)

        options.addWidget(QLabel("Videocodec"), 0, 1)
        self.codec_combo = QComboBox()
        options.addWidget(self.codec_combo, 1, 1)

        options.addWidget(QLabel("Opløsning"), 2, 0)
        self.resolution_combo = QComboBox()
        self.resolution_combo.addItems(RESOLUTION_HEIGHTS.keys())
        options.addWidget(self.resolution_combo, 3, 0)

        options.addWidget(QLabel("Kvalitet"), 2, 1)
        self.quality_combo = QComboBox()
        self.quality_combo.addItems(["Høj", "Balanceret", "Mindre fil"])
        self.quality_combo.setCurrentText("Balanceret")
        options.addWidget(self.quality_combo, 3, 1)

        self.keep_audio_checkbox = QCheckBox("Bevar lyd")
        self.keep_audio_checkbox.setChecked(True)
        options.addWidget(self.keep_audio_checkbox, 4, 0)

        explanation = QLabel(
            "Opskalering gør billedet større, men skaber ikke nye detaljer. "
            "Undertekster kopieres ikke i denne første version."
        )
        explanation.setObjectName("note")
        explanation.setWordWrap(True)
        options.addWidget(explanation, 4, 1)
        layout.addWidget(self.options_group)
        layout.addStretch(1)

        progress_row = QHBoxLayout()
        self.action_spacer = QWidget()
        self.action_spacer.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        progress_row.addWidget(self.action_spacer)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        progress_row.addWidget(self.progress, 1)

        self.open_output_button = QPushButton("Åbn outputmappe")
        self.open_output_button.setObjectName("linkButton")
        self.open_output_button.setVisible(False)
        progress_row.addWidget(self.open_output_button)

        self.result_button = QPushButton("Brug resultat i …")
        self.result_button.setObjectName("secondaryButton")
        result_menu = QMenu(self.result_button)
        self.send_to_clip_action = result_menu.addAction("✂ Klip")
        self.send_to_join_action = result_menu.addAction("🔗 Saml")
        self.send_to_transcribe_action = result_menu.addAction("📝 Transskription")
        self.send_to_subtitles_action = result_menu.addAction("💬 Undertekster")
        self.result_button.setMenu(result_menu)
        self.result_button.setVisible(False)
        progress_row.addWidget(self.result_button)

        self.cancel_button = QPushButton("Annullér")
        self.cancel_button.setVisible(False)
        progress_row.addWidget(self.cancel_button)

        self.convert_button = QPushButton("Konvertér …")
        self.convert_button.setObjectName("primaryButton")
        self.convert_button.setFixedWidth(170)
        self.convert_button.setEnabled(False)
        progress_row.addWidget(self.convert_button)
        layout.addLayout(progress_row)

    def _connect_signals(self) -> None:
        self.open_button.clicked.connect(self.choose_video)
        self.container_combo.currentTextChanged.connect(self._update_codecs)
        self.convert_button.clicked.connect(self.choose_output_and_convert)
        self.cancel_button.clicked.connect(self.cancel_conversion)
        self.open_output_button.clicked.connect(self.open_output_folder)
        self.send_to_clip_action.triggered.connect(self.request_send_to_clip)
        self.send_to_join_action.triggered.connect(self.request_send_to_join)
        self.send_to_transcribe_action.triggered.connect(self.request_send_to_transcribe)
        self.send_to_subtitles_action.triggered.connect(self.request_send_to_subtitles)

    @Slot()
    def choose_video(self) -> None:
        if self.process is not None:
            return
        start_folder = self.input_path.parent if self.input_path else Path.home()
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Vælg video til konvertering",
            str(start_folder),
            "Videofiler (*.mp4 *.mov *.mkv *.webm *.avi *.m4v);;Alle filer (*.*)",
        )
        if file_path:
            self.load_video(Path(file_path))

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.process is not None:
            return
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if any(path.is_file() and path.suffix.lower() in SUPPORTED_FORMATS for path in paths):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        for url in event.mimeData().urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_file() and path.suffix.lower() in SUPPORTED_FORMATS:
                self.load_video(path)
                event.acceptProposedAction()
                return

    def load_video(self, path: Path) -> None:
        if self.process is not None:
            return
        if path.suffix.lower() not in SUPPORTED_FORMATS:
            QMessageBox.warning(self, "Format understøttes ikke", f"Kan ikke åbne: {path.name}")
            return

        self.statusMessage.emit(f"Analyserer {path.name} …")
        try:
            info = probe_media(path)
        except ConversionError as error:
            QMessageBox.critical(self, "Videoen kunne ikke læses", str(error))
            self.statusMessage.emit("Videoanalysen mislykkedes")
            return

        self.input_path = path.resolve()
        self.output_path = None
        self.media_info = info
        self.file_label.setText(f"{path.name}\n{path.parent}")
        fps = f" · {info.frame_rate:.2f} fps" if info.frame_rate else ""
        audio = info.audio_codec.upper() if info.audio_codec else "Ingen lyd"
        self.info_label.setText(
            f"{format_duration(info.duration_seconds)}  ·  {info.width}×{info.height}{fps}\n"
            f"Video: {info.video_codec.upper()}  ·  Lyd: {audio}  ·  {format_size(info.size_bytes)}"
        )
        self.keep_audio_checkbox.setChecked(info.audio_codec is not None)
        self.keep_audio_checkbox.setEnabled(info.audio_codec is not None)
        self.options_group.setEnabled(True)
        self.convert_button.setEnabled(True)
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self.progress.setVisible(False)
        self.progress.setValue(0)
        self.action_spacer.setVisible(True)
        self.statusMessage.emit(f"Klar til konvertering: {path.name}")

    @Slot()
    def _update_codecs(self) -> None:
        container = self.container_combo.currentText() or "MP4"
        previous = self.codec_combo.currentText()
        self.codec_combo.blockSignals(True)
        self.codec_combo.clear()
        self.codec_combo.addItems(CONTAINER_CODECS[container])
        if container != "AVI" and previous in CONTAINER_CODECS[container]:
            self.codec_combo.setCurrentText(previous)
        self.codec_combo.blockSignals(False)

    @Slot()
    def choose_output_and_convert(self) -> None:
        if not self.input_path or not self.media_info or self.process is not None:
            return
        container = self.container_combo.currentText()
        extension = CONTAINER_EXTENSIONS[container]
        suggested = self.input_path.with_name(f"{self.input_path.stem}_konverteret{extension}")
        output_name, _ = QFileDialog.getSaveFileName(
            self,
            "Gem konverteret video",
            str(suggested),
            f"{container}-video (*{extension})",
        )
        if not output_name:
            return

        output_path = Path(output_name)
        if output_path.suffix.lower() != extension:
            output_path = output_path.with_suffix(extension)
        if output_path.resolve() == self.input_path.resolve():
            QMessageBox.warning(self, "Vælg et andet filnavn", "Inputfilen må ikke overskrives.")
            return

        try:
            command = build_conversion_command(
                self.input_path,
                output_path,
                container=container,
                video_codec=self.codec_combo.currentText(),
                resolution=self.resolution_combo.currentText(),
                quality=self.quality_combo.currentText(),
                keep_audio=self.keep_audio_checkbox.isChecked(),
            )
        except ConversionError as error:
            QMessageBox.critical(self, "Ugyldige indstillinger", str(error))
            return

        self.output_path = output_path
        self._start_process(command)

    def _start_process(self, command: list[str]) -> None:
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self.process.readyReadStandardOutput.connect(self._read_progress)
        self.process.readyReadStandardError.connect(self._read_errors)
        self.process.finished.connect(self._conversion_finished)
        self.process.errorOccurred.connect(self._process_error)
        self._progress_buffer = ""
        self._error_buffer = ""
        self._cancel_requested = False
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.action_spacer.setVisible(False)
        self.cancel_button.setVisible(True)
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self._set_running(True)
        self.statusMessage.emit("Konverteringen kører …")
        self.process.start(command[0], command[1:])

    def _set_running(self, running: bool) -> None:
        self.open_button.setEnabled(not running)
        self.options_group.setEnabled(not running and self.input_path is not None)
        self.convert_button.setEnabled(not running and self.input_path is not None)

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
                    elapsed_microseconds = int(value)
                except ValueError:
                    continue
                total_microseconds = max(1, int(self.media_info.duration_seconds * 1_000_000))
                self.progress.setValue(min(99, int(elapsed_microseconds / total_microseconds * 100)))
            elif key == "progress" and value == "end":
                self.progress.setValue(100)

    @Slot()
    def _read_errors(self) -> None:
        if not self.process:
            return
        self._error_buffer += bytes(self.process.readAllStandardError()).decode(
            "utf-8", errors="replace"
        )
        self._error_buffer = self._error_buffer[-16000:]

    @Slot(int, QProcess.ExitStatus)
    def _conversion_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        process = self.process
        self.process = None
        self.cancel_button.setVisible(False)
        self._set_running(False)

        if self._cancel_requested:
            self._remove_partial_output()
            self.progress.setVisible(False)
            self.action_spacer.setVisible(True)
            self.statusMessage.emit("Konverteringen blev annulleret")
        elif exit_code == 0 and self.output_path and self.output_path.exists():
            self.progress.setValue(100)
            self.open_output_button.setVisible(True)
            self.result_button.setVisible(True)
            self.statusMessage.emit(f"Konverteringen er færdig: {self.output_path.name}")
            QMessageBox.information(
                self,
                "Konverteringen er færdig",
                f"Videoen er gemt som:\n\n{self.output_path}",
            )
        else:
            self._remove_partial_output()
            self.progress.setVisible(False)
            self.action_spacer.setVisible(True)
            self.result_button.setVisible(False)
            details = self._error_buffer.strip().splitlines()
            message = details[-1] if details else "FFmpeg returnerede en ukendt fejl."
            self.statusMessage.emit("Konverteringen mislykkedes")
            QMessageBox.critical(self, "Konverteringen mislykkedes", message)

        if process:
            process.deleteLater()

    @Slot(QProcess.ProcessError)
    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error != QProcess.ProcessError.FailedToStart or not self.process:
            return

        process = self.process
        self.process = None
        self.cancel_button.setVisible(False)
        self.progress.setVisible(False)
        self.action_spacer.setVisible(True)
        self.result_button.setVisible(False)
        self._set_running(False)
        self._remove_partial_output()
        self.statusMessage.emit("FFmpeg kunne ikke startes")
        QMessageBox.critical(
            self,
            "FFmpeg kunne ikke startes",
            "Kontrollér, at FFmpeg er installeret og tilgængeligt i PATH.",
        )
        process.deleteLater()

    @Slot()
    def cancel_conversion(self) -> None:
        if not self.process:
            return
        self._cancel_requested = True
        self.statusMessage.emit("Annullerer konverteringen …")
        self.process.kill()

    def _remove_partial_output(self) -> None:
        if self.output_path and self.output_path.exists():
            try:
                self.output_path.unlink()
            except OSError:
                pass

    @Slot()
    def request_send_to_clip(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToClipRequested.emit(str(self.output_path.resolve()))

    @Slot()
    def request_send_to_join(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToJoinRequested.emit(str(self.output_path.resolve()))

    @Slot()
    def request_send_to_transcribe(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToTranscribeRequested.emit(str(self.output_path.resolve()))

    @Slot()
    def request_send_to_subtitles(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToSubtitlesRequested.emit(str(self.output_path.resolve()))

    @Slot()
    def open_output_folder(self) -> None:
        if self.output_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output_path.parent.resolve())))
