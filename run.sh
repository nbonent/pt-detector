#!/usr/bin/env bash
# Запуск конвейера внутри виртуального окружения.
set -euo pipefail
cd "$(dirname "$0")"
# shellcheck disable=SC1091
. .venv/bin/activate
exec python run.py "$@"
