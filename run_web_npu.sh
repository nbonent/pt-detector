#!/usr/bin/env bash
# Запуск веб-режима через нативный GStreamer-плагин (без sudo).
set -euo pipefail
cd "$(dirname "$0")"

exec ./gst-env.sh python3 orthophoto_stream.py \
    --image "${IMAGE:-plan_test.jpg}" \
    --output web \
    --web-port "${WEB_PORT:-8080}" \
    --width "${WIDTH:-640}" \
    --height "${HEIGHT:-640}" \
    --fps "${FPS:-0}" \
    --jpeg-quality "${JPEG_QUALITY:-75}" \
    --min-confidence "${MIN_CONFIDENCE:-0.6}" \
    --model "${MODEL:-last.rknn}" \
    --no-register-plugin \
    --plugin "ptpeople model=${MODEL:-last.rknn} drop-empty=false rknn-cores=2 confidence=${CONFIDENCE:-0.6}"
