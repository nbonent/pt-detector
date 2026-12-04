"""Проверка окружения ptpeople."""
import sys
from pathlib import Path

fail = 0

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst

Gst.init(None)
print("GStreamer:", Gst.version_string())

need = ["filesrc", "decodebin", "videoconvert", "autovideosink",
        "appsink", "x264enc", "matroskamux", "fakesink"]
missing = [n for n in need if not Gst.ElementFactory.find(n)]
print("Элементы GStreamer:", "OK" if not missing else f"нет {missing}")
fail += bool(missing)

try:
    from rknnlite.api import RKNNLite  # noqa: F401
    print("rknnlite: OK (NPU-режим доступен)")
except Exception as exc:
    print("rknnlite: нет (NPU-режим недоступен):", exc)

try:
    import webui  # noqa: F401
    print("webui: OK")
except Exception as exc:
    print("webui: ОШИБКА", exc)
    fail += 1

try:
    import torch
    import ultralytics
    print("torch:", torch.__version__, "| ultralytics:", ultralytics.__version__)
except Exception as exc:
    print("torch/ultralytics: ОШИБКА", exc)
    fail += 1

model = Path("best.pt")
if model.is_file():
    try:
        from ultralytics import YOLO
        net = YOLO(str(model))
        print("best.pt:", net.task, net.names)
        if net.task != "detect" or 0 not in net.names:
            print("best.pt: ожидалась модель detect с классом 0")
            fail += 1
    except Exception as exc:
        print("best.pt: ОШИБКА", exc)
        fail += 1
else:
    print("best.pt: НЕ НАЙДЕН (положите веса рядом с run.py)")
    fail += 1

sys.exit(1 if fail else 0)
