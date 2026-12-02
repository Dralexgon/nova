#!/usr/bin/env bash
# Launch Nova. First run: installs deps (models must be in ./models).
set -euo pipefail
DIR="$(cd -- "$(dirname -- "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
cd "$DIR"
if [[ ! -x .venv/bin/python ]]; then
  nix-shell shell.nix --run "uv venv --clear -p python3.12 .venv && uv pip install -p .venv/bin/python -r pyproject.toml"
fi
exec nix-shell shell.nix --run "exec .venv/bin/python -u app.py"
