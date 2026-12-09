#!/bin/sh
# One-command start: makes a private Python environment in ./.venv and opens the web app.
set -e
cd "$(dirname "$0")"
if ! command -v uv >/dev/null 2>&1; then
  echo "Installing uv (Python package manager) for this user…"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
[ -d .venv ] || uv venv -q --python 3.12 .venv
uv pip install -q --python .venv/bin/python -e .
command -v adb >/dev/null 2>&1 || echo "Note: adb not found. macOS: brew install android-platform-tools"
exec .venv/bin/chatferry gui "$@"
