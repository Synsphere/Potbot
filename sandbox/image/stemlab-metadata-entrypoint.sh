#!/bin/sh
set -eu
exec /opt/potbot/stemlab-metadata/venv/bin/python -IB /opt/potbot/stemlab-metadata/worker.py "$@"
