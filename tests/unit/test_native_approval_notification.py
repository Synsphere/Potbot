import time
from uuid import uuid4


def test_native_review_socket_only_requests_review(monkeypatch):
    from PySide6.QtCore import QCoreApplication, QObject
    from PySide6.QtNetwork import QLocalSocket

    from potbot import desktop_approval_notification as review

    app = QCoreApplication.instance() or QCoreApplication([])
    name = "potbot-review-test-" + uuid4().hex
    monkeypatch.setattr(review, "REVIEW_SOCKET", name)
    calls = []
    parent = QObject()
    server = review.create_review_listener(parent, lambda: calls.append("review"))
    assert server is not None

    received = []
    for value in (b"approve-v1\n", b"review-v1\n"):
        sock = QLocalSocket()
        sock.connectToServer(name)
        assert sock.waitForConnected(500)
        sock.write(value)
        sock.flush()
        deadline = time.monotonic() + 2
        buffer = bytearray()
        while time.monotonic() < deadline:
            app.processEvents()
            buffer.extend(bytes(sock.readAll()))
            if (
                bytes(buffer) == b"ok\n"
                or sock.state() == QLocalSocket.LocalSocketState.UnconnectedState
            ):
                break
            time.sleep(0.005)
        received.append(bytes(buffer))
        sock.abort()
        app.processEvents()
    assert received == [b"", b"ok\n"]
    assert calls == ["review"]
    server.close()
