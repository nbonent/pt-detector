#!/usr/bin/env bash
# Установка ptpeople на Ubuntu/Debian (Orange Pi 5 Pro и подобные).
set -euo pipefail
cd "$(dirname "$0")"

sudo apt update
sudo apt install -y \
    python3-venv python3-gi python3-gst-1.0 gir1.2-gst-plugins-base-1.0 \
    gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-ugly gstreamer1.0-libav

/usr/bin/python3 -m venv --system-site-packages .venv
# shellcheck disable=SC1091
. .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install 'ultralytics>=8.3,<9'

python - <<'PY'
import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst
Gst.init(None)
print("GStreamer:", Gst.version_string())
import torch, ultralytics
print("torch:", torch.__version__, "| ultralytics:", ultralytics.__version__)
PY

echo
echo "Готово. Демонстрация: ./run.sh '<pipeline>'"
