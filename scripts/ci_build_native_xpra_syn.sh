#!/usr/bin/env bash
# Compose the existing disposable native runtime recipe; never a user installer.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "$(uname -s)" = Linux
project="$PWD"
source_syn="$project/.potbot/native-xpra-syn"
test -f "$source_syn/scripts/ci_native_host.py"
sudo apt-get install --yes --no-install-recommends gnome-keyring dbus-user-session libgmp-dev
cd "$source_syn"
uv sync --locked --dev
uv build --wheel --out-dir "$project/artifacts/native-host/wheels"
uv build --wheel packages/syn-client --out-dir "$project/artifacts/native-host/wheels"
sudo -E .venv/bin/python scripts/prepare_agent_runtime.py \
  --source-prefix "$source_syn/.venv" --wheels "$project/artifacts/native-host/wheels" \
  --destination /var/lib/potbot/syn-native-host-runtime --uv "$(command -v uv)"
sudo chmod 755 /var/lib/potbot /var/lib/potbot/syn-native-host-runtime
