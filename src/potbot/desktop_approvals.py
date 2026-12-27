"""Native Potbot approval dock and original private browser handoff."""

from __future__ import annotations

import logging
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import uuid4

from potbot.api.home_viewer import open_native_owner_approval, open_private_approval
from potbot.api.native_approvals import Approval, Approvals, Inbox


def native_setup_dialog(parent: Any, service: Approvals) -> Any:
    """Native-only setup form: no credentials, no implicit authorization."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QDialog,
        QDialogButtonBox,
        QFormLayout,
        QLabel,
        QLineEdit,
        QVBoxLayout,
    )

    dialog = QDialog(parent)
    dialog.setWindowTitle("Prepare native private sign-in")
    dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    layout = QVBoxLayout(dialog)
    description = QLabel(
        "Create a pending owner-only HTTPS sign-in request. Only list the exact hosts needed. "
        "This does not grant access or start a browser. Review and approve the opaque host scope separately. "
        "Do not enter passwords, passkeys, tokens or account credentials here."
    )
    description.setTextFormat(Qt.TextFormat.PlainText)
    description.setWordWrap(True)
    layout.addWidget(description)
    form = QFormLayout()
    url = QLineEdit()
    url.setMaxLength(2048)
    url.setPlaceholderText("https://example.com/signin/")
    hosts = QLineEdit()
    hosts.setMaxLength(2048)
    hosts.setPlaceholderText("example.com, accounts.example.com")
    account = QLineEdit(str(uuid4()))
    account.setMaxLength(36)
    purpose = QLineEdit()
    purpose.setMaxLength(1024)
    purpose.setPlaceholderText("Read my release list after approved sign-in")
    for name, field in (
        ("Initial HTTPS URL", url),
        ("Exact permitted hosts", hosts),
        ("Account reference (UUID)", account),
        ("Purpose", purpose),
    ):
        form.addRow(name, field)
    layout.addLayout(form)
    error = QLabel("")
    error.setTextFormat(Qt.TextFormat.PlainText)
    error.setWordWrap(True)
    layout.addWidget(error)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Create pending request")
    layout.addWidget(buttons)
    result = []

    def accept():
        try:
            result.append(
                service.native_setup(
                    url=url.text().strip(),
                    hosts=tuple(x.strip() for x in hosts.text().split(",")),
                    account=account.text().strip(),
                    purpose=purpose.text().strip(),
                )
            )
        except Exception:
            error.setText(
                "Check the exact HTTPS URL, comma-separated hosts, account UUID and purpose."
            )
            return
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    if dialog.exec() == QDialog.DialogCode.Accepted and result:
        return result[0]
    return None


def create_approvals_widget(parent: Any, *, client: Approvals | None = None) -> Any:
    from PySide6.QtCore import Qt, QTimer, Signal
    from PySide6.QtWidgets import (
        QComboBox,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPushButton,
        QVBoxLayout,
        QWidget,
    )

    service = client or Approvals()
    log = logging.getLogger(__name__)
    inventory_grace_s = 10.0

    class Panel(QWidget):  # type: ignore[misc, unused-ignore]
        pendingFound = Signal()

        def __init__(self) -> None:
            super().__init__(parent)
            self.pool = ThreadPoolExecutor(max_workers=1)
            self.future: Future[Any] | None = None
            self.action = ""
            self.online = False
            self.generation = 0
            self.request_generation = 0
            self.inbox: Inbox | None = None
            self.known: set[tuple[str, int]] = set()
            self.viewer: Any = None
            self.viewer_deadline = 0.0
            self.inventory_paused_at: float | None = None
            self.warning = ""
            self.review_requested = False
            self.scheduled_review: tuple[str, int] | None = None
            self.reviewing = False
            self.poll = QTimer(self)
            self.poll.timeout.connect(self.load)
            self.poll.start(5000)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self.timer.start(200)
            layout = QVBoxLayout(self)
            self.status = QLabel("Waiting for Potbot approvals.")
            self.status.setWordWrap(True)
            self.status.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.status)
            self.rows = QComboBox()
            self.rows.currentIndexChanged.connect(self.controls)
            layout.addWidget(self.rows)
            self.detail = QLabel()
            self.detail.setWordWrap(True)
            self.detail.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self.detail)
            buttons = QHBoxLayout()
            self.refresh = QPushButton("Refresh approvals")
            self.refresh.clicked.connect(self.load)
            self.prepare_button = QPushButton("Prepare native private sign-in")
            self.prepare_button.clicked.connect(self.prepare_native)
            layout.addWidget(self.prepare_button)
            self.approve = QPushButton("Approve")
            self.approve.clicked.connect(lambda: self.confirm("approve"))
            self.always = QPushButton("Always approve exact read-only host")
            self.always.clicked.connect(lambda: self.confirm("always"))
            self.decline = QPushButton("Decline")
            self.decline.clicked.connect(lambda: self.confirm("decline"))
            layout.addWidget(self.refresh)
            buttons.addWidget(self.approve, 1)
            buttons.addWidget(self.decline)
            layout.addLayout(buttons)
            layout.addWidget(self.always)
            self.close_view = QPushButton("Close private browser view")
            self.close_view.clicked.connect(
                lambda: self.end_view("Private view closed; sign-in unverified.")
            )
            layout.addWidget(self.close_view)
            self.entry = QLineEdit()
            self.entry.setEchoMode(QLineEdit.EchoMode.Password)
            self.entry.setMaxLength(128)
            self.entry.setPlaceholderText("Private text for focused page field")
            self.entry.returnPressed.connect(self.send_text)
            self.text_button = QPushButton("Send text")
            self.text_button.clicked.connect(self.send_text)
            entry = QHBoxLayout()
            entry.addWidget(self.entry)
            entry.addWidget(self.text_button)
            layout.addLayout(entry)
            keys = QHBoxLayout()
            self.keys = []
            for key in ("Tab", "Enter", "Escape", "Backspace", "ArrowUp", "ArrowDown"):
                button = QPushButton(key)
                button.clicked.connect(lambda _=False, k=key: self.send({"kind": "key", "key": k}))
                self.keys.append(button)
                keys.addWidget(button)
            layout.addLayout(keys)
            layout.addStretch(1)
            self.controls()

        def selected(self) -> Approval | None:
            if self.inbox is None:
                return None
            return next((r for r in self.inbox.rows if r.id == self.rows.currentData()), None)

        def controls(self) -> None:
            row = self.selected()
            idle = self.online and self.future is None
            private = row is not None and row.kind == "browser.private_signin"
            native = row is not None and row.kind == "browser.native_owner"
            tool = row is not None and row.kind == "tool.activation"
            standing = row is not None and row.kind == "browser.standing"
            valid = bool(
                idle
                and row
                and self.inbox
                and (row.expires == 0 or row.expires > time.time())
                and ("tools" if tool else "browser") not in self.inbox.unavailable
            )
            self.approve.setText(
                "Approve and open native sign-in"
                if native and row and row.state == "pending"
                else "Open native sign-in"
                if native
                else "Approve and open private browser"
                if private and row and row.state == "pending"
                else "Open private browser"
                if private
                else "Approve tested activation"
                if tool
                else "Approve once"
            )
            self.decline.setText(
                "Revoke"
                if standing or (private or native) and row and row.state in ("activating", "active")
                else "Reject"
                if tool
                else "Decline"
            )
            self.approve.setEnabled(
                bool(
                    valid
                    and row
                    and self.viewer is None
                    and not standing
                    and (
                        row.state in ("pending", "awaiting_approval")
                        or (private or native)
                        and row.state == "active"
                    )
                )
            )
            self.always.setEnabled(
                bool(
                    valid
                    and not private
                    and not native
                    and not tool
                    and not standing
                    and row
                    and row.state == "pending"
                )
            )
            self.decline.setEnabled(
                bool(
                    valid
                    and row
                    and (
                        row.state in ("pending", "awaiting_approval", "remembered")
                        or (private or native)
                        and row.state == "active"
                        or native
                        and row.state in ("activating", "active")
                    )
                )
            )
            self.refresh.setEnabled(idle)
            self.prepare_button.setEnabled(
                bool(
                    idle
                    and self.viewer is None
                    and not self.reviewing
                    and callable(getattr(service, "prepare_native", None))
                    and self.inbox is not None
                    and "browser" not in self.inbox.unavailable
                )
            )
            self.always.setVisible(
                bool(row and not private and not native and not tool and not standing)
            )
            self.close_view.setVisible(self.viewer is not None)
            self.close_view.setEnabled(self.viewer is not None)
            ticket = getattr(getattr(self.viewer, "server", None), "private_ticket", None)
            connected = bool(
                self.viewer
                and not self.viewer.closed
                and self.viewer.server.connected.is_set()
                and any(d.isVisible() for d in self.viewer.docks.values())
            )
            can_input = bool(
                idle
                and connected
                and ticket
                and ticket.approval.posts > 0
                and not ticket.owner_control
                and ticket.approval.expires > time.time()
            )
            for widget in (self.entry, self.text_button, *self.keys):
                widget.setVisible(self.viewer is not None and not (ticket and ticket.owner_control))
                widget.setEnabled(can_input)
            if not can_input:
                self.entry.clear()
            if row is None:
                self.detail.setText("No selected approval.")
            elif native:
                self.detail.setText(
                    f"Standalone private browser | {row.state}\nPrimary host: {row.scope}\n"
                    f"Exact HTTPS hosts (port 443): {', '.join(row.native_hosts)}\n"
                    f"Session {row.session} | Account reference {row.account}\nTask {row.task}\n"
                    f"Expires {time.strftime('%H:%M:%S', time.localtime(row.expires))}\n"
                    "Encrypted TLS is not intercepted; paths and HTTP methods cannot be restricted. "
                    "Only you control the browser. No agent access, credential export, or remembered authorization. "
                    "Authentication remains unverified until the independent handoff."
                )
            elif private:
                self.detail.setText(
                    f"{row.scope} | {row.state}\nAgent {row.agent} | Session {row.session}\n"
                    f"Account reference {row.account} | Task {row.task}\n"
                    f"Exact POST paths: {', '.join(row.paths) or 'none'}; maximum {row.posts}. "
                    + (
                        "Google sign-in and CAPTCHA, including popups: accounts.google.com, "
                        "www.gstatic.com, ssl.gstatic.com, www.google.com/recaptcha, "
                        "recaptcha.google.com/recaptcha; maximum 24 provider submissions, "
                        "only during this operator sign-in. "
                        if row.identity_provider in ("google-v1", "distrokid-google-v1")
                        else ""
                    )
                    + (
                        "DistroKid OAuth intermediary: auth.distrokid.com/oauth2/authorize "
                        "and /oauth2/idpresponse; GET/HEAD only. "
                        if row.identity_provider == "distrokid-google-v1"
                        else ""
                    )
                    + f"Read after independent account verification: {row.read_after}. "
                    "No remembered sign-in authority; native passkey dialogs are not supported by page input."
                )
            elif tool:
                self.detail.setText(
                    f"{row.scope} | {row.state}\nOld commit: {row.old_commit or 'not installed'}"
                    f"\nNew commit: {row.new_commit}\nEvidence: {row.evidence}\nSuite: {row.suite}"
                    f"\n{len(row.tests)} passed tests: "
                    + ", ".join(x[0] for x in row.tests)
                    + "\nRelease checks and normal execution permissions still apply."
                )
            elif standing:
                self.detail.setText(
                    f"{row.scope} | Remembered read-only host\nRevoke future approval only; existing bounded browsers are unchanged."
                )
            else:
                self.detail.setText(
                    f"{row.scope} | {row.state}\nExact-host GET/HEAD only, up to ten minutes. "
                    "No passwords, cookies, POST, direct network or replay."
                )

        def readiness(self, web: bool, xpra: bool) -> None:
            online = web and xpra
            if not xpra and self.viewer is not None:
                self.end_view("Xpra unavailable; private view closed.")
            if online == self.online:
                return
            self.generation += 1
            self.online = online
            if not online:
                if self.viewer is not None and xpra:
                    # A short UI HTTP probe is not the live Xpra authority.
                    # Pause all owner input immediately; only a fresh inventory
                    # confirming the original grant may restore this same view.
                    self.pause_inventory()
                else:
                    self.end_view("Connection unavailable; private view closed.")
                self.inbox = None
                self.rows.clear()
            else:
                self.load()
            self.controls()

        def pause_inventory(self) -> None:
            if self.viewer is None or self.inventory_paused_at is not None:
                return
            self.viewer.suspend_input(True)
            self.inventory_paused_at = time.monotonic()
            self.status.setText("Approval inventory unavailable; private input paused.")
            log.warning("Private viewer: inventory unavailable; input paused")

        def submit(self, action: str, call: Any) -> None:
            if not self.online or self.future is not None:
                return
            self.action, self.request_generation = action, self.generation
            self.future = self.pool.submit(call)
            self.controls()

        def load(self) -> None:
            if self.online and self.future is None:
                self.submit("list", service.inventory)

        def prepare_native(self) -> None:
            if not self.prepare_button.isEnabled():
                return
            self.reviewing = True
            self.poll.stop()
            self.controls()
            try:
                setup = native_setup_dialog(self, service)
            finally:
                self.reviewing = False
                self.poll.start(5000)
                self.controls()
            if setup is None or not self.prepare_button.isEnabled():
                return
            self.warning = ""
            self.status.setText(
                "Creating a pending native owner sign-in request; no automatic retry."
            )
            self.submit("prepare-native", lambda: service.prepare_native(setup, confirmed=True))

        def review_notification(self) -> None:
            """A tray click requests a fresh native confirmation, not approval."""
            if self.reviewing or self.viewer is not None:
                if self.viewer is not None and not self.viewer.closed:
                    self.viewer.show_windows()
                return
            if self.scheduled_review is not None:
                return  # Native inventory has already queued this review.
            self.review_requested = True
            self.load()

        def display(self, inbox: Inbox) -> None:
            selection = self.rows.currentData()
            self.inbox = inbox
            self.rows.blockSignals(True)
            self.rows.clear()
            for row in inbox.rows:
                self.rows.addItem(f"{row.scope} | {row.state}", row.id)
            n = self.rows.findData(selection)
            if n >= 0:
                self.rows.setCurrentIndex(n)
            self.rows.blockSignals(False)
            pending = {
                (r.id, r.revision)
                for r in inbox.rows
                if r.state in ("pending", "awaiting_approval")
            }
            new = pending - self.known
            self.known = pending
            if new:
                first = next(r for r in inbox.rows if (r.id, r.revision) in new)
                self.rows.setCurrentIndex(self.rows.findData(first.id))
                self.pendingFound.emit()
            self.status.setText(
                self.warning
                or (
                    "Some approval sources unavailable."
                    if inbox.unavailable
                    else f"{len(pending)} pending approval(s)."
                )
            )
            if self.viewer:
                ticket = getattr(self.viewer.server, "private_ticket", None)
                if "browser" in inbox.unavailable:
                    self.pause_inventory()
                elif ticket:
                    if inbox.workspace != ticket.workspace or not any(
                        r == ticket.approval and r.state == "active" and r.expires > time.time()
                        for r in inbox.rows
                    ):
                        self.end_view("Private approval ended; view closed.")
                    elif (
                        self.inventory_paused_at is not None
                        and self.online
                        and self.viewer.server.connected.is_set()
                    ):
                        self.inventory_paused_at = None
                        self.viewer.suspend_input(False)
                        log.warning("Private viewer: original approval reverified; input resumed")
            self.controls()
            # A native inventory detection must work even if the tray or its
            # notification callback is unavailable. Never approve from a notice.
            if self.review_requested or new:
                self.review_requested = False
                eligible = [r for r in inbox.rows if r.state in ("pending", "awaiting_approval")]
                if not eligible and not new:
                    eligible = [
                        r
                        for r in inbox.rows
                        if r.kind in {"browser.private_signin", "browser.native_owner"}
                        and r.state == "active"
                    ]
                if len(eligible) == 1 and self.viewer is None:
                    self.rows.setCurrentIndex(self.rows.findData(eligible[0].id))
                    key = (eligible[0].id, eligible[0].revision)
                    if self.scheduled_review != key:
                        self.scheduled_review = key

                        def present() -> None:
                            if self.scheduled_review != key:
                                return
                            self.scheduled_review = None
                            selected = self.selected()
                            if (
                                self.inbox is inbox
                                and selected is not None
                                and (selected.id, selected.revision) == key
                                and self.approve.isEnabled()
                                and not self.reviewing
                                and self.viewer is None
                            ):
                                self.confirm("approve", notification=True)

                        QTimer.singleShot(0, present)
                elif len(eligible) > 1:
                    self.status.setText(
                        "Multiple approvals pending; select the exact request to review."
                    )

        def confirm(self, action: str, *, notification: bool = False) -> None:
            row, inbox = self.selected(), self.inbox
            if (
                row is None
                or inbox is None
                or self.future is not None
                or not self.online
                or self.reviewing
            ):
                return
            private = row.kind == "browser.private_signin"
            native = row.kind == "browser.native_owner"
            if native and (
                action == "always" or action == "approve" and row.state not in {"pending", "active"}
            ):
                return
            if native:
                decision = (
                    (
                        "revoke-native-owner"
                        if row.state in ("active", "activating")
                        else "decline-native-owner"
                    )
                    if action == "decline"
                    else (
                        "open-native-owner"
                        if row.state == "active"
                        else "approve-opaque-host-scope"
                    )
                )
            elif row.kind == "tool.activation":
                decision = "tool_reject" if action == "decline" else "tool_approve"
            elif row.kind == "browser.standing":
                decision = "revoke"
            elif action == "always":
                decision = "approve_always"
            elif action == "decline":
                decision = (
                    ("signin_revoke" if row.state == "active" else "signin_decline")
                    if private
                    else "decline"
                )
            else:
                decision = (
                    ("signin_open" if row.state == "active" else "signin_approve")
                    if private
                    else "approve"
                )
            self.poll.stop()
            self.reviewing = True
            try:
                box = QMessageBox(self)
                if notification:
                    box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
                box.setTextFormat(Qt.TextFormat.PlainText)
                box.setWindowTitle("Confirm exact Potbot approval")
                label = (
                    "Approve and open the original private browser"
                    if decision == "signin_approve"
                    else "Approve and open the one-time owner-only HTTPS browser"
                    if decision == "approve-opaque-host-scope"
                    else decision.replace("_", " ").replace("-", " ").capitalize()
                )
                box.setText(self.detail.text() + f"\n\n{label}?")
                box.setStandardButtons(
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                box.setDefaultButton(QMessageBox.StandardButton.No)
                if notification:
                    box.setWindowModality(Qt.WindowModality.ApplicationModal)
                    box.show()
                    box.raise_()
                    box.activateWindow()
                if box.exec() != QMessageBox.StandardButton.Yes:
                    return
            finally:
                self.reviewing = False
                self.poll.start(5000)
            if (
                self.inbox is not inbox
                or self.selected() != row
                or not self.online
                or self.future is not None
            ):
                self.status.setText("Approval changed; review the refreshed request.")
                return
            self.warning = ""
            if decision in {"signin_open", "open-native-owner"}:
                self.begin_view(inbox.workspace, row)
            else:
                if decision in {"signin_revoke", "revoke-native-owner"}:
                    self.end_view("Revoking private approval.")
                self.status.setText("Recording exact owner decision; no automatic retry.")
                self.submit(decision, lambda: service.decide(inbox, row, decision, confirmed=True))

        def begin_view(self, workspace: str, row: Approval) -> None:
            if self.viewer is not None:
                return
            try:
                open_view = (
                    open_native_owner_approval
                    if row.kind == "browser.native_owner"
                    else open_private_approval
                )
                self.viewer = open_view(parent, service, workspace, row)
                self.viewer_deadline = time.monotonic() + 60
                self.status.setText(
                    "Opening original private browser in Potbot. Authentication unverified."
                )
            except Exception:
                self.warning = (
                    "Private view unavailable. Refresh before explicitly opening another view."
                )
                self.status.setText(self.warning)
            self.controls()

        def end_view(self, notice: str) -> None:
            viewer, self.viewer = self.viewer, None
            self.inventory_paused_at = None
            self.entry.clear()
            if viewer is not None:
                log.warning("Private viewer: %s", notice)
                viewer.close()
            self.status.setText(notice)
            self.controls()

        def send_text(self) -> None:
            value = self.entry.text()
            self.entry.clear()
            if value:
                self.send({"kind": "text", "text": value})

        def send(self, event: dict[str, Any]) -> None:
            ticket = getattr(getattr(self.viewer, "server", None), "private_ticket", None)
            if not self.text_button.isEnabled() or not ticket:
                return
            self.submit("input", lambda: service.input(ticket, event))

        def tick(self) -> None:
            if self.future is not None and self.future.done():
                future, self.future = self.future, None
                action = self.action
                try:
                    result = future.result()
                except Exception:
                    if action == "input":
                        self.end_view("Private input uncertain; view closed. Do not replay.")
                    elif action != "list":
                        self.warning = "Decision unconfirmed. Refresh; do not repeat automatically."
                    else:
                        self.pause_inventory()
                        self.warning = "Approval inbox unavailable. Refresh before deciding."
                    self.status.setText(self.warning or "Private input uncertain; view closed.")
                else:
                    if self.request_generation != self.generation:
                        self.warning = "Connection changed; review current state without replay."
                    elif action == "list":
                        self.display(result)
                    elif action in {"signin_approve", "approve-opaque-host-scope"}:
                        assert self.inbox is not None
                        self.inbox = Inbox(
                            self.inbox.workspace,
                            tuple(result if r.id == result.id else r for r in self.inbox.rows),
                            self.inbox.unavailable,
                        )
                        self.begin_view(self.inbox.workspace, result)
                    elif action == "prepare-native":
                        self.warning = ""
                        self.status.setText(
                            "Native sign-in request created. Review the separate approval."
                        )
                        self.review_requested = True
                        self.load()
                    elif action == "input":
                        self.status.setText(
                            "Input sent. Check the original page before another action."
                        )
                    else:
                        self.status.setText("Exact decision recorded.")
            if self.viewer is not None:
                v = self.viewer
                ticket = getattr(v.server, "private_ticket", None)
                if v.closed or (ticket and ticket.approval.expires <= time.time()):
                    self.end_view("Private view closed or expired; authentication unverified.")
                elif (
                    self.inventory_paused_at is not None
                    and time.monotonic() - self.inventory_paused_at >= inventory_grace_s
                ):
                    self.end_view("Approval inventory not confirmed; private view closed.")
                elif time.monotonic() >= self.viewer_deadline and not v.docks:
                    self.end_view(
                        "Original private window did not appear; refresh before opening again."
                    )
                elif v.docks and v.server.connected.is_set() and self.inventory_paused_at is None:
                    if self.viewer_deadline != float("inf"):
                        v.show_windows()
                        self.viewer_deadline = float("inf")
                        self.status.setText(
                            "You have direct mouse and keyboard control of the original private browser."
                            if ticket and ticket.owner_control
                            else "Original private browser connected (read-only test). Authentication remains unverified."
                        )
            self.controls()

        def closeEvent(self, event: Any) -> None:
            self.online = False
            self.poll.stop()
            self.timer.stop()
            self.end_view("Private view closed.")
            self.pool.shutdown(wait=False, cancel_futures=True)
            super().closeEvent(event)

    return Panel()
