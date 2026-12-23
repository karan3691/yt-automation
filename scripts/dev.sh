#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8642 --reload --reload-dir backend/app --no-access-log &
shorts_backend_pid=$!
trap 'kill "$shorts_backend_pid" 2>/dev/null || true' EXIT
npm --prefix frontend run dev
