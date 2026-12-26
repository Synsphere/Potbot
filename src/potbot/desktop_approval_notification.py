"""User-local, focus-only handoff from the tray to native Potbot.

This socket can only request review of the current inbox. It carries no
approval identity, token, account metadata or decision.
"""

from __future__ import annotations

from typing import Any

REVIEW_SOCKET = "potbot-native-approvals-v1"
REVIEW_MESSAGE = b"review-v1\n"
REVIEW_ACK = b"ok\n"


def create_review_listener(parent: Any, review: Any) -> Any:
    from PySide6.QtCore import QTimer
    from PySide6.QtNetwork import QLocalServer

    server = QLocalServer(parent)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    server.setMaxPendingConnections(4)

    def incoming() -> None:
        while server.hasPendingConnections():
            socket = server.nextPendingConnection()
            if socket is None:
                continue
            socket.setReadBufferSize(len(REVIEW_MESSAGE) + 1)
            socket.disconnected.connect(socket.deleteLater)

            def read(sock=socket) -> None:
                if sock.property("reviewHandled") or sock.bytesAvailable() < len(REVIEW_MESSAGE):
                    return
                sock.setProperty("reviewHandled", True)
                value = bytes(sock.read(len(REVIEW_MESSAGE) + 1))
                if value == REVIEW_MESSAGE:
                    sock.write(REVIEW_ACK)
                    sock.flush()
                    QTimer.singleShot(0, review)
                else:
                    sock.disconnectFromServer()

            socket.readyRead.connect(read)
            timer = QTimer(socket)
            timer.setSingleShot(True)
            timer.timeout.connect(socket.disconnectFromServer)
            timer.start(1000)
            read()

    server.newConnection.connect(incoming)
    # Never remove another listener or take over a live instance.
    if not server.listen(REVIEW_SOCKET):
        server.deleteLater()
        return None
    return server
