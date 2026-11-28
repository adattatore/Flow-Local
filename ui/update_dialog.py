"""
ui/update_dialog.py
Dialog Qt6 per notificare, scaricare e installare gli aggiornamenti di FlowLocal da GitHub Releases.
Rispetta AGENTS.md §7 (solo QSS Qt6 valido, QScrollArea resizable, wordWrap).
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.app_config import APP_VERSION
from core.auto_updater import (
    RELEASES_PAGE_URL,
    UpdateInfo,
    check_for_updates,
    download_update_installer,
    launch_windows_installer,
)
from ui.icons import apply_win11_titlebar, get_icon
from ui.themes import _resolve_palette


class UpdateCheckWorker(QThread):
    """Worker asincrono non bloccante per verificare eventuali nuovi rilasci su GitHub."""

    completed = pyqtSignal(object, bool)  # (Optional[UpdateInfo], manual)

    def __init__(self, current_version: str = APP_VERSION, manual: bool = False, parent=None):
        super().__init__(parent)
        self._current_version = current_version
        self._manual = bool(manual)

    def run(self):
        info = check_for_updates(current_version=self._current_version, timeout=6.0)
        self.completed.emit(info, self._manual)


class _UpdateDownloadWorker(QThread):
    progressChanged = pyqtSignal(int, int)
    finishedOk = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, download_url: str, dest_name: str, parent=None):
        super().__init__(parent)
        self._download_url = download_url
        self._dest_name = dest_name
        self.cancel_event = threading.Event()

    def run(self):
        try:
            path = download_update_installer(
                self._download_url,
                dest_name=self._dest_name or "FlowLocal_Setup.exe",
                progress_cb=lambda d, t: self.progressChanged.emit(int(d), int(t)),
                cancel_event=self.cancel_event,
            )
            self.finishedOk.emit(str(path))
        except Exception as exc:
            self.failed.emit(str(exc))


class UpdateAvailableDialog(QDialog):
    """Finestra di dialogo per visualizzare e installare una nuova release di FlowLocal."""

    def __init__(
        self,
        info: UpdateInfo,
        parent: Optional[QWidget] = None,
        theme_key: str = "obsidian",
        reading_mode: bool = False,
    ):
        super().__init__(parent)
        self._info = info
        self._pal = _resolve_palette(theme_key, reading_mode=reading_mode)
        self._dl_worker: Optional[_UpdateDownloadWorker] = None

        self.setWindowTitle(f"Aggiornamento disponibile — FlowLocal v{info.latest_version}")
        self.setMinimumSize(540, 400)
        self.resize(580, 440)
        self.setModal(True)
        self.setStyleSheet(
            f"QDialog {{ background-color: {self._pal['dialog_bg']}; color: {self._pal['text']}; }}"
            f"QScrollArea {{ background: transparent; border: none; }}"
        )
        self.setWindowIcon(get_icon("download", theme_key=theme_key))
        apply_win11_titlebar(self, theme_key, reading_mode=reading_mode)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(12)

        title = QLabel(f"Nuova versione disponibile: v{info.latest_version}", self)
        title.setWordWrap(True)
        title.setStyleSheet(f"color: {self._pal['title']}; font-size: 17px; font-weight: 700;")
        root.addWidget(title)

        sub = QLabel(
            f"Versione installata: v{info.current_version}  →  Nuova release: {info.release_name}. "
            "Le tue note, flashcard e impostazioni resteranno intatte.",
            self,
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {self._pal['subtitle']}; font-size: 12px;")
        root.addWidget(sub)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        notes_card = QFrame()
        notes_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        notes_card.setStyleSheet(
            f"QFrame {{ background-color: {self._pal['card_bg']}; border: 1px solid {self._pal['card_border']};"
            f" border-radius: 10px; }}"
        )
        nl = QVBoxLayout(notes_card)
        nl.setContentsMargins(14, 12, 14, 12)
        notes_txt = info.release_notes or "Miglioramenti generali di stabilità, prestazioni e nuove funzioni."
        notes_lbl = QLabel(notes_txt, notes_card)
        notes_lbl.setWordWrap(True)
        notes_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        notes_lbl.setStyleSheet(f"color: {self._pal['text']}; font-size: 12.5px; border: none; background: transparent;")
        nl.addWidget(notes_lbl)
        nl.addStretch(1)
        scroll.setWidget(notes_card)
        root.addWidget(scroll, 1)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setMinimumHeight(14)
        self.progress_bar.setVisible(False)
        self.progress_bar.setStyleSheet(
            f"QProgressBar {{ background-color: {self._pal['pill_bg']}; border: 1px solid {self._pal['pill_border']};"
            f" border-radius: 7px; text-align: center; font-size: 10px; color: {self._pal['text']}; }}"
            f"QProgressBar::chunk {{ background-color: {self._pal['accent']}; border-radius: 6px; }}"
        )
        root.addWidget(self.progress_bar)

        self.status_lbl = QLabel("", self)
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setVisible(False)
        self.status_lbl.setStyleSheet(f"color: {self._pal['subtitle']}; font-size: 12px;")
        root.addWidget(self.status_lbl)

        footer = QHBoxLayout()
        footer.setSpacing(8)

        self.github_btn = QPushButton("Apri su GitHub", self)
        self.github_btn.setMinimumHeight(34)
        self.github_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.github_btn.setStyleSheet(self._btn_qss(primary=False))
        self.github_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(info.html_url or RELEASES_PAGE_URL))
        )
        footer.addWidget(self.github_btn)

        footer.addStretch(1)

        self.later_btn = QPushButton("Più tardi", self)
        self.later_btn.setMinimumHeight(34)
        self.later_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.later_btn.setStyleSheet(self._btn_qss(primary=False))
        self.later_btn.clicked.connect(self._on_cancel_or_close)
        footer.addWidget(self.later_btn)

        can_auto_win = sys.platform == "win32" and bool(info.download_url) and info.asset_name.lower().endswith(".exe")
        primary_txt = "Scarica e Aggiorna Ora" if can_auto_win else "Scarica Aggiornamento"
        self.update_btn = QPushButton(primary_txt, self)
        self.update_btn.setMinimumHeight(34)
        self.update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_btn.setStyleSheet(self._btn_qss(primary=True))
        if can_auto_win:
            self.update_btn.clicked.connect(self._start_download)
        else:
            target_url = info.download_url or info.html_url or RELEASES_PAGE_URL
            self.update_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(target_url)))
        footer.addWidget(self.update_btn)
        root.addLayout(footer)

    def _btn_qss(self, primary: bool) -> str:
        if primary:
            return (
                f"QPushButton {{ background-color: {self._pal['accent']}; color: #FFFFFF;"
                f" border: none; border-radius: 8px; padding: 0 16px; font-size: 12px; font-weight: 700; }}"
                f"QPushButton:hover {{ background-color: #4F46E5; }}"
                f"QPushButton:disabled {{ background-color: {self._pal['pill_bg']}; color: {self._pal['muted']}; }}"
            )
        return (
            f"QPushButton {{ background-color: {self._pal['btn_bg']}; color: {self._pal['btn_text']};"
            f" border: 1px solid {self._pal['btn_border']}; border-radius: 8px; padding: 0 14px; font-size: 12px; }}"
            f"QPushButton:hover {{ background-color: {self._pal['btn_hover_bg']}; }}"
        )

    def _start_download(self):
        if self._dl_worker is not None and self._dl_worker.isRunning():
            return
        self.update_btn.setEnabled(False)
        self.later_btn.setText("Annulla")
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        self.status_lbl.setVisible(True)
        self.status_lbl.setText("Download dell'aggiornamento in corso...")

        w = _UpdateDownloadWorker(self._info.download_url, self._info.asset_name or "FlowLocal_Setup.exe", parent=self)
        w.progressChanged.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)
        w.finishedOk.connect(self._on_download_ok, Qt.ConnectionType.QueuedConnection)
        w.failed.connect(self._on_download_failed, Qt.ConnectionType.QueuedConnection)
        w.finished.connect(w.deleteLater)
        self._dl_worker = w
        w.start()

    def _on_progress(self, downloaded: int, total: int):
        if total > 0:
            self.progress_bar.setRange(0, 100)
            pct = min(100, int((downloaded * 100) / total))
            self.progress_bar.setValue(pct)
            mb_done = downloaded / (1024 * 1024)
            mb_tot = total / (1024 * 1024)
            self.status_lbl.setText(f"Scaricamento: {mb_done:.1f} / {mb_tot:.1f} MB ({pct}%)")
        else:
            mb_done = downloaded / (1024 * 1024)
            self.status_lbl.setText(f"Scaricamento: {mb_done:.1f} MB...")

    def _on_download_ok(self, file_path: str):
        self._dl_worker = None
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.status_lbl.setText("Avvio installer aggiornamento...")
        try:
            launch_windows_installer(Path(file_path), silent=True)
            app = QApplication.instance()
            if app is not None:
                app.quit()
            self.accept()
        except Exception as exc:
            self.update_btn.setEnabled(True)
            self.later_btn.setText("Chiudi")
            self.status_lbl.setText(f"Impossibile avviare l'installer: {exc}")

    def _on_download_failed(self, err: str):
        self._dl_worker = None
        self.update_btn.setEnabled(True)
        self.later_btn.setText("Chiudi")
        self.progress_bar.setVisible(False)
        self.status_lbl.setVisible(True)
        self.status_lbl.setText(f"Download interrotto: {err}")

    def _on_cancel_or_close(self):
        if self._dl_worker is not None and self._dl_worker.isRunning():
            self._dl_worker.cancel_event.set()
            self._dl_worker.wait(1500)
        self.reject()
