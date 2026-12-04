#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Конвертация best.pt (YOLOv8) -> best.rknn для NPU Rockchip.

Запускать НЕ на Orange Pi, а на x86-машине с Linux и установленным
`rknn-toolkit2` (пакет Rockchip, не путать с `rknn-toolkit-lite2`).
На плате нужен только runtime `librknnrt.so` + `rknn-toolkit-lite2`.

Пример:
    python3 convert_rknn.py --weights best.pt --out best.rknn \
        --platform rk3588 --video input.mp4 --calib-count 120

Если калибровочных картинок нет, скрипт нарежет кадры из input.mp4.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import cv2


def export_onnx(weights: Path, imgsz: int) -> Path:
    from ultralytics import YOLO

    onnx_path = weights.with_suffix(".onnx")
    if onnx_path.is_file():
        print(f"ONNX уже есть: {onnx_path}")
        return onnx_path

    print("Экспортирую ONNX...")
    model = YOLO(str(weights))
    exported = model.export(
        format="onnx", imgsz=imgsz, simplify=True, opset=12, dynamic=False
    )
    exported = Path(exported)
    if exported != onnx_path:
        exported.replace(onnx_path)
    print(f"ONNX: {onnx_path}")
    return onnx_path


def collect_images(args, root: Path) -> list[Path]:
    if args.calib_dir:
        directory = Path(args.calib_dir)
        images = sorted(
            path for path in directory.rglob("*")
            if path.suffix.lower() in (".jpg", ".jpeg", ".png", ".bmp")
        )
        if not images:
            raise SystemExit(f"В {directory} нет картинок")
        return images[: args.calib_count]

    video = Path(args.video)
    if not video.is_file():
        raise SystemExit(
            f"Нет --calib-dir и не найден видеофайл {video}. "
            "Укажите --calib-dir с кадрами из вашей предметной области."
        )

    out_dir = root / "calib"
    out_dir.mkdir(exist_ok=True)
    capture = cv2.VideoCapture(str(video))
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    step = max(1, total // max(1, args.calib_count)) if total else 10

    saved = []
    index = 0
    while len(saved) < args.calib_count:
        ok, frame = capture.read()
        if not ok:
            break
        if index % step == 0:
            path = out_dir / f"calib_{len(saved):04d}.jpg"
            cv2.imwrite(str(path), frame)
            saved.append(path)
        index += 1
    capture.release()

    if not saved:
        raise SystemExit(f"Не удалось нарезать кадры из {video}")
    print(f"Калибровочных кадров: {len(saved)} -> {out_dir}")
    return saved


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--weights", default="best.pt")
    parser.add_argument("--out", default="best.rknn")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--platform", default="rk3588",
                        help="rk3588 (Orange Pi 5/5B/5 Plus), rk3566 (3B), rk3568 ...")
    parser.add_argument("--calib-dir", default="",
                        help="папка с картинками для калибровки")
    parser.add_argument("--video", default="input.mp4",
                        help="видео, из которого нарезать калибровку")
    parser.add_argument("--calib-count", type=int, default=100)
    parser.add_argument("--no-quant", action="store_true",
                        help="без квантования (float, медленнее, но точнее)")
    args = parser.parse_args()

    try:
        from rknn.api import RKNN  # type: ignore
    except Exception as exc:
        raise SystemExit(
            "Не найден rknn-toolkit2. Установите его на x86 Linux:\n"
            "  pip install rknn-toolkit2\n"
            f"Ошибка: {exc}"
        )

    root = Path(__file__).resolve().parent
    weights = Path(args.weights)
    if not weights.is_file():
        raise SystemExit(f"Нет весов: {weights}")

    onnx_path = export_onnx(weights, args.imgsz)
    images = collect_images(args, root)

    dataset = root / "dataset.txt"
    dataset.write_text(
        "\n".join(str(path.resolve()) for path in images) + "\n",
        encoding="utf-8",
    )

    print("Конвертирую в RKNN...")
    rknn = RKNN(verbose=True)
    rknn.config(
        mean_values=[[0, 0, 0]],
        std_values=[[255, 255, 255]],
        target_platform=args.platform,
        quantized_dtype="w8a8",
        optimization_level=3,
    )
    if rknn.load_onnx(model=str(onnx_path)) != 0:
        raise SystemExit("rknn.load_onnx failed")
    if rknn.build(do_quantization=not args.no_quant, dataset=str(dataset)) != 0:
        raise SystemExit("rknn.build failed")
    if rknn.export_rknn(args.out) != 0:
        raise SystemExit("rknn.export_rknn failed")
    rknn.release()

    print(f"\nГотово: {args.out}")
    print("Скопируйте .rknn на плату и запустите:")
    print(f"  python3 orthophoto_stream.py --image plan.tif --model {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
