#!/usr/bin/env bash
# Веб-интерфейс: эмуляция камеры + разметка ptpeople.
# Пример: ./web.sh plan.tif --width 1280 --height 720 --model best.rknn
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
    echo "Нет .venv, запускаю setup.sh..."
    ./setup.sh
fi

# shellcheck disable=SC1091
. .venv/bin/activate

IMAGE="${1:-plan_test.jpg}"
shift || true
exec python orthophoto_stream.py --image "$IMAGE" --output web "$@"
