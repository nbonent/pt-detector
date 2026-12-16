#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
orthophoto_stream.py
====================

Эмулятор видеопотока с камеры по большому ортофотоплану.

Идея:
  * большой ортофотоплан читается лениво (pyvips / rasterio / OpenCV / PIL);
  * по нему плавно движется окно размером с кадр (серпантин, сглаженные
    повороты, опциональная «дрожь» камеры);
  * кадры с постоянным FPS подаются в GStreamer через appsrc;
  * «сырой» поток и поток после плагина ptpeople уходят в веб-интерфейс
    (MJPEG) или в окна GStreamer.

По умолчанию используется веб-режим: откройте http://<ip-платы>:8080/
и увидите два потока — эмуляцию камеры и разметку ptpeople.

Примеры:
    # веб-интерфейс + ptpeople на CPU
    python3 orthophoto_stream.py --image plan.tif --model best.pt

    # веб-интерфейс + ptpeople на NPU
    python3 orthophoto_stream.py --image plan.tif --model best.rknn

    # окна GStreamer вместо браузера
    python3 orthophoto_stream.py --image plan.tif --output windows

    # RKNN-инференс напрямую из Python (без GStreamer-плагина)
    python3 orthophoto_stream.py --image plan.tif \
        --annotator rknn --rknn-model best.rknn

Зависимости: python3-gi, gstreamer1.0-*, numpy, opencv-python;
желательно pyvips (libvips) или rasterio для очень больших TIFF.
"""

from __future__ import annotations

import argparse
import math
import os
import queue
import signal
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# Python 3.8 (Ubuntu 20.04 на Orange Pi) ещё не знает BooleanOptionalAction.
if not hasattr(argparse, "BooleanOptionalAction"):
    class BooleanOptionalAction(argparse.Action):
        def __init__(self, option_strings, dest, default=None, type=None,
                     choices=None, required=False, help=None, metavar=None):
            opts = []
            for option_string in option_strings:
                opts.append(option_string)
                if option_string.startswith("--"):
                    opts.append("--no-" + option_string[2:])
            if help is not None and default is not None and default is not argparse.SUPPRESS:
                help += " (default: %(default)s)"
            super().__init__(option_strings=opts, dest=dest, nargs=0,
                             default=default, type=type, choices=choices,
                             required=required, help=help, metavar=metavar)

        def __call__(self, parser, namespace, values, option_string=None):
            setattr(namespace, self.dest, not option_string.startswith("--no-"))

        def format_usage(self):
            return " | ".join(self.option_strings)

    argparse.BooleanOptionalAction = BooleanOptionalAction

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover - OpenCV нужен почти всегда
    cv2 = None

try:
    import gi

    gi.require_version("Gst", "1.0")
    gi.require_version("GstVideo", "1.0")
    from gi.repository import GLib, Gst, GstVideo
except Exception as exc:  # pragma: no cover
    print(
        "Не удалось импортировать GStreamer (python3-gi).\n"
        "Установите: sudo apt install python3-gi gir1.2-gstreamer-1.0 "
        "gir1.2-gst-plugins-base-1.0\n"
        f"Ошибка: {exc}",
        file=sys.stderr,
    )
    raise


# ---------------------------------------------------------------------------
# Источники изображения
# ---------------------------------------------------------------------------


def _clamp(value: float, low: float, high: float) -> float:
    if high < low:
        return low
    return low if value < low else high if value > high else value


class ImageSource:
    """Общий интерфейс: прочитать окно и вернуть BGR-кадр нужного размера."""

    name = "base"
    width = 0
    height = 0

    def read(self, x: float, y: float, w: int, h: int,
             out_w: int, out_h: int) -> np.ndarray:
        raise NotImplementedError

    def close(self) -> None:
        pass


class VipsSource(ImageSource):
    """libvips: ленивое чтение тайлов, лучший вариант для огромных TIFF."""

    name = "pyvips"

    def __init__(self, path: str) -> None:
        import pyvips  # type: ignore

        self._vips = pyvips
        # access="random" отключает последовательный стриминг и разрешает crop.
        self._img = pyvips.Image.new_from_file(path, access="random")
        self.width = int(self._img.width)
        self.height = int(self._img.height)

    def read(self, x, y, w, h, out_w, out_h):
        w = max(1, min(int(w), self.width))
        h = max(1, min(int(h), self.height))
        x0 = int(round(_clamp(x, 0, self.width - w)))
        y0 = int(round(_clamp(y, 0, self.height - h)))

        region = self._img.crop(x0, y0, w, h)
        if region.width != out_w or region.height != out_h:
            region = region.resize(
                out_w / region.width, vscale=out_h / region.height
            )

        data = region.write_to_memory()
        arr = np.ndarray(
            shape=(region.height, region.width, region.bands),
            dtype=np.uint8,
            buffer=data,
        )
        if region.bands >= 3:
            arr = arr[..., :3][..., ::-1]  # RGB -> BGR
        else:
            arr = cv2.cvtColor(arr[..., 0], cv2.COLOR_GRAY2BGR)

        if arr.shape[1] != out_w or arr.shape[0] != out_h:
            arr = cv2.resize(arr, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
        return np.ascontiguousarray(arr)


class RasterioSource(ImageSource):
    """rasterio/GDAL: хорошо для GeoTIFF, умеет читать уменьшенные окна."""

    name = "rasterio"

    def __init__(self, path: str) -> None:
        import rasterio  # type: ignore
        from rasterio.enums import Resampling  # noqa: F401

        self._rasterio = rasterio
        self._ds = rasterio.open(path)
        self.width = int(self._ds.width)
        self.height = int(self._ds.height)
        self._bands = min(3, int(self._ds.count))

    def read(self, x, y, w, h, out_w, out_h):
        from rasterio.enums import Resampling
        from rasterio.windows import Window

        w = max(1, min(int(w), self.width))
        h = max(1, min(int(h), self.height))
        x0 = int(round(_clamp(x, 0, self.width - w)))
        y0 = int(round(_clamp(y, 0, self.height - h)))

        indexes = list(range(1, self._bands + 1))
        data = self._ds.read(
            indexes=indexes,
            window=Window(x0, y0, w, h),
            out_shape=(len(indexes), out_h, out_w),
            resampling=Resampling.bilinear,
        )
        if data.shape[0] == 1:
            arr = cv2.cvtColor(data[0], cv2.COLOR_GRAY2BGR)
        else:
            arr = np.transpose(data[:3], (1, 2, 0))[..., ::-1]
        return np.ascontiguousarray(arr)

    def close(self) -> None:
        try:
            self._ds.close()
        except Exception:
            pass


class Cv2Source(ImageSource):
    """OpenCV: просто, но изображение целиком лежит в RAM."""

    name = "opencv"

    def __init__(self, path: str, max_side: int = 0) -> None:
        if cv2 is None:
            raise RuntimeError("OpenCV не установлен")
        img = cv2.imread(path, cv2.IMREAD_COLOR)
        if img is None:
            raise RuntimeError(f"OpenCV не смог открыть файл: {path}")
        if max_side and max(img.shape[:2]) > max_side:
            scale = max_side / float(max(img.shape[:2]))
            img = cv2.resize(
                img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
            )
        self._img = img
        self.height, self.width = img.shape[:2]

    def read(self, x, y, w, h, out_w, out_h):
        w = max(1, min(int(w), self.width))
        h = max(1, min(int(h), self.height))
        x0 = int(round(_clamp(x, 0, self.width - w)))
        y0 = int(round(_clamp(y, 0, self.height - h)))

        crop = self._img[y0:y0 + h, x0:x0 + w]
        if crop.shape[1] != out_w or crop.shape[0] != out_h:
            crop = cv2.resize(crop, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
        return crop


class PilSource(ImageSource):
    """Pillow: резервный вариант, если нет ни vips, ни rasterio, ни OpenCV."""

    name = "pillow"

    def __init__(self, path: str) -> None:
        from PIL import Image  # type: ignore

        self._Image = Image
        self._img = Image.open(path).convert("RGB")
        self.width, self.height = self._img.size

    def read(self, x, y, w, h, out_w, out_h):
        w = max(1, min(int(w), self.width))
        h = max(1, min(int(h), self.height))
        x0 = int(round(_clamp(x, 0, self.width - w)))
        y0 = int(round(_clamp(y, 0, self.height - h)))

        crop = self._img.crop((x0, y0, x0 + w, y0 + h))
        if crop.size != (out_w, out_h):
            crop = crop.resize((out_w, out_h), self._Image.BILINEAR)
        arr = np.asarray(crop)[..., ::-1]
        return np.ascontiguousarray(arr)


def open_source(path: str, backend: str = "auto", max_side: int = 0) -> ImageSource:
    """Выбирает бэкенд: pyvips -> rasterio -> OpenCV -> Pillow."""
    errors = []

    def try_backend(name: str):
        if backend not in ("auto", name):
            return None
        try:
            if name == "vips":
                return VipsSource(path)
            if name == "rasterio":
                return RasterioSource(path)
            if name == "cv2":
                return Cv2Source(path, max_side=max_side)
            if name == "pil":
                return PilSource(path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
            if backend == name:
                raise
        return None

    for candidate in ("vips", "rasterio", "cv2", "pil"):
        src = try_backend(candidate)
        if src is not None:
            return src

    details = "\n  ".join(errors) if errors else "нет доступных бэкендов"
    raise RuntimeError(f"Не удалось открыть изображение {path!r}:\n  {details}")


# ---------------------------------------------------------------------------
# Траектория обзора
# ---------------------------------------------------------------------------


def _gaussian_smooth(points: np.ndarray, sigma: float,
                     periodic: bool = False) -> np.ndarray:
    """Сглаживает полилинию, чтобы повороты серпантина были плавными."""
    if sigma <= 0 or len(points) < 3:
        return points
    mode = "wrap" if periodic else "nearest"
    try:
        from scipy.ndimage import gaussian_filter1d  # type: ignore

        out = points.copy()
        out[:, 0] = gaussian_filter1d(out[:, 0], sigma, mode=mode)
        out[:, 1] = gaussian_filter1d(out[:, 1], sigma, mode=mode)
        return out
    except Exception:
        radius = max(1, int(sigma * 3))
        kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
        kernel /= kernel.sum()
        out = np.empty_like(points)
        pad_mode = "wrap" if periodic else "edge"
        for axis in range(2):
            padded = np.pad(points[:, axis], (radius, radius), mode=pad_mode)
            out[:, axis] = np.convolve(padded, kernel, mode="valid")
        return out


class PanPath:
    """Серпантин по всему плану с постоянной скоростью и сглаженными углами."""

    def __init__(
        self,
        image_w: int,
        image_h: int,
        view_w: int,
        view_h: int,
        duration_s: float,
        overlap: float = 0.15,
        turn_smooth: float = 40.0,
        shake: float = 0.0,
        loop_mode: str = "pingpong",
    ) -> None:
        self.image_w = image_w
        self.image_h = image_h
        self.view_w = max(1, min(view_w, image_w))
        self.view_h = max(1, min(view_h, image_h))
        self.shake = max(0.0, shake)
        self.loop_mode = loop_mode

        max_x = max(0.0, image_w - self.view_w)
        max_y = max(0.0, image_h - self.view_h)
        step_y = max(1.0, self.view_h * (1.0 - _clamp(overlap, 0.0, 0.95)))

        rows = []
        y = 0.0
        direction = 1
        # Не раздуваем траекторию на гигантских планах: шаг сэмплирования
        # растёт вместе с размером изображения.
        sample_step = max(1.0, max(image_w, image_h) / 20000.0)
        while True:
            x_start, x_end = (0.0, max_x) if direction > 0 else (max_x, 0.0)
            count = max(2, int(abs(x_end - x_start) / sample_step) + 1)
            xs = np.linspace(x_start, x_end, count)
            ys = np.full(count, y, dtype=np.float64)
            rows.append(np.stack([xs, ys], axis=1))
            if y >= max_y - 1e-6:
                break
            y = min(max_y, y + step_y)
            direction *= -1

        points = np.concatenate(rows, axis=0)

        if loop_mode == "loop" and len(points) > 2:
            # Замыкаем серпантин плавным возвратом к началу, чтобы не было
            # телепорта на стыке цикла.
            start = points[0].copy()
            end = points[-1]
            distance = float(np.linalg.norm(end - start))
            count = max(2, int(distance / sample_step) + 1)
            return_leg = np.linspace(end, start, count)[1:]
            points = np.concatenate([points, return_leg], axis=0)
            points = points[:-1]  # убираем дубликат стартовой точки
            points = _gaussian_smooth(points, turn_smooth, periodic=True)
            points = np.concatenate([points, points[:1]], axis=0)
        else:
            points = _gaussian_smooth(points, turn_smooth)

        distances = np.linalg.norm(np.diff(points, axis=0), axis=1)
        self._cum = np.concatenate([[0.0], np.cumsum(distances)])
        self._points = points
        self.length = float(self._cum[-1])
        self.speed = self.length / max(0.1, duration_s) if self.length > 0 else 0.0

    def at(self, t: float, distance_offset: float = 0.0) -> tuple[float, float]:
        if self.length <= 1e-9:
            return 0.0, 0.0
        distance = self.speed * max(0.0, t) + distance_offset
        if self.loop_mode == "pingpong":
            # Идём вперёд, затем назад по той же траектории: позиция
            # непрерывна, нет телепорта в начало плана.
            cycle = 2.0 * self.length
            distance = distance % cycle
            if distance > self.length:
                distance = cycle - distance
        elif self.loop_mode == "once":
            distance = min(distance, self.length)
        else:  # loop
            distance = distance % self.length

        x = float(np.interp(distance, self._cum, self._points[:, 0]))
        y = float(np.interp(distance, self._cum, self._points[:, 1]))

        if self.shake:
            x += self.shake * (
                0.6 * math.sin(t * 0.9) + 0.4 * math.sin(t * 2.3 + 1.7)
            )
            y += self.shake * (
                0.6 * math.cos(t * 0.7 + 0.4) + 0.4 * math.sin(t * 1.9 + 0.3)
            )

        x = _clamp(x, 0.0, max(0.0, self.image_w - self.view_w))
        y = _clamp(y, 0.0, max(0.0, self.image_h - self.view_h))
        return x, y

    def nearest_distance(self, x: float, y: float) -> float:
        """Return the closest point on the automatic route to an image position."""
        delta = self._points[:, :2] - np.array([x, y], dtype=np.float64)
        index = int(np.argmin(np.einsum("ij,ij->i", delta, delta)))
        return float(self._cum[index])


class FrameGenerator:
    def __init__(self, source: ImageSource, args: argparse.Namespace) -> None:
        self.source = source
        self.out_w = int(args.width)
        self.out_h = int(args.height)
        self.zoom = max(0.1, float(args.zoom))

        view_w = max(2, int(round(self.out_w / self.zoom)))
        view_h = max(2, int(round(self.out_h / self.zoom)))
        self.view_w = min(view_w, source.width)
        self.view_h = min(view_h, source.height)

        self.path = PanPath(
            source.width,
            source.height,
            self.view_w,
            self.view_h,
            duration_s=args.duration,
            overlap=args.overlap,
            turn_smooth=args.turn_smooth,
            shake=args.shake,
            loop_mode=args.loop_mode,
        )

    def render(self, t: float) -> np.ndarray:
        x, y = self.path.at(t)
        return self.render_at(x, y)

    def render_at(self, x: float, y: float) -> np.ndarray:
        x = _clamp(x, 0.0, max(0.0, self.source.width - self.view_w))
        y = _clamp(y, 0.0, max(0.0, self.source.height - self.view_h))
        return self.source.read(
            x, y, self.view_w, self.view_h, self.out_w, self.out_h
        )


class CameraController:
    """Thread-safe auto/manual camera state shared with the web controls."""

    DIRECTIONS = {"left", "right", "up", "down"}

    def __init__(self, generator: FrameGenerator) -> None:
        self.generator = generator
        self._lock = threading.Lock()
        self._mode = "auto"
        self._auto_started_at = time.perf_counter()
        self._auto_distance = 0.0
        self._manual_x = 0.0
        self._manual_y = 0.0

    def _auto_position(self, t: float) -> tuple[float, float]:
        elapsed = max(0.0, t - self._auto_started_at)
        return self.generator.path.at(elapsed, self._auto_distance)

    def set_mode(self, mode: str, t: float) -> dict:
        if mode not in ("auto", "manual"):
            raise ValueError("mode must be 'auto' or 'manual'")
        with self._lock:
            if mode != self._mode:
                if mode == "manual":
                    self._manual_x, self._manual_y = self._auto_position(t)
                else:
                    self._auto_distance = self.generator.path.nearest_distance(
                        self._manual_x, self._manual_y
                    )
                    self._auto_started_at = t
                self._mode = mode
            return self._state_locked(t)

    def move(self, direction: str, t: float) -> dict:
        if direction not in self.DIRECTIONS:
            raise ValueError("direction must be left, right, up, or down")
        with self._lock:
            if self._mode == "auto":
                self._manual_x, self._manual_y = self._auto_position(t)
                self._mode = "manual"

            step_x = max(1.0, self.generator.view_w * 0.12)
            step_y = max(1.0, self.generator.view_h * 0.12)
            if direction == "left":
                self._manual_x -= step_x
            elif direction == "right":
                self._manual_x += step_x
            elif direction == "up":
                self._manual_y -= step_y
            else:
                self._manual_y += step_y
            self._manual_x = _clamp(
                self._manual_x, 0.0,
                max(0.0, self.generator.source.width - self.generator.view_w),
            )
            self._manual_y = _clamp(
                self._manual_y, 0.0,
                max(0.0, self.generator.source.height - self.generator.view_h),
            )
            return self._state_locked(t)

    def state(self, t: float) -> dict:
        with self._lock:
            return self._state_locked(t)

    def position(self, t: float) -> tuple[float, float]:
        with self._lock:
            if self._mode == "auto":
                return self._auto_position(t)
            return self._manual_x, self._manual_y

    def render(self, t: float) -> np.ndarray:
        frame, _, _ = self.render_with_position(t)
        return frame

    def render_with_position(self, t: float) -> tuple[np.ndarray, float, float]:
        x, y = self.position(t)
        return self.generator.render_at(x, y), x, y

    def _state_locked(self, t: float) -> dict:
        if self._mode == "auto":
            x, y = self._auto_position(t)
        else:
            x, y = self._manual_x, self._manual_y
        return {
            "mode": self._mode,
            "x": round(x, 1),
            "y": round(y, 1),
            "image_width": self.generator.source.width,
            "image_height": self.generator.source.height,
            "view_width": self.generator.view_w,
            "view_height": self.generator.view_h,
            "max_x": max(0, self.generator.source.width - self.generator.view_w),
            "max_y": max(0, self.generator.source.height - self.generator.view_h),
            "step_x": max(1, round(self.generator.view_w * 0.12)),
            "step_y": max(1, round(self.generator.view_h * 0.12)),
        }


def make_map_thumbnail(source: ImageSource) -> bytes:
    """Encode a small one-time preview; keep the full image for processing."""
    if cv2 is None:
        raise RuntimeError("OpenCV is required to encode the mini-map")
    max_width, max_height = 320, 240
    scale = min(max_width / source.width, max_height / source.height, 1.0)
    map_width = max(1, int(round(source.width * scale)))
    map_height = max(1, int(round(source.height * scale)))
    thumbnail = source.read(
        0, 0, source.width, source.height, map_width, map_height
    )
    ok, encoded = cv2.imencode(
        ".jpg", thumbnail, [int(cv2.IMWRITE_JPEG_QUALITY), 55]
    )
    if not ok:
        raise RuntimeError("Failed to encode mini-map thumbnail")
    return encoded.tobytes()


# ---------------------------------------------------------------------------
# GStreamer
# ---------------------------------------------------------------------------


def caps_string(args: argparse.Namespace) -> str:
    caps = (
        "video/x-raw,format=BGR,"
        f"width={args.width},height={args.height}"
    )
    # fps=0 leaves the framerate unspecified: buffers are pushed as soon as
    # the producer can render them, with PTS carrying the actual timing.
    if args.fps > 0:
        caps += f",framerate={args.fps}/1"
    return caps


def _label_fragment(text: str) -> str:
    return (
        f'! textoverlay text="{text}" valignment=top halignment=left '
        f'font-desc="Sans 16" ! videoconvert '
    )


def _appsink(name: str) -> str:
    return (
        f"appsink name={name}_sink emit-signals=false sync=false "
        "max-buffers=1 drop=true caps=video/x-raw,format=BGR"
    )


def _output_tail(args: argparse.Namespace, name: str, sink: str) -> str:
    """Хвост pipeline: окно, веб, или и то и другое через tee."""
    windows = args.output in ("windows", "both")
    web = args.output in ("web", "both")

    if windows and web:
        return (
            f"! tee name={name}_tee "
            f"{name}_tee. ! queue max-size-buffers=2 leaky=downstream ! {sink} "
            f"{name}_tee. ! queue max-size-buffers=2 leaky=downstream ! {_appsink(name)}"
        )
    if windows:
        return f"! {sink}"
    return f"! {_appsink(name)}"


def build_raw_pipeline(args: argparse.Namespace, caps: str) -> str:
    label = ""
    if args.labels and args.output in ("windows", "both"):
        label = _label_fragment("RAW / emulated camera")
    return (
        "appsrc name=src is-live=true format=time do-timestamp=false "
        f"block=true max-bytes=4000000 caps={caps} "
        "! queue max-size-buffers=2 leaky=downstream "
        f"! videoconvert {label}{_output_tail(args, 'raw', args.sink)}"
    )


def build_annotated_pipeline(args: argparse.Namespace, caps: str) -> str:
    sink = args.annotated_sink or args.sink
    label = ""
    if args.labels and args.output in ("windows", "both"):
        label = _label_fragment("PLUGIN OUTPUT")

    if args.annotator == "plugin" and args.plugin:
        if args.plugin_caps:
            chain = (
                f"capsfilter caps={args.plugin_caps} "
                f"! {args.plugin} ! videoconvert"
            )
        else:
            chain = f"{args.plugin} ! videoconvert"
    else:
        chain = "identity"

    return (
        "appsrc name=src is-live=true format=time do-timestamp=false "
        f"block=true max-bytes=4000000 caps={caps} "
        # Backpressure here propagates to appsrc and then to the frame
        # producer. A leaky queue let appsrc accept frames faster than the NPU
        # could process them, wasting CPU on frames that were immediately lost.
        "! queue max-size-buffers=2 "
        f"! videoconvert ! {chain} {label}{_output_tail(args, 'annotated', sink)}"
    )


class GstOutput:
    """Один appsrc -> sink/appsink. Каждый выход живёт в своём pipeline."""

    def __init__(self, description: str, title: str, name: str,
                 web: bool = False) -> None:
        self.title = title
        self.pipeline = Gst.parse_launch(description)
        self.appsrc = self.pipeline.get_by_name("src")
        if self.appsrc is None:
            raise RuntimeError(f"[{title}] в pipeline нет appsrc name=src")

        self.appsink = None
        if web:
            self.appsink = self.pipeline.get_by_name(f"{name}_sink")
            if self.appsink is None:
                raise RuntimeError(f"[{title}] в pipeline нет appsink name={name}_sink")

        self.pipeline.set_state(Gst.State.PLAYING)

    def push(self, frame: np.ndarray, pts_ns: int, duration_ns: int):
        buffer = Gst.Buffer.new_wrapped(frame.tobytes())
        buffer.pts = pts_ns
        buffer.duration = duration_ns
        return self.appsrc.emit("push-buffer", buffer)

    def eos(self) -> None:
        try:
            self.appsrc.emit("end-of-stream")
        except Exception:
            pass

    def stop(self) -> None:
        self.pipeline.set_state(Gst.State.NULL)


class WebPuller(threading.Thread):
    """Тянет BGR-кадры из appsink и публикует JPEG в веб-хаб."""

    def __init__(self, appsink, hub, name: str, width: int, height: int,
                 quality: int, stop: threading.Event) -> None:
        super().__init__(name=f"web-{name}", daemon=True)
        self.appsink = appsink
        self.hub = hub
        self.stream_name = name
        self.width = width
        self.height = height
        self.quality = quality
        self.stop_event = stop

    def run(self) -> None:
        while not self.stop_event.is_set():
            sample = self.appsink.emit("try-pull-sample", Gst.SECOND)
            if sample is None:
                continue

            buffer = sample.get_buffer()
            ok, info = buffer.map(Gst.MapFlags.READ)
            if not ok:
                continue

            payload = None
            try:
                meta = GstVideo.buffer_get_video_meta(buffer)
                if meta is not None:
                    offset = meta.offset[0]
                    stride = meta.stride[0]
                    frame = np.ndarray(
                        (self.height, self.width, 3),
                        np.uint8,
                        buffer=info.data,
                        offset=offset,
                        strides=(stride, 3, 1),
                    )
                else:
                    frame = np.frombuffer(
                        info.data, np.uint8,
                        count=self.width * self.height * 3,
                    ).reshape(self.height, self.width, 3)

                if frame.strides[0] != self.width * 3:
                    frame = np.ascontiguousarray(frame)

                ok, encoded = cv2.imencode(
                    ".jpg", frame,
                    [int(cv2.IMWRITE_JPEG_QUALITY), int(self.quality)],
                )
                if ok:
                    payload = encoded.tobytes()
            except Exception as exc:  # noqa: BLE001
                print(f"[web:{self.stream_name}] {exc}", file=sys.stderr)
            finally:
                buffer.unmap(info)

            if payload is not None:
                self.hub.publish(self.stream_name, payload)


def register_ptpeople() -> bool:
    """Регистрирует ptpeople в текущем процессе (как run.py)."""
    root = Path(__file__).resolve().parent
    for path in (str(root), str(root / "plugins" / "python")):
        if path not in sys.path:
            sys.path.insert(0, path)

    if Gst.ElementFactory.find("ptpeople") is not None:
        return True

    try:
        from ptpeople import PtPeople
    except Exception as exc:  # noqa: BLE001
        print(f"[ptpeople] импорт не удался: {exc}", file=sys.stderr)
        return False

    if not Gst.Element.register(None, "ptpeople", Gst.Rank.NONE, PtPeople):
        print("[ptpeople] Gst.Element.register вернул False", file=sys.stderr)
        return False
    return True


def attach_bus(pipeline: Gst.Pipeline, loop: GLib.MainLoop, title: str,
               on_detection=None) -> None:
    bus = pipeline.get_bus()
    bus.add_signal_watch()

    def on_message(_bus, message):
        mtype = message.type
        if mtype == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            print(f"[{title}] ERROR: {error.message}\n{debug or ''}", file=sys.stderr)
            loop.quit()
        elif mtype == Gst.MessageType.EOS:
            print(f"[{title}] EOS")
            loop.quit()
        elif mtype == Gst.MessageType.WARNING:
            warning, _ = message.parse_warning()
            print(f"[{title}] WARNING: {warning.message}", file=sys.stderr)
        elif mtype == Gst.MessageType.ELEMENT and on_detection is not None:
            structure = message.get_structure()
            if structure is not None and structure.get_name() == "ptpeople-detections":
                try:
                    on_detection(
                        int(structure.get_value("pts")),
                        structure.get_value("boxes"),
                    )
                except Exception as exc:  # noqa: BLE001
                    print(f"[{title}] ошибка списка людей: {exc}", file=sys.stderr)

    bus.connect("message", on_message)


def validate_plugin(plugin: str) -> None:
    name = plugin.strip().split()[0] if plugin.strip() else ""
    if not name:
        raise SystemExit("Пустой --plugin")
    if Gst.ElementFactory.find(name) is None:
        raise SystemExit(
            f"GStreamer-элемент {name!r} не найден.\n"
            "Проверьте GST_PLUGIN_PATH / GST_PLUGIN_SYSTEM_PATH и "
            f"вывод `gst-inspect-1.0 {name}`."
        )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Эмулятор камеры по ортофотоплану + вывод размеченного потока.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    src = parser.add_argument_group("Источник и движение")
    src.add_argument("--image", required=True, help="ортофотоплан (TIFF/JPEG/PNG)")
    src.add_argument("--backend", choices=["auto", "vips", "rasterio", "cv2", "pil"],
                     default="auto", help="чем читать изображение")
    src.add_argument("--max-side", type=int, default=0,
                     help="для OpenCV: уменьшить большую сторону до N px (0 = не менять)")
    src.add_argument("--width", type=int, default=1280, help="ширина кадра")
    src.add_argument("--height", type=int, default=720, help="высота кадра")
    src.add_argument(
        "--fps", type=int, default=30,
        help="частота кадров; 0 = без ограничения, скорость задаёт обработка",
    )
    src.add_argument("--duration", type=float, default=120.0,
                     help="секунд на полный проход плана")
    src.add_argument("--overlap", type=float, default=0.15,
                     help="перекрытие соседних полос (0..0.9)")
    src.add_argument("--zoom", type=float, default=1.0,
                     help=">1 — ближе, <1 — шире")
    src.add_argument("--shake", type=float, default=0.0,
                     help="амплитуда «дрожания» камеры, px")
    src.add_argument("--turn-smooth", type=float, default=40.0,
                     help="радиус сглаживания поворотов, px")
    src.add_argument("--loop-mode", choices=["pingpong", "loop", "once"],
                     default="pingpong",
                     help="pingpong = туда-обратно, loop = замкнутый цикл "
                          "с плавным возвратом, once = один проход и стоп")

    gst = parser.add_argument_group("GStreamer")
    gst.add_argument("--sink", default="autovideosink",
                     help="sink, можно с параметрами, напр. 'autovideosink sync=false'")
    gst.add_argument("--annotated-sink", default="",
                     help="отдельный sink для размеченного окна")
    gst.add_argument("--raw-window", "--raw-stream", action=argparse.BooleanOptionalAction,
                     default=True, dest="raw_window", help="показывать сырой поток")
    gst.add_argument("--annotated-window", "--annotated-stream",
                     action=argparse.BooleanOptionalAction, default=True,
                     dest="annotated_window", help="показывать размеченный поток")
    gst.add_argument("--labels", action="store_true",
                     help="подписывать окна через textoverlay")

    out = parser.add_argument_group("Вывод")
    out.add_argument("--output", choices=["web", "windows", "both"], default="web",
                     help="web = браузер (MJPEG), windows = окна GStreamer, both = и то и другое")
    out.add_argument("--web-host", default="0.0.0.0",
                     help="адрес веб-сервера (0.0.0.0 = доступен по сети)")
    out.add_argument("--web-port", type=int, default=8080, help="порт веб-сервера")
    out.add_argument("--jpeg-quality", type=int, default=80,
                     help="качество JPEG для веб-потока, 1..100")

    ann = parser.add_argument_group("Разметка")
    ann.add_argument("--annotator", choices=["auto", "plugin", "rknn", "none"],
                     default="auto",
                     help="plugin = GStreamer-элемент ptpeople, rknn = NPU из Python")
    ann.add_argument("--model", default="best.pt",
                     help="веса ptpeople: .pt (CPU) или .rknn (NPU)")
    ann.add_argument("--register-plugin", action=argparse.BooleanOptionalAction,
                     default=True,
                     help="регистрировать ptpeople в текущем процессе")
    ann.add_argument("--drop-empty", action=argparse.BooleanOptionalAction,
                     default=False,
                     help="ptpeople: отбрасывать кадры без людей (для веба лучше false)")
    ann.add_argument("--plugin", default="",
                     help="элемент с параметрами: 'myplugin model=... threshold=0.4'")
    ann.add_argument("--plugin-caps", default="",
                     help="capsfilter перед плагином, напр. video/x-raw,format=RGB")
    ann.add_argument("--min-confidence", type=float, default=0.6,
                     help="минимальная уверенность (0..1) для записи в веб-список "
                          "людей; слабее — считаем ложным срабатыванием")

    npu = parser.add_argument_group("RKNN (--annotator rknn)")
    npu.add_argument("--rknn-model", default="", help="путь к .rknn")
    npu.add_argument("--rknn-labels", default="", help="файл классов, по одному в строке")
    npu.add_argument("--rknn-size", type=int, default=640, help="вход модели")
    npu.add_argument("--rknn-conf", type=float, default=0.6)
    npu.add_argument("--rknn-iou", type=float, default=0.45)
    npu.add_argument("--rknn-cores", default="auto",
                     help="auto | 0 | 1 | 2 | 0_1_2")
    npu.add_argument("--rknn-layout", choices=["nhwc", "nchw"], default="nhwc")
    npu.add_argument("--rknn-norm", choices=["none", "255", "mean_std"],
                     default="none", help="нормализация входа в Python")
    npu.add_argument("--rknn-mean", default="0,0,0")
    npu.add_argument("--rknn-std", default="255,255,255")

    parser.add_argument("--stats", type=float, default=5.0,
                        help="период печати статистики, сек (0 = выкл.)")
    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# Загрузка своего снимка и перезапуск процесса (для веб-панели)
# ---------------------------------------------------------------------------

UPLOADS_DIR = Path(__file__).resolve().parent / "uploads"
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_SIDE = 12000
UPLOAD_KEEP = 5


def _safe_stem(filename: str) -> str:
    stem = Path(filename or "").stem.lower()
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in stem)
    return (cleaned.strip("-") or "plan")[:40]


def _prune_uploads(keep: Path) -> None:
    try:
        files = sorted(
            UPLOADS_DIR.glob("*.jpg"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for old in files[UPLOAD_KEEP:]:
        if old == keep:
            continue
        try:
            old.unlink()
        except OSError:
            pass


def save_uploaded_plan(data: bytes, filename: str) -> dict:
    """Проверяет снимок из браузера и кладёт его в uploads/ как JPEG."""
    if cv2 is None:
        raise ValueError("OpenCV недоступен: нечем проверить изображение")
    if not data:
        raise ValueError("пустой файл")
    if len(data) > MAX_UPLOAD_BYTES:
        limit_mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        raise ValueError(f"файл больше {limit_mb} МБ")
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("не удалось прочитать изображение (нужен JPEG/PNG/TIFF)")
    height, width = image.shape[:2]
    if max(width, height) > MAX_UPLOAD_SIDE:
        raise ValueError(
            f"слишком большой снимок: {width}x{height}, "
            f"максимум {MAX_UPLOAD_SIDE} px по стороне"
        )
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    target = UPLOADS_DIR / f"{_safe_stem(filename)}-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
    if not cv2.imwrite(
        str(target), image, [int(cv2.IMWRITE_JPEG_QUALITY), 92]
    ):
        raise ValueError("не удалось сохранить снимок")
    _prune_uploads(keep=target)
    return {
        "ok": True,
        "path": str(target),
        "name": target.name,
        "width": width,
        "height": height,
    }


def _argv_with_image(argv: list, image: str) -> list:
    """Возвращает argv с подменённым --image (поддерживает обе формы записи)."""
    result: list = []
    replaced = False
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == "--image" and index + 1 < len(argv):
            result.extend(["--image", image])
            replaced = True
            index += 2
            continue
        if item.startswith("--image="):
            result.append("--image=" + image)
            replaced = True
            index += 1
            continue
        result.append(item)
        index += 1
    if not replaced:
        result.extend(["--image", image])
    return result


def _exec_self(image: Optional[str]) -> None:
    """Перезапускает процесс тем же интерпретатором: env и mount-namespace
    (подмена librknnrt.so через unshare) сохраняются."""
    argv = list(sys.argv)
    if image:
        argv = _argv_with_image(argv, image)
    script = os.path.abspath(argv[0])
    print(f"[restart] {' '.join([script] + argv[1:])}", flush=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, script, *argv[1:]])


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.width < 16 or args.height < 16:
        raise SystemExit("--width/--height слишком малы")
    if args.fps < 0:
        raise SystemExit("--fps должен быть >= 0 (0 = без ограничения)")
    if not 0.0 <= args.min_confidence <= 1.0:
        raise SystemExit("--min-confidence должен быть в диапазоне 0..1")

    # Если модель указана относительно, но запуск идёт из другой папки,
    # ищем её рядом со скриптом (best.pt / best.rknn лежат в корне проекта).
    model_path = Path(args.model)
    if args.model and not model_path.is_absolute() and not model_path.exists():
        candidate = Path(__file__).resolve().parent / model_path
        if candidate.exists():
            args.model = str(candidate)

    Gst.init(None)

    registered = False
    if args.register_plugin:
        registered = register_ptpeople()

    if args.annotator == "auto":
        if args.plugin:
            args.annotator = "plugin"
        elif args.rknn_model:
            args.annotator = "rknn"
        elif registered:
            args.plugin = (
                f"ptpeople model={args.model} "
                f"drop-empty={'true' if args.drop_empty else 'false'}"
            )
            args.annotator = "plugin"
        else:
            args.annotator = "none"
    elif args.annotator == "plugin" and not args.plugin:
        if not registered:
            raise SystemExit(
                "ptpeople не зарегистрирован. Укажите --plugin ... или "
                "проверьте plugins/python/ptpeople.py"
            )
        args.plugin = (
            f"ptpeople model={args.model} "
            f"drop-empty={'true' if args.drop_empty else 'false'}"
        )

    if args.annotator == "plugin":
        if not args.plugin:
            raise SystemExit("--annotator plugin требует --plugin")
        validate_plugin(args.plugin)
    elif args.annotator == "rknn":
        if not args.rknn_model:
            raise SystemExit("--annotator rknn требует --rknn-model")

    print(f"Открываю {args.image} ...", flush=True)
    source = open_source(args.image, args.backend, args.max_side)
    print(f"Источник: {source.width}x{source.height}, бэкенд {source.name}", flush=True)

    generator = FrameGenerator(source, args)
    camera = CameraController(generator)
    print(
        f"Окно {generator.view_w}x{generator.view_h} -> {args.width}x{args.height}, "
        f"путь {generator.path.length:.0f} px, "
        f"скорость {generator.path.speed:.1f} px/s",
        flush=True,
    )

    caps = caps_string(args)
    loop = GLib.MainLoop()
    stop = threading.Event()

    web_enabled = args.output in ("web", "both")
    hub = None
    server = None
    people_tracker = None
    restart_state = {"pending": False, "image": None}

    def request_restart(image: Optional[str] = None) -> None:
        """Ставит перезапуск: штатно гасит поток, затем execv в main()."""
        if restart_state["pending"]:
            return
        restart_state["pending"] = True
        if image and isinstance(image, str):
            restart_state["image"] = image
        print(f"[restart] перезапуск (снимок: {restart_state['image'] or 'текущий'})",
              flush=True)

        def trigger() -> None:
            time.sleep(0.5)  # даём ответу /restart или /upload уйти в браузер
            stop.set()
            loop.quit()

        threading.Thread(target=trigger, name="restart", daemon=True).start()

    if web_enabled:
        from webui import FrameHub, start_server
        from people_tracker import PeopleTracker

        hub = FrameHub()
        people_tracker = PeopleTracker(
            generator.view_w,
            generator.view_h,
            args.width,
            args.height,
            min_confidence=args.min_confidence,
        )
        map_jpeg = make_map_thumbnail(source)
        server, _ = start_server(
            hub, args.web_host, args.web_port, camera, people_tracker, map_jpeg,
            restart=request_restart,
            upload=save_uploaded_plan,
            image_info={
                "name": Path(args.image).name,
                "width": source.width,
                "height": source.height,
            },
            min_confidence=args.min_confidence,
        )
        shown_host = "127.0.0.1" if args.web_host in ("0.0.0.0", "::") else args.web_host
        print(
            f"Веб-интерфейс: http://{shown_host}:{args.web_port}/ "
            f"(и по IP платы, если --web-host 0.0.0.0)",
            flush=True,
        )

    raw: Optional[GstOutput] = None
    annotated: Optional[GstOutput] = None
    detector = None

    if args.raw_window:
        raw = GstOutput(build_raw_pipeline(args, caps), "raw", "raw", web_enabled)
        attach_bus(raw.pipeline, loop, "raw")

    if args.annotated_window and args.annotator != "none":
        if args.annotator == "rknn":
            from rknn_detector import RknnYolo

            labels = None
            if args.rknn_labels:
                with open(args.rknn_labels, "r", encoding="utf-8") as handle:
                    labels = [
                        line.strip().split(":", 1)[-1].strip()
                        for line in handle
                        if line.strip()
                    ]
            detector = RknnYolo(
                model_path=args.rknn_model,
                labels=labels,
                input_size=args.rknn_size,
                conf=args.rknn_conf,
                iou=args.rknn_iou,
                cores=args.rknn_cores,
                layout=args.rknn_layout,
                norm=args.rknn_norm,
                mean=args.rknn_mean,
                std=args.rknn_std,
            )
            print("RKNN-инференс инициализирован", flush=True)

        annotated = GstOutput(
            build_annotated_pipeline(args, caps), "annotated", "annotated", web_enabled
        )
        on_detection = (
            people_tracker.consume_message
            if people_tracker is not None
            and args.annotator == "plugin"
            and args.plugin.strip().split()[0] == "ptpeople"
            else None
        )
        attach_bus(annotated.pipeline, loop, "annotated", on_detection)

    if raw is None and annotated is None:
        if web_enabled:
            raise SystemExit(
                "Нечего показывать: выключены оба потока "
                "(--no-raw-window/--no-annotated-window)"
            )
        raise SystemExit(
            "Нечего показывать: выключены оба окна или --annotator none "
            "при --no-raw-window"
        )

    pullers = []
    if web_enabled and hub is not None:
        for output, stream_name in ((raw, "raw"), (annotated, "annotated")):
            if output is not None and output.appsink is not None:
                pullers.append(
                    WebPuller(
                        output.appsink,
                        hub,
                        stream_name,
                        args.width,
                        args.height,
                        args.jpeg_quality,
                        stop,
                    )
                )

    frame_queue: "queue.Queue[tuple[np.ndarray, float, float]]" = queue.Queue(maxsize=1)
    t0 = time.perf_counter()
    frame_duration_ns = int(Gst.SECOND / args.fps) if args.fps else 0
    counters = {"produced": 0, "dropped": 0, "annotated": 0}

    def producer() -> None:
        period = 1.0 / args.fps if args.fps else 0.0
        next_at = t0
        last_stats = t0
        while not stop.is_set():
            now = time.perf_counter()
            if period and now < next_at:
                time.sleep(min(next_at - now, 0.004))
                continue

            t = now - t0
            frame, camera_x, camera_y = camera.render_with_position(now)
            pts = int(t * Gst.SECOND)

            if raw is not None:
                raw.push(frame, pts, frame_duration_ns)

            if annotated is not None:
                # Не рендерим и не выбрасываем десятки промежуточных кадров,
                # пока NPU занят предыдущим. Это обратная связь по загрузке,
                # а не FPS-лимит: producer продолжает сразу после освобождения
                # очереди и не нагружает CPU бесполезной работой.
                while not stop.is_set():
                    try:
                        frame_queue.put((frame, camera_x, camera_y), timeout=0.1)
                        break
                    except queue.Full:
                        continue
                else:
                    return

            counters["produced"] += 1
            next_at += period
            if now - next_at > 0.5:  # сильно отстали — не копим долг
                next_at = now

            if args.stats > 0 and now - last_stats >= args.stats:
                last_stats = now
                elapsed = max(1e-6, now - t0)
                print(
                    f"[stats] {counters['produced'] / elapsed:5.1f} fps, "
                    f"кадров {counters['produced']}, "
                    f"дропнуто для разметки {counters['dropped']}, "
                    f"размечено {counters['annotated']}",
                    flush=True,
                )

    def consumer() -> None:
        assert annotated is not None
        while not stop.is_set():
            try:
                frame, camera_x, camera_y = frame_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            pts = int((time.perf_counter() - t0) * Gst.SECOND)
            if people_tracker is not None:
                people_tracker.register_frame(pts, frame, camera_x, camera_y)
            if detector is not None:
                try:
                    detections = detector.infer(frame)
                    frame = detector.draw(frame, detections)
                except Exception as exc:  # noqa: BLE001
                    print(f"[rknn] ошибка инференса: {exc}", file=sys.stderr)

            annotated.push(frame, pts, frame_duration_ns)
            counters["annotated"] += 1

    threads = [threading.Thread(target=producer, name="producer", daemon=True)]
    if annotated is not None:
        threads.append(
            threading.Thread(target=consumer, name="consumer", daemon=True)
        )
    threads.extend(pullers)
    for thread in threads:
        thread.start()

    def shutdown(*_args) -> None:
        stop.set()
        loop.quit()

    try:
        signal.signal(signal.SIGINT, shutdown)
        signal.signal(signal.SIGTERM, shutdown)
    except (ValueError, AttributeError):
        pass

    print("Поток запущен. Ctrl+C — остановка.", flush=True)
    try:
        loop.run()
    except KeyboardInterrupt:
        shutdown()
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=2.0)
        if server is not None:
            from webui import stop_server

            stop_server(server)
        for output in (raw, annotated):
            if output is not None:
                output.eos()
        time.sleep(0.2)
        for output in (raw, annotated):
            if output is not None:
                output.stop()
        if detector is not None:
            detector.close()
        source.close()

    if restart_state["pending"]:
        _exec_self(restart_state["image"])

    return 0


if __name__ == "__main__":
    sys.exit(main())
