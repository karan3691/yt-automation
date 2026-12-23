#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
shorts_port="$(.venv/bin/python -c 'from app.config import env; print(env.port)')"
shorts_pids="$(lsof -nP -ti "tcp:$shorts_port" -sTCP:LISTEN || true)"
if [[ -z "$shorts_pids" ]]; then printf 'Studio is already stopped.\n'; exit 0; fi
while IFS= read -r shorts_pid; do
  shorts_command="$(ps -p "$shorts_pid" -o command= || true)"
  case "$shorts_command" in
    *"uvicorn app.main:app"*) kill -TERM "$shorts_pid" ;;
    *) printf 'Port %s belongs to another service.\n' "$shorts_port" >&2; exit 1 ;;
  esac
done <<< "$shorts_pids"
