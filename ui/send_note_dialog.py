"""
ui/send_note_dialog.py
Dialogo compatto per inviare la nota corrente (con formattazione LaTeX, badge e media)
direttamente a uno o più amici in-app via Supabase oppure esportarla come pacchetto `.flownote`.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.note_bundle import export_note_bundle_bytes, export_note_bundle_to_file
from core.social_sync import social_client


class _SendWorker(QThread):
    finished = pyqtSignal(int, str)  # sent_count, error_msg

    def __init__(self, recipient_ids: List[str], note_dict: Dict[str, Any], message: str):
        super().__init__()
        self._recipient_ids = list(recipient_ids)
        self._note_dict = dict(note_dict)
        self._message = message

    def run(self):
        sent = 0
        try:
            for rid in self._recipient_ids:
                social_client.send_note_to_friend(rid, self._note_dict, message=self._message)
                sent += 1
            self.finished.emit(sent, "")
        except Exception as exc:
            self.finished.emit(sent, str(exc))


class _LoadFriendsWorker(QThread):
    finished = pyqtSignal(list, str)

    def run(self):
        try:
            res = social_client.list_friendships()
            self.finished.emit(list(res.get("friends") or []), "")
        except Exception as exc:
            self.finished.emit([], str(exc))


class SendNoteDialog(QDialog):
    """Dialogo invio nota formattata ad amici in-app o esportazione `.flownote`."""

    openAccountRequested = pyqtSignal()

    def __init__(
        self,
        note_dict: Dict[str, Any],
        palette: Optional[Dict[str, str]] = None,
        is_dark: bool = True,
        on_sent_toast: Optional[Callable[[str], None]] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Invia Nota Formattata")
        self.setMinimumWidth(460)
        self.setMinimumHeight(420)
        self._note_dict = dict(note_dict)
        self._palette = dict(palette or {})
        self._is_dark = bool(is_dark)
        self._on_sent_toast = on_sent_toast
        self._friend_checks: List[tuple[str, QCheckBox]] = []
        self._load_worker: Optional[_LoadFriendsWorker] = None
        self._send_worker: Optional[_SendWorker] = None

        self._build_ui()
        self._apply_theme()
        self._load_friends()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        title_lbl = QLabel("Invia nota a un amico", self)
        title_lbl.setObjectName("SendDlgTitle")
        root.addWidget(title_lbl)

        # Riepilogo nota + media inclusi
        summary_card = QFrame(self)
        summary_card.setObjectName("SendDlgCard")
        sc_lay = QVBoxLayout(summary_card)
        sc_lay.setContentsMargins(12, 10, 12, 10)
        sc_lay.setSpacing(4)

        ntitle = str(self._note_dict.get("title") or "Nota senza titolo")
        nsub = str(self._note_dict.get("subject") or "Generale")
        _, stats = export_note_bundle_bytes(self._note_dict)
        n_media = int(stats.get("media_count") or 0)
        n_att = int(stats.get("attachment_count") or 0)
        size_kb = max(1, int(round(int(stats.get("size_bytes") or 0) / 1024)))

        lbl_note = QLabel(f"{ntitle}  ({nsub})", summary_card)
        lbl_note.setObjectName("SendDlgNoteName")
        lbl_note.setWordWrap(True)
        sc_lay.addWidget(lbl_note)

        lbl_meta = QLabel(
            f"Include formattazione LaTeX/Markdown · {n_media} immagini · {n_att} allegati · ~{size_kb} KB",
            summary_card,
        )
        lbl_meta.setObjectName("SendDlgMeta")
        lbl_meta.setWordWrap(True)
        sc_lay.addWidget(lbl_meta)
        root.addWidget(summary_card)

        # Campo messaggio fuori da QScrollArea (AGENTS.md §7)
        msg_lbl = QLabel("Messaggio di accompagnamento (opzionale):", self)
        msg_lbl.setObjectName("SendDlgMeta")
        root.addWidget(msg_lbl)

        self.message_edit = QLineEdit(self)
        self.message_edit.setObjectName("SendDlgInput")
        self.message_edit.setMinimumHeight(36)
        self.message_edit.setPlaceholderText("Es. Ecco gli appunti completi della lezione di oggi...")
        root.addWidget(self.message_edit)

        friends_hdr = QLabel("Destinatari (amici connessi):", self)
        friends_hdr.setObjectName("SendDlgMeta")
        root.addWidget(friends_hdr)

        self.friends_scroll = QScrollArea(self)
        self.friends_scroll.setWidgetResizable(True)
        self.friends_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.friends_scroll.setMinimumHeight(130)
        self.friends_container = QWidget()
        self.friends_vbox = QVBoxLayout(self.friends_container)
        self.friends_vbox.setContentsMargins(6, 6, 6, 6)
        self.friends_vbox.setSpacing(6)
        self.friends_vbox.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.friends_scroll.setWidget(self.friends_container)
        root.addWidget(self.friends_scroll, 1)

        self.status_lbl = QLabel("", self)
        self.status_lbl.setObjectName("SendDlgMeta")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_export_bundle = QPushButton("Esporta .flownote", self)
        self.btn_export_bundle.setObjectName("SendDlgBtn")
        self.btn_export_bundle.setMinimumHeight(34)
        self.btn_export_bundle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_export_bundle.clicked.connect(self._export_local_bundle)
        btn_row.addWidget(self.btn_export_bundle)

        self.btn_open_account = QPushButton("Apri Account & Amici", self)
        self.btn_open_account.setObjectName("SendDlgBtn")
        self.btn_open_account.setMinimumHeight(34)
        self.btn_open_account.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_account.clicked.connect(self._open_account_and_close)
        self.btn_open_account.hide()
        btn_row.addWidget(self.btn_open_account)

        btn_row.addStretch(1)

        self.btn_cancel = QPushButton("Annulla", self)
        self.btn_cancel.setObjectName("SendDlgBtn")
        self.btn_cancel.setMinimumHeight(34)
        self.btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(self.btn_cancel)

        self.btn_send = QPushButton("Invia in-app", self)
        self.btn_send.setObjectName("SendDlgPrimaryBtn")
        self.btn_send.setMinimumHeight(34)
        self.btn_send.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_send.clicked.connect(self._on_send_clicked)
        btn_row.addWidget(self.btn_send)
        root.addLayout(btn_row)

    def _apply_theme(self):
        p = self._palette
        bg = p.get("dialog_bg") or p.get("bg") or ("#0F172A" if self._is_dark else "#FFFFFF")
        card_bg = p.get("card_bg") or ("#162033" if self._is_dark else "#F8FAFC")
        bd = p.get("card_border") or p.get("border") or ("#293548" if self._is_dark else "#CBD5E1")
        fg = p.get("text") or ("#F1F5F9" if self._is_dark else "#0F172A")
        muted = p.get("subtitle") or p.get("muted") or ("#94A3B8" if self._is_dark else "#475569")
        accent = p.get("accent") or "#38BDF8"
        btn_bg = p.get("btn_bg") or ("#1E293B" if self._is_dark else "#E2E8F0")

        self.setStyleSheet(
            f"QDialog {{ background-color: {bg}; color: {fg}; }}"
            f"QFrame#SendDlgCard {{ background-color: {card_bg}; border: 1px solid {bd}; border-radius: 9px; }}"
            f"QLabel#SendDlgTitle {{ color: {fg}; font-size: 16px; font-weight: 700; }}"
            f"QLabel#SendDlgNoteName {{ color: {fg}; font-size: 13px; font-weight: 700; }}"
            f"QLabel#SendDlgMeta {{ color: {muted}; font-size: 11.5px; }}"
            f"QLineEdit#SendDlgInput {{ background-color: {card_bg}; color: {fg}; border: 1px solid {bd}; "
            f"border-radius: 8px; padding: 6px 10px; font-size: 12.5px; }}"
            f"QLineEdit#SendDlgInput:focus {{ border: 1px solid {accent}; }}"
            f"QScrollArea {{ background-color: {card_bg}; border: 1px solid {bd}; border-radius: 8px; }}"
            f"QCheckBox {{ color: {fg}; font-size: 12.5px; spacing: 8px; padding: 4px; }}"
            f"QPushButton#SendDlgBtn {{ background-color: {btn_bg}; color: {fg}; border: 1px solid {bd}; "
            f"border-radius: 7px; padding: 5px 12px; font-size: 12px; font-weight: 600; }}"
            f"QPushButton#SendDlgPrimaryBtn {{ background-color: {accent}; color: #0F172A; border: none; "
            f"border-radius: 7px; padding: 5px 14px; font-size: 12px; font-weight: 700; }}"
            f"QPushButton#SendDlgPrimaryBtn:disabled {{ opacity: 0.45; }}"
        )

    def _clear_friends_list(self):
        self._friend_checks.clear()
        while self.friends_vbox.count():
            it = self.friends_vbox.takeAt(0)
            w = it.widget() if it else None
            if w is not None:
                w.deleteLater()

    def _load_friends(self):
        self._clear_friends_list()
        if not social_client.is_authenticated():
            self.btn_send.setEnabled(False)
            self.btn_open_account.show()
            info = QLabel(
                "Non hai ancora effettuato l'accesso a un account FlowLocal.\n"
                "Puoi aprire Account & Amici per collegarti oppure esportare un file .flownote qui sotto.",
                self.friends_container,
            )
            info.setObjectName("SendDlgMeta")
            info.setWordWrap(True)
            info.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            self.friends_vbox.addWidget(info)
            return

        self.btn_send.setEnabled(False)
        self.status_lbl.setText("Caricamento amici connessi...")
        self._load_worker = _LoadFriendsWorker()
        self._load_worker.finished.connect(self._on_friends_loaded)
        self._load_worker.start()

    def _on_friends_loaded(self, friends: list, err: str):
        self._clear_friends_list()
        if err:
            self.status_lbl.setText(err)
            return
        if not friends:
            self.btn_send.setEnabled(False)
            self.btn_open_account.show()
            empty = QLabel(
                "Non hai ancora amici nella lista. Aggiungi un @username dalla scheda Account & Amici.",
                self.friends_container,
            )
            empty.setObjectName("SendDlgMeta")
            empty.setWordWrap(True)
            empty.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            self.friends_vbox.addWidget(empty)
            self.status_lbl.setText("")
            return

        self.status_lbl.setText("")
        self.btn_send.setEnabled(True)
        for fr in friends:
            uid = str(fr.get("other_user_id") or "")
            uname = str(fr.get("username") or "utente")
            dname = str(fr.get("display_name") or uname)
            chk = QCheckBox(f"{dname} (@{uname})", self.friends_container)
            chk.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            self._friend_checks.append((uid, chk))
            self.friends_vbox.addWidget(chk)

    def _on_send_clicked(self):
        targets = [uid for uid, chk in self._friend_checks if chk.isChecked()]
        if not targets:
            self.status_lbl.setText("Seleziona almeno un amico a cui inviare la nota.")
            return
        self.btn_send.setEnabled(False)
        self.status_lbl.setText("Impacchettamento e invio in corso...")
        self._send_worker = _SendWorker(targets, self._note_dict, self.message_edit.text().strip())
        self._send_worker.finished.connect(self._on_send_finished)
        self._send_worker.start()

    def _on_send_finished(self, sent_count: int, err: str):
        if err:
            self.btn_send.setEnabled(True)
            self.status_lbl.setText(err)
            return
        if self._on_sent_toast is not None:
            self._on_sent_toast(f"Nota inviata a {sent_count} amic{'o' if sent_count == 1 else 'i'}!")
        self.accept()

    def _export_local_bundle(self):
        raw_t = str(self._note_dict.get("title") or "Nota").strip()
        safe_t = re.sub(r'[\\/:*?"<>|]+', "_", raw_t)[:48] or "Nota"
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Esporta pacchetto FlowNote",
            f"{safe_t}.flownote",
            "Pacchetto FlowNote (*.flownote)",
        )
        if not path:
            return
        try:
            me = social_client.current_user() or {}
            export_note_bundle_to_file(
                self._note_dict,
                path,
                sender_username=me.get("username", ""),
                sender_display_name=me.get("display_name", ""),
                message=self.message_edit.text().strip(),
            )
            if self._on_sent_toast is not None:
                self._on_sent_toast("Pacchetto .flownote esportato con successo!")
            QMessageBox.information(self, "Esportazione completata", f"Nota salvata in:\n{path}")
        except Exception as exc:
            QMessageBox.warning(self, "Errore esportazione", str(exc))

    def _open_account_and_close(self):
        self.reject()
        self.openAccountRequested.emit()
