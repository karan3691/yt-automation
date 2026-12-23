#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
printf 'System: %s %s\n' "$(uname -s)" "$(uname -m)"
if [[ "$(uname -s)" == Darwin ]]; then
  sysctl -n hw.ncpu hw.memsize
  if ! command -v brew >/dev/null; then
    printf 'Install Homebrew from https://brew.sh first.\n' >&2
    exit 1
  fi
  shorts_deps=()
  for shorts_dep in python@3.12 node ffmpeg espeak-ng; do
    if ! brew list --versions "$shorts_dep" >/dev/null 2>&1; then shorts_deps+=("$shorts_dep"); fi
  done
  if (( ${#shorts_deps[@]} )); then brew install "${shorts_deps[@]}"; fi
fi
df -h .
shorts_python="$(command -v python3.12 || command -v python3)"
if [[ ! -x .venv/bin/python ]]; then "$shorts_python" -m venv .venv; fi
if ! .venv/bin/python -m pip --version >/dev/null 2>&1; then .venv/bin/python -m ensurepip; fi
shorts_extras='.[voice,test]'
if [[ "${1:-}" == "--with-clipping" ]]; then shorts_extras='.[voice,test,clipping]'; fi
PIP_DISABLE_PIP_VERSION_CHECK=1 .venv/bin/python -m pip install -e "$shorts_extras"
npm --prefix frontend ci
npm --prefix frontend run build
if [[ ! -f .env ]]; then (umask 077; cp .env.example .env); fi
shorts_storage="$(
  .venv/bin/python -c 'from app.config import env; print(env.storage)'
)"
mkdir -p "$shorts_storage/models"
shorts_release="https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
shorts_fetch_model() {
  local shorts_name="$1" shorts_checksum="$2" shorts_path="$shorts_storage/models/$1"
  if [[ ! -f "$shorts_path" ]] || ! printf '%s  %s\n' "$shorts_checksum" "$shorts_path" | shasum -a 256 -c --status; then
    curl -fLsS --retry 2 "$shorts_release/$shorts_name" -o "$shorts_path.partial"
    printf '%s  %s\n' "$shorts_checksum" "$shorts_path.partial" | shasum -a 256 -c --status
    mv "$shorts_path.partial" "$shorts_path"
  fi
}
shorts_fetch_model kokoro-v1.0.int8.onnx 6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb
shorts_fetch_model voices-v1.0.bin bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d
shorts_model="$(.venv/bin/python -c 'from app.config import env; print(env.ollama_model)')"
if command -v ollama >/dev/null && ollama list >/dev/null 2>&1; then
  if ! ollama show "$shorts_model" >/dev/null 2>&1; then ollama pull "$shorts_model"; fi
else
  printf 'For trend-to-script generation, install and start Ollama, then run ollama pull %s.\n' "$shorts_model"
fi
printf 'Ready. Run scripts/start.sh and open the URL it prints.\n'
