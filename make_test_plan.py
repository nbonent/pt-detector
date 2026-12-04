#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Создаёт синтетический «ортофотоплан» для проверки эмулятора без реальных данных.

    python3 make_test_plan.py --out plan_test.jpg --width 12000 --height 8000
"""

from __future__ import annotations

import argparse

import cv2
import numpy as np


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="plan_test.jpg")
    parser.add_argument("--width", type=int, default=12000)
    parser.add_argument("--height", type=int, default=8000)
    parser.add_argument("--grid", type=int, default=500)
    args = parser.parse_args()

    image = np.full((args.height, args.width, 3), 238, dtype=np.uint8)

    # Лёгкий «рельеф», чтобы при движении было видно, что картинка меняется.
    rng = np.random.default_rng(7)
    small = rng.integers(200, 245, size=(args.height // 40 + 2, args.width // 40 + 2, 3),
                         dtype=np.uint8)
    relief = cv2.resize(small, (args.width, args.height), interpolation=cv2.INTER_CUBIC)
    image = cv2.addWeighted(image, 0.65, relief, 0.35, 0)

    grid = max(50, args.grid)
    for x in range(0, args.width, grid):
        cv2.line(image, (x, 0), (x, args.height), (205, 205, 205), 2)
    for y in range(0, args.height, grid):
        cv2.line(image, (0, y), (args.width, y), (205, 205, 205), 2)

    for x in range(0, args.width, grid):
        for y in range(0, args.height, grid):
            if (x // grid + y // grid) % 2 == 0:
                continue
            color = tuple(int(v) for v in rng.integers(90, 220, size=3))
            pad = grid // 6
            cv2.rectangle(image, (x + pad, y + pad),
                          (x + grid - pad, y + grid - pad), color, -1)

    for x in range(grid, args.width, grid * 2):
        for y in range(grid, args.height, grid * 2):
            cv2.putText(image, f"{x},{y}", (x + 8, y + 28),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (40, 40, 40), 2,
                        cv2.LINE_AA)

    cv2.putText(image, "SYNTHETIC ORTHOPHOTO", (40, 80),
                cv2.FONT_HERSHEY_SIMPLEX, 2.5, (30, 30, 30), 5, cv2.LINE_AA)

    print(f"Пишу {args.out} ({args.width}x{args.height}) ...")
    ok = cv2.imwrite(args.out, image, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise SystemExit("Не удалось записать файл")
    print("Готово")


if __name__ == "__main__":
    main()
