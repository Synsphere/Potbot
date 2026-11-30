#!/usr/bin/env bash
# Disposable Ubuntu CI only. Build the exact upstream source, retaining TLS checks.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "$(git -C .potbot/native-xpra-source rev-parse HEAD)" = 49bb0367aa4519f2fd16677e51941cc34bd10c62
bash scripts/ci_prepare_ubuntu_mirror.sh
sudo apt-get update
sudo env DEBIAN_FRONTEND=noninteractive apt-get install --yes --no-install-recommends \
  build-essential pkg-config python3-dev python3-setuptools python3-gi python3-gi-cairo \
  python3-cairo-dev python-gi-dev python3-pil python3-tk python3-dbus \
  libgtk-3-dev libxxhash-dev liblz4-dev libx11-dev libxtst-dev libxcomposite-dev \
  libxdamage-dev libxres-dev libxkbfile-dev libxrandr-dev libxcursor-dev libxfixes-dev \
  xauth x11-xkb-utils xserver-xorg-core xserver-xorg-video-dummy \
  libegl1 libopengl0 fonts-dejavu-core xvfb libxcb-cursor0 libxkbcommon-x11-0 \
  libxcb-icccm4 libxcb-keysyms1 libxcb-image0 libxcb-render-util0 libxcb-xinerama0 \
  libxcb-xkb1 libxcb-shape0 libxcb-randr0 libxcb-sync1 libxcb-xfixes0 libx11-xcb1 \
  libxrender1 libxi6 libsm6 libice6 libfontconfig1 libfreetype6 libnss3 libasound2t64
# Use the 3.1 compiler branch recommended by the pinned Xpra source. Ubuntu's
# Cython 3.0.8 produces an unresolved PyMemoryView_CheckExact in WebSocket mask.
sudo "$(command -v uv)" pip install --python /usr/bin/python3 --break-system-packages --link-mode=copy --only-binary=:all: --require-hashes -r scripts/native_xpra_build_requirements.txt
/usr/bin/python3 -I -c 'import Cython; assert Cython.__version__ == "3.1.8"'
(
  cd .potbot/native-xpra-source
  sudo /usr/bin/python3 setup.py install --prefix=/usr --install-layout=deb \
    --minimal --with-cython --without-client --without-shadow --without-brotli \
    --without-cityhash --without-qrencode --without-netdev --without-vsock \
    --without-pam --without-sd_listen --without-proc --without-peercred \
    --without-encoders --without-decoders --without-nvidia --without-cuda_rebuild \
    --without-openh264 --without-vpx --without-webp --without-avif \
    --without-v4l2 --without-evdi --without-drm --without-pytorch \
    --without-gstreamer --without-csc_libyuv --with-argb \
    --with-gtk3 --with-cairo --with-http --with-modules --with-data --with-pillow \
    --with-keyboard --with-mmap --without-service --without-wayland_client --without-wayland_server \
    --with-Xdummy --without-Xdummy_wrapper
)
uv export --locked --no-dev --extra web --format requirements-txt --no-emit-project --output-file .potbot/native-xpra-requirements.txt
sudo "$(command -v uv)" pip install --python /usr/bin/python3 --break-system-packages --link-mode=copy --require-hashes -r .potbot/native-xpra-requirements.txt
uv build --wheel --out-dir .potbot/native-xpra-wheel
sudo "$(command -v uv)" pip install --python /usr/bin/python3 --break-system-packages --link-mode=copy --no-deps --no-index .potbot/native-xpra-wheel/*.whl
sudo "$(command -v uv)" pip install --python /usr/bin/python3 --break-system-packages --link-mode=copy --no-deps .potbot/native-xpra-syn/packages/syn-client
uv sync --locked --extra desktop --extra web --dev
/usr/bin/python3 -I - <<'PY'
import Cython
import xpra
from xpra.net.websockets.mask import hybi_mask
assert Cython.__version__ == "3.1.8" and xpra.__version__ == "6.5.6"
value, mask = b"native-websocket-ABI-check", bytes((1, 2, 3, 4))
assert bytes(hybi_mask(mask, hybi_mask(mask, value))) == value
PY
