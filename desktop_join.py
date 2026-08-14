from __future__ import annotations

import shutil
from pathlib import Path

from PySide6.QtCore import QProcess, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from join_engine import (
    AUTO_FRAME_RATES,
    AUTO_OUTPUT_EXTENSIONS,
    AUTO_QUALITY_CRF,
    AUTO_RESOLUTIONS,
    JoinClipInfo,
    JoinError,
    build_join_command,
    build_normalize_command,
    compatibility_issues,
    create_concat_manifest,
    create_join_work_directory,
    probe_join_clip,
    resolve_auto_target,
)


SUPPORTED_FORMATS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}


def format_duration(seconds: float) -> str:
    total_seconds = max(0, round(seconds))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


class ClipListWidget(QListWidget):
    filesDropped = Signal(list)
    orderChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
            if any(path.suffix.lower() in SUPPORTED_FORMATS for path in paths):
                event.acceptProposedAction()
                return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        if event.mimeData().hasUrls():
            paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
            supported = [path for path in paths if path.suffix.lower() in SUPPORTED_FORMATS]
            if supported:
                self.filesDropped.emit(supported)
                event.acceptProposedAction()
            return
        super().dropEvent(event)
        self.orderChanged.emit()


class JoinPage(QWidget):
    statusMessage = Signal(str)
    sendToClipRequested = Signal(str)
    sendToConvertRequested = Signal(str)
    sendToTranscribeRequested = Signal(str)
    sendToSubtitlesRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.output_path: Path | None = None
        self.manifest_path: Path | None = None
        self.process: QProcess | None = None
        self._progress_buffer = ""
        self._error_buffer = ""
        self._cancel_requested = False
        self._operation_mode = "lossless"
        self._process_phase = ""
        self._work_directory: Path | None = None
        self._normalized_paths: list[Path] = []
        self._normalization_index = 0
        self._phase_offset = 0.0
        self._phase_span = 100.0
        self._phase_duration = 1.0
        self.setAcceptDrops(True)
        self._build_ui()
        self._connect_signals()
        self._update_method_controls()
        self._update_summary(reset_result=False)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(9)

        title = QLabel("🔗 Saml videoklip")
        title.setObjectName("pageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "Tilføj mindst to klip. Nummeret i listen viser rækkefølgen i den "
            "samlede video; træk klippene eller brug Flyt op/ned for at ændre den."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.drop_frame = QFrame()
        self.drop_frame.setObjectName("dropFrame")
        drop_layout = QHBoxLayout(self.drop_frame)
        drop_layout.setContentsMargins(12, 7, 12, 7)
        self.drop_label = QLabel("Slip flere videofiler her, eller vælg dem fra computeren")
        self.drop_label.setWordWrap(True)
        drop_layout.addWidget(self.drop_label, 1)
        self.add_button = QPushButton("Tilføj videoer …")
        drop_layout.addWidget(self.add_button)
        layout.addWidget(self.drop_frame)

        self.clip_list = ClipListWidget()
        self.clip_list.setObjectName("clipList")
        self.clip_list.setMinimumHeight(180)
        layout.addWidget(self.clip_list, 1)

        controls = QHBoxLayout()
        self.preview_button = QPushButton("▶ Vis i Klip")
        self.move_up_button = QPushButton("↑ Flyt op")
        self.move_down_button = QPushButton("↓ Flyt ned")
        self.remove_button = QPushButton("Fjern")
        self.clear_button = QPushButton("Ryd listen")
        controls.addWidget(self.preview_button)
        controls.addWidget(self.move_up_button)
        controls.addWidget(self.move_down_button)
        controls.addWidget(self.remove_button)
        controls.addWidget(self.clear_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        self.summary_frame = QFrame()
        self.summary_frame.setObjectName("infoFrame")
        summary_layout = QVBoxLayout(self.summary_frame)
        summary_layout.setContentsMargins(12, 8, 12, 8)
        summary_layout.setSpacing(3)
        self.total_label = QLabel("Ingen klip tilføjet")
        self.total_label.setObjectName("mediaInfo")
        summary_layout.addWidget(self.total_label)
        self.compatibility_label = QLabel("Tilføj mindst to videoklip.")
        self.compatibility_label.setWordWrap(True)
        summary_layout.addWidget(self.compatibility_label)
        layout.addWidget(self.summary_frame)

        self.method_group = QGroupBox("Samlingsmetode")
        method_layout = QGridLayout(self.method_group)
        method_layout.setHorizontalSpacing(14)
        method_layout.setVerticalSpacing(7)

        method_layout.addWidget(QLabel("Metode"), 0, 0)
        self.method_combo = QComboBox()
        self.method_combo.addItems(["Uden kvalitetstab", "Tilpas automatisk"])
        method_layout.addWidget(self.method_combo, 1, 0)

        method_layout.addWidget(QLabel("Outputformat"), 0, 1)
        self.output_format_combo = QComboBox()
        self.output_format_combo.addItems(AUTO_OUTPUT_EXTENSIONS.keys())
        method_layout.addWidget(self.output_format_combo, 1, 1)

        method_layout.addWidget(QLabel("Opløsning"), 0, 2)
        self.resolution_combo = QComboBox()
        self.resolution_combo.addItems(AUTO_RESOLUTIONS.keys())
        method_layout.addWidget(self.resolution_combo, 1, 2)

        method_layout.addWidget(QLabel("Billedrate"), 0, 3)
        self.frame_rate_combo = QComboBox()
        self.frame_rate_combo.addItems(AUTO_FRAME_RATES.keys())
        method_layout.addWidget(self.frame_rate_combo, 1, 3)

        method_layout.addWidget(QLabel("Kvalitet"), 0, 4)
        self.quality_combo = QComboBox()
        self.quality_combo.addItems(AUTO_QUALITY_CRF.keys())
        self.quality_combo.setCurrentText("Balanceret")
        method_layout.addWidget(self.quality_combo, 1, 4)
        layout.addWidget(self.method_group)

        note = QLabel(
            "Tabsfri samling kræver ens teknik. Automatisk tilpasning bruger H.264/AAC "
            "og sorte kanter, så intet beskæres. Undertekster kopieres ikke."
        )
        note.setObjectName("note")
        note.setWordWrap(True)

        action_row = QHBoxLayout()
        action_row.addWidget(note, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setVisible(False)
        self.progress.setMaximumWidth(260)
        action_row.addWidget(self.progress, 1)

        self.open_output_button = QPushButton("Åbn outputmappe")
        self.open_output_button.setObjectName("linkButton")
        self.open_output_button.setVisible(False)
        action_row.addWidget(self.open_output_button)

        self.result_button = QPushButton("Brug resultat i …")
        self.result_button.setVisible(False)
        result_menu = QMenu(self.result_button)
        self.send_to_clip_action = result_menu.addAction("✂ Klip")
        self.send_to_convert_action = result_menu.addAction("🔄 Konvertér")
        self.send_to_transcribe_action = result_menu.addAction("📝 Transskription")
        self.send_to_subtitles_action = result_menu.addAction("💬 Undertekster")
        self.result_button.setMenu(result_menu)
        action_row.addWidget(self.result_button)

        self.cancel_button = QPushButton("Annullér")
        self.cancel_button.setVisible(False)
        action_row.addWidget(self.cancel_button)

        self.join_button = QPushButton("Saml videoer …")
        self.join_button.setObjectName("primaryButton")
        self.join_button.setFixedWidth(190)
        self.join_button.setEnabled(False)
        action_row.addWidget(self.join_button)
        layout.addLayout(action_row)

    def _connect_signals(self) -> None:
        self.add_button.clicked.connect(self.choose_videos)
        self.method_combo.currentTextChanged.connect(self._update_method_controls)
        self.output_format_combo.currentTextChanged.connect(
            lambda _value: self._update_summary()
        )
        self.resolution_combo.currentTextChanged.connect(
            lambda _value: self._update_summary()
        )
        self.frame_rate_combo.currentTextChanged.connect(
            lambda _value: self._update_summary()
        )
        self.quality_combo.currentTextChanged.connect(
            lambda _value: self._update_summary()
        )
        self.clip_list.filesDropped.connect(self.add_videos)
        self.clip_list.orderChanged.connect(self._update_summary)
        self.clip_list.currentRowChanged.connect(self._update_control_buttons)
        self.preview_button.clicked.connect(self.preview_selected)
        self.move_up_button.clicked.connect(self.move_selected_up)
        self.move_down_button.clicked.connect(self.move_selected_down)
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button.clicked.connect(self.clear_videos)
        self.join_button.clicked.connect(self.choose_output_and_join)
        self.cancel_button.clicked.connect(self.cancel_join)
        self.open_output_button.clicked.connect(self.open_output_folder)
        self.send_to_clip_action.triggered.connect(self.request_send_to_clip)
        self.send_to_convert_action.triggered.connect(self.request_send_to_convert)
        self.send_to_transcribe_action.triggered.connect(self.request_send_to_transcribe)
        self.send_to_subtitles_action.triggered.connect(self.request_send_to_subtitles)

    def _is_auto_mode(self) -> bool:
        return self.method_combo.currentText() == "Tilpas automatisk"

    @Slot(str)
    def _update_method_controls(self, _value: str = "") -> None:
        automatic = self._is_auto_mode()
        self.output_format_combo.setEnabled(automatic and self.process is None)
        self.resolution_combo.setEnabled(automatic and self.process is None)
        self.frame_rate_combo.setEnabled(automatic and self.process is None)
        self.quality_combo.setEnabled(automatic and self.process is None)
        self._update_summary()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.process is not None:
            return
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        if any(path.suffix.lower() in SUPPORTED_FORMATS for path in paths):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
        supported = [path for path in paths if path.suffix.lower() in SUPPORTED_FORMATS]
        if supported:
            self.add_videos(supported)
            event.acceptProposedAction()

    @Slot()
    def choose_videos(self) -> None:
        if self.process is not None:
            return
        current = self.clip_infos()
        start_folder = current[-1].path.parent if current else Path.home()
        file_names, _ = QFileDialog.getOpenFileNames(
            self,
            "Vælg videoklip",
            str(start_folder),
            "Videofiler (*.mp4 *.mov *.mkv *.webm *.avi *.m4v);;Alle filer (*.*)",
        )
        if file_names:
            self.add_videos([Path(name) for name in file_names])

    @Slot(list)
    def add_videos(self, paths: list[Path]) -> int:
        if self.process is not None:
            return 0
        added = 0
        errors: list[str] = []
        for raw_path in paths:
            path = Path(raw_path)
            if not path.is_file() or path.suffix.lower() not in SUPPORTED_FORMATS:
                errors.append(f"{path.name}: formatet understøttes ikke")
                continue
            self.statusMessage.emit(f"Analyserer {path.name} …")
            try:
                info = probe_join_clip(path)
            except JoinError as error:
                errors.append(str(error))
                continue
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, info)
            self.clip_list.addItem(item)
            added += 1

        if added:
            self.clip_list.setCurrentRow(self.clip_list.count() - 1)
            self._update_summary()
            self.statusMessage.emit(f"{added} klip tilføjet")
        if errors:
            QMessageBox.warning(self, "Nogle filer blev ikke tilføjet", "\n".join(errors))
        return added

    def _item_text(self, info: JoinClipInfo, position: int) -> str:
        fps = f" · {info.frame_rate:.2f} fps" if info.frame_rate else ""
        audio = info.audio_codec.upper() if info.audio_codec else "ingen lyd"
        return (
            f"{position}.  {info.path.name}\n"
            f"{format_duration(info.duration_seconds)} · {info.width}×{info.height}{fps} "
            f"· {info.video_codec.upper()} / {audio}"
        )

    def _renumber_clips(self) -> None:
        for index in range(self.clip_list.count()):
            item = self.clip_list.item(index)
            info: JoinClipInfo = item.data(Qt.ItemDataRole.UserRole)
            position = index + 1
            item.setText(self._item_text(info, position))
            item.setToolTip(f"Klip {position} i den samlede video\n{info.path}")

    def clip_infos(self) -> list[JoinClipInfo]:
        return [
            self.clip_list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.clip_list.count())
        ]

    @Slot()
    def preview_selected(self) -> None:
        row = self.clip_list.currentRow()
        if row < 0 or self.process is not None:
            return
        info: JoinClipInfo = self.clip_list.item(row).data(Qt.ItemDataRole.UserRole)
        self.sendToClipRequested.emit(str(info.path.resolve()))

    @Slot()
    def move_selected_up(self) -> None:
        row = self.clip_list.currentRow()
        if row <= 0 or self.process is not None:
            return
        item = self.clip_list.takeItem(row)
        self.clip_list.insertItem(row - 1, item)
        self.clip_list.setCurrentRow(row - 1)
        self._update_summary()

    @Slot()
    def move_selected_down(self) -> None:
        row = self.clip_list.currentRow()
        if row < 0 or row >= self.clip_list.count() - 1 or self.process is not None:
            return
        item = self.clip_list.takeItem(row)
        self.clip_list.insertItem(row + 1, item)
        self.clip_list.setCurrentRow(row + 1)
        self._update_summary()

    @Slot()
    def remove_selected(self) -> None:
        row = self.clip_list.currentRow()
        if row < 0 or self.process is not None:
            return
        self.clip_list.takeItem(row)
        self._update_summary()

    @Slot()
    def clear_videos(self) -> None:
        if self.process is not None:
            return
        self.clip_list.clear()
        self._update_summary()

    @Slot()
    def _update_summary(self, *, reset_result: bool = True) -> None:
        self._renumber_clips()
        clips = self.clip_infos()
        duration = sum(clip.duration_seconds for clip in clips)
        count = len(clips)
        self.total_label.setText(
            "Ingen klip tilføjet"
            if not clips
            else f"{count} klip · Samlet varighed: {format_duration(duration)}"
        )

        issues = compatibility_issues(clips)
        compatible = count >= 2 and not issues
        automatic = self._is_auto_mode()
        if count < 2:
            self.compatibility_label.setText("Tilføj mindst to videoklip.")
            self.compatibility_label.setStyleSheet("color: #aeb4c0;")
            self.compatibility_label.setToolTip("")
        elif automatic:
            try:
                target_width, target_height, target_fps = resolve_auto_target(
                    clips,
                    self.resolution_combo.currentText(),
                    self.frame_rate_combo.currentText(),
                )
            except JoinError as error:
                self.compatibility_label.setText(f"⚠ {error}")
                self.compatibility_label.setStyleSheet("color: #ff8a8a;")
                self.compatibility_label.setToolTip("")
            else:
                difference_text = (
                    f" · {len(issues)} tekniske forskelle tilpasses" if issues else ""
                )
                self.compatibility_label.setText(
                    f"✓ Tilpasses til {self.output_format_combo.currentText()} · H.264/AAC · "
                    f"{target_width}×{target_height} · {target_fps:g} fps{difference_text}"
                )
                self.compatibility_label.setStyleSheet("color: #77d68c;")
                self.compatibility_label.setToolTip("\n".join(issues))
        elif compatible:
            reference = clips[0]
            self.compatibility_label.setText(
                f"✓ Klippene matcher: {reference.path.suffix.upper().lstrip('.')} · "
                f"{reference.video_codec.upper()} · {reference.width}×{reference.height}"
            )
            self.compatibility_label.setStyleSheet("color: #77d68c;")
            self.compatibility_label.setToolTip("")
        else:
            preview = issues[0]
            if len(issues) > 1:
                preview += f" (+{len(issues) - 1} mere)"
            self.compatibility_label.setText(f"⚠ Klippene matcher ikke: {preview}")
            self.compatibility_label.setStyleSheet("color: #ff8a8a;")
            self.compatibility_label.setToolTip("\n".join(issues))

        can_join = count >= 2 and (automatic or compatible)
        self.join_button.setText(
            "Tilpas og saml …" if automatic else "Saml uden kvalitetstab …"
        )
        self.join_button.setEnabled(can_join and self.process is None)
        self.join_button.setToolTip(
            ""
            if can_join
            else "Tilføj mindst to klip; tabsfri samling kræver ens tekniske egenskaber."
        )
        self._update_control_buttons()
        if reset_result and self.process is None:
            self.output_path = None
            self.open_output_button.setVisible(False)
            self.result_button.setVisible(False)
            self.progress.setVisible(False)
            self.progress.setValue(0)

    @Slot()
    def _update_control_buttons(self) -> None:
        row = self.clip_list.currentRow()
        idle = self.process is None
        self.preview_button.setEnabled(idle and row >= 0)
        self.move_up_button.setEnabled(idle and row > 0)
        self.move_down_button.setEnabled(idle and 0 <= row < self.clip_list.count() - 1)
        self.remove_button.setEnabled(idle and row >= 0)
        self.clear_button.setEnabled(idle and self.clip_list.count() > 0)

    @Slot()
    def choose_output_and_join(self) -> None:
        clips = self.clip_infos()
        issues = compatibility_issues(clips)
        automatic = self._is_auto_mode()
        if self.process is not None or len(clips) < 2 or (issues and not automatic):
            return
        first_path = clips[0].path
        if automatic:
            output_format = self.output_format_combo.currentText()
            extension = AUTO_OUTPUT_EXTENSIONS[output_format]
            suggested = first_path.with_name(
                f"{first_path.stem}_tilpasset_samlet{extension}"
            )
            file_filter = f"{output_format}-video (*{extension})"
        else:
            extension = first_path.suffix.lower()
            suggested = first_path.with_name(f"{first_path.stem}_samlet{extension}")
            file_filter = f"Samme format (*{extension})"
        output_name, _ = QFileDialog.getSaveFileName(
            self,
            "Gem samlet video",
            str(suggested),
            file_filter,
        )
        if not output_name:
            return
        output_path = Path(output_name)
        if output_path.suffix.lower() != extension:
            output_path = output_path.with_suffix(extension)
        resolved_output = output_path.resolve()
        if any(resolved_output == clip.path.resolve() for clip in clips):
            QMessageBox.warning(self, "Vælg et andet filnavn", "En inputfil må ikke overskrives.")
            return
        if automatic:
            self._start_auto_join(output_path)
        else:
            self._start_join(output_path)

    def _start_join(self, output_path: Path) -> None:
        clips = self.clip_infos()
        if compatibility_issues(clips):
            return
        try:
            manifest = create_concat_manifest([clip.path for clip in clips], output_path.parent)
        except OSError as error:
            QMessageBox.critical(self, "Samlingen kunne ikke startes", str(error))
            return

        self.manifest_path = manifest
        self._begin_operation(output_path, mode="lossless")
        self.statusMessage.emit("Samler videoklippene uden genkodning …")
        self._start_process(
            build_join_command(manifest, output_path),
            phase="join",
            offset=0.0,
            span=100.0,
            duration=sum(clip.duration_seconds for clip in clips),
        )

    def _start_auto_join(self, output_path: Path) -> None:
        clips = self.clip_infos()
        if len(clips) < 2:
            return
        try:
            target_width, target_height, target_fps = resolve_auto_target(
                clips,
                self.resolution_combo.currentText(),
                self.frame_rate_combo.currentText(),
            )
            work_directory = create_join_work_directory(output_path.parent)
        except (JoinError, OSError) as error:
            QMessageBox.critical(self, "Tilpasningen kunne ikke startes", str(error))
            return

        self._work_directory = work_directory
        self._normalized_paths = [
            work_directory / f"clip_{index:04d}.mp4"
            for index in range(1, len(clips) + 1)
        ]
        self._normalization_index = 0
        self._target_width = target_width
        self._target_height = target_height
        self._target_fps = target_fps
        self._target_quality = self.quality_combo.currentText()
        self._begin_operation(output_path, mode="auto")
        self._start_next_normalization()

    def _begin_operation(self, output_path: Path, *, mode: str) -> None:
        self.output_path = output_path
        self._operation_mode = mode
        self._progress_buffer = ""
        self._error_buffer = ""
        self._cancel_requested = False
        self.progress.setValue(0)
        self.progress.setVisible(True)
        self.cancel_button.setVisible(True)
        self.open_output_button.setVisible(False)
        self.result_button.setVisible(False)
        self._set_running(True)

    def _start_next_normalization(self) -> None:
        clips = self.clip_infos()
        if self._normalization_index >= len(clips):
            self._start_normalized_concat()
            return

        index = self._normalization_index
        clip = clips[index]
        total_duration = max(0.001, sum(item.duration_seconds for item in clips))
        completed_duration = sum(item.duration_seconds for item in clips[:index])
        offset = completed_duration / total_duration * 90.0
        span = clip.duration_seconds / total_duration * 90.0
        try:
            command = build_normalize_command(
                clip,
                self._normalized_paths[index],
                target_width=self._target_width,
                target_height=self._target_height,
                target_frame_rate=self._target_fps,
                quality=self._target_quality,
            )
        except JoinError as error:
            self._finish_with_error(str(error))
            return

        self.statusMessage.emit(
            f"Tilpasser klip {index + 1} af {len(clips)}: {clip.path.name}"
        )
        self._start_process(
            command,
            phase="normalize",
            offset=offset,
            span=span,
            duration=clip.duration_seconds,
        )

    def _start_normalized_concat(self) -> None:
        if not self.output_path or not self._work_directory:
            self._finish_with_error("De midlertidige videofiler kunne ikke findes.")
            return
        try:
            self.manifest_path = create_concat_manifest(
                self._normalized_paths, self._work_directory
            )
        except OSError as error:
            self._finish_with_error(str(error))
            return

        total_duration = sum(clip.duration_seconds for clip in self.clip_infos())
        self.statusMessage.emit("Samler de tilpassede videoklip …")
        self._start_process(
            build_join_command(self.manifest_path, self.output_path),
            phase="join",
            offset=90.0,
            span=10.0,
            duration=total_duration,
        )

    def _start_process(
        self,
        command: list[str],
        *,
        phase: str,
        offset: float,
        span: float,
        duration: float,
    ) -> None:
        self._process_phase = phase
        self._phase_offset = offset
        self._phase_span = span
        self._phase_duration = max(0.001, duration)
        self._progress_buffer = ""
        self._error_buffer = ""
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        self.process.readyReadStandardOutput.connect(self._read_progress)
        self.process.readyReadStandardError.connect(self._read_errors)
        self.process.finished.connect(self._process_finished)
        self.process.errorOccurred.connect(self._process_error)
        self.process.start(command[0], command[1:])

    def _set_running(self, running: bool) -> None:
        self.add_button.setEnabled(not running)
        self.clip_list.setEnabled(not running)
        self.method_combo.setEnabled(not running)
        automatic = self._is_auto_mode()
        self.output_format_combo.setEnabled(not running and automatic)
        self.resolution_combo.setEnabled(not running and automatic)
        self.frame_rate_combo.setEnabled(not running and automatic)
        self.quality_combo.setEnabled(not running and automatic)
        clips = self.clip_infos()
        can_join = len(clips) >= 2 and (
            automatic or not compatibility_issues(clips)
        )
        self.join_button.setEnabled(not running and can_join)
        self._update_control_buttons()

    @Slot()
    def _read_progress(self) -> None:
        if not self.process:
            return
        self._progress_buffer += bytes(self.process.readAllStandardOutput()).decode(
            "utf-8", errors="replace"
        )
        lines = self._progress_buffer.split("\n")
        self._progress_buffer = lines.pop()
        total_microseconds = max(1, int(self._phase_duration * 1_000_000))
        for line in lines:
            key, separator, value = line.strip().partition("=")
            if not separator:
                continue
            if key in {"out_time_us", "out_time_ms"}:
                try:
                    elapsed_microseconds = int(value)
                except ValueError:
                    continue
                fraction = min(1.0, elapsed_microseconds / total_microseconds)
                value = self._phase_offset + fraction * self._phase_span
                self.progress.setValue(min(99, int(value)))
            elif key == "progress" and value == "end":
                self.progress.setValue(
                    min(100, round(self._phase_offset + self._phase_span))
                )

    @Slot()
    def _read_errors(self) -> None:
        if not self.process:
            return
        self._error_buffer += bytes(self.process.readAllStandardError()).decode(
            "utf-8", errors="replace"
        )
        self._error_buffer = self._error_buffer[-16000:]

    @Slot(int, QProcess.ExitStatus)
    def _process_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        process = self.process
        self.process = None
        if self._cancel_requested:
            self._finish_cancelled()
        elif exit_code != 0:
            details = self._error_buffer.strip().splitlines()
            message = details[-1] if details else "FFmpeg returnerede en ukendt fejl."
            self._finish_with_error(message)
        elif self._operation_mode == "auto" and self._process_phase == "normalize":
            self._normalization_index += 1
            self._start_next_normalization()
        elif self.output_path and self.output_path.exists():
            self._finish_success()
        else:
            self._finish_with_error("FFmpeg oprettede ikke en gyldig outputfil.")

        if process:
            process.deleteLater()

    def _finish_success(self) -> None:
        self.cancel_button.setVisible(False)
        self._cleanup_temporary_files()
        self._set_running(False)
        self.progress.setValue(100)
        self.open_output_button.setVisible(True)
        self.result_button.setVisible(True)
        assert self.output_path is not None
        automatic = self._operation_mode == "auto"
        method_text = "med automatisk tilpasning" if automatic else "uden genkodning"
        self.statusMessage.emit(f"Videoerne er samlet: {self.output_path.name}")
        QMessageBox.information(
            self,
            "Den samlede video er klar",
            f"Videoen er gemt {method_text}:\n\n{self.output_path}",
        )

    def _finish_cancelled(self) -> None:
        self.cancel_button.setVisible(False)
        self._cleanup_temporary_files()
        self._remove_partial_output()
        self.progress.setVisible(False)
        self._set_running(False)
        self.statusMessage.emit("Samlingen blev annulleret")

    def _finish_with_error(
        self, message: str, *, title: str = "Samlingen mislykkedes"
    ) -> None:
        self.process = None
        self.cancel_button.setVisible(False)
        self._cleanup_temporary_files()
        self._remove_partial_output()
        self.progress.setVisible(False)
        self._set_running(False)
        self.statusMessage.emit("Samlingen mislykkedes")
        QMessageBox.critical(self, title, message)

    @Slot(QProcess.ProcessError)
    def _process_error(self, error: QProcess.ProcessError) -> None:
        if error != QProcess.ProcessError.FailedToStart or not self.process:
            return
        process = self.process
        self.process = None
        self._finish_with_error(
            "Kontrollér, at FFmpeg er installeret og tilgængeligt i PATH.",
            title="FFmpeg kunne ikke startes",
        )
        self.statusMessage.emit("FFmpeg kunne ikke startes")
        process.deleteLater()

    @Slot()
    def cancel_join(self) -> None:
        if self.process:
            self._cancel_requested = True
            self.statusMessage.emit("Annullerer samlingen …")
            self.process.kill()

    def _cleanup_manifest(self) -> None:
        if self.manifest_path and self.manifest_path.exists():
            try:
                self.manifest_path.unlink()
            except OSError:
                pass
        self.manifest_path = None

    def _cleanup_temporary_files(self) -> None:
        self._cleanup_manifest()
        if self._work_directory and self._work_directory.exists():
            try:
                shutil.rmtree(self._work_directory)
            except OSError:
                pass
        self._work_directory = None
        self._normalized_paths = []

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
    def request_send_to_convert(self) -> None:
        if self.output_path and self.output_path.exists():
            self.sendToConvertRequested.emit(str(self.output_path.resolve()))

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
