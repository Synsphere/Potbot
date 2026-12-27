# Actual native owner Xpra input acceptance

Dragon operator WSL, Xpra 6.5.5, pinned native display and join helper. The first test had a successful hello, genuine window/draw and keypress, but the synthetic click target timed out. The repeatable fixture now uses a GTK EventBox target and device 0 pointer packets. Two consecutive new private scopes independently verified hello, window map, rendered draw, keypress and exact button event in the fixture app; wrong/repeated viewer denied, unauthenticated X11 denied, revocation closed the socket, process retired and fixture cgroup root removed. No external requests, browser or account.

This tests the raw private native protocol, not the Qt/HTML decoder over the authenticated WebSocket, an immutable signed browser image, or real account sign-in. Existing relay tests separately cover opaque binary forwarding and fencing. Do not mark live qualification from these receipts alone.
