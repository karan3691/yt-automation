#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
shorts_port="$(.venv/bin/python -c 'from app.config import env; print(env.port)')"
curl -fsS --max-time 5 "http://127.0.0.1:$shorts_port/api/health"
printf '\n'
