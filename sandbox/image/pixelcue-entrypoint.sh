#!/bin/sh
set -eu
export TESSDATA_PREFIX=/models/pixelcue/ocr
exec /opt/potbot/pixelcue/venv/bin/python -I /opt/potbot/pixelcue/worker.py "$@"
