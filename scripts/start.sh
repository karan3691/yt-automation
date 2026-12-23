#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -x .venv/bin/python || ! -f frontend/dist/index.html ]]; then
  printf 'Run scripts/setup.sh first.\n' >&2
  exit 1
fi
shorts_port="$(.venv/bin/python -c 'from app.config import env; print(env.port)')"
printf 'Shorts Autopilot is starting at http://127.0.0.1:%s\n' "$shorts_port"
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$shorts_port" --no-access-log
