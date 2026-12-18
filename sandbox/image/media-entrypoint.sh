#!/bin/sh
set -eu
export VIBEFLOW_AUTOSTART=0 VIBEFLOW_MOVES=0
export TESSDATA_PREFIX=/var/ai/models/pixelcue/ocr
exec /opt/potbot/@RUNTIME@/venv/bin/python -I /opt/potbot/media/@TOOL@_worker.py "$@"
