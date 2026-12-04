#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rknn_detector.py
================

Минимальный YOLO-детектор на NPU Rockchip через rknn-toolkit-lite2.

Используется эмулятором orthophoto_stream.py в режиме:

    --annotator rknn --rknn-model model.rknn --rknn-labels labels.txt

Поддерживаются одно-выходные модели YOLOv8/v11 (1, 4+nc, N) и
YOLOv5 (1, N, 5+nc), а также end-to-end выход (1, N, 6).

Важно: формат входа (NHWC uint8 / NCHW float), нормализация и сигмоиды
зависят от того, как модель сконвертирована в .rknn. Если модель
сконвертирована с mean/std внутри, ставьте --rknn-norm none. Если
экспортировали «сырой» ONNX с входом 0..255 — тоже none. Если модель
ждёт float 0..1 — --rknn-norm 255.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np

try:
    import cv2
except Exception as exc:  # pragma: no cover
    raise RuntimeError("Для rknn_detector.py нужен opencv-python") from exc

try:
    from rknnlite.api import RKNNLite
except Exception:  # pragma: no cover
    RKNNLite = None


@dataclass
class Detection:
    x1: float
    y1: float
    x2: float
    y2: float
    score: float
    class_id: int


def _parse_floats(text: str) -> Tuple[float, ...]:
    return tuple(float(part) for part in text.split(",") if part.strip())


def letterbox(
    image: np.ndarray,
    new_shape: Tuple[int, int],
    color: Tuple[int, int, int] = (114, 114, 114),
) -> Tuple[np.ndarray, float, Tuple[float, float]]:
    """Пропорционально вписывает изображение в квадрат с серыми полями."""
    height, width = image.shape[:2]
    new_h, new_w = new_shape
    ratio = min(new_h / height, new_w / width)
    resized_h, resized_w = int(round(height * ratio)), int(round(width * ratio))
    resized = cv2.resize(image, (resized_w, resized_h), interpolation=cv2.INTER_LINEAR)

    pad_w = (new_w - resized_w) / 2.0
    pad_h = (new_h - resized_h) / 2.0
    top = int(pad_h)
    left = int(pad_w)
    bottom = new_h - resized_h - top
    right = new_w - resized_w - left

    padded = cv2.copyMakeBorder(
        resized, top, bottom, left, right, cv2.BORDER_CONSTANT, value=color
    )
    return padded, ratio, (left, top)


def nms(
    boxes_xyxy: np.ndarray, scores: np.ndarray, iou_threshold: float
) -> List[int]:
    if len(boxes_xyxy) == 0:
        return []
    x1, y1, x2, y2 = boxes_xyxy.T
    boxes_xywh = np.stack(
        [x1, y1, np.maximum(0.0, x2 - x1), np.maximum(0.0, y2 - y1)], axis=1
    )
    indices = cv2.dnn.NMSBoxes(
        boxes_xywh.tolist(),
        scores.astype(np.float32).tolist(),
        0.0,
        iou_threshold,
    )
    if len(indices) == 0:
        return []
    return np.array(indices).reshape(-1).tolist()


class RknnYolo:
    def __init__(
        self,
        model_path: str,
        labels: Optional[Sequence[str]] = None,
        input_size: int = 640,
        conf: float = 0.25,
        iou: float = 0.45,
        cores: str = "auto",
        layout: str = "nhwc",
        norm: str = "none",
        mean: str = "0,0,0",
        std: str = "255,255,255",
    ) -> None:
        if RKNNLite is None:
            raise RuntimeError(
                "rknnlite не найден. Установите rknn-toolkit-lite2 для aarch64 "
                "(wheel из репозитория Rockchip rknpu2) и проверьте, что "
                "librknnrt.so доступна в LD_LIBRARY_PATH."
            )

        self.model_path = model_path
        self.labels = list(labels) if labels else []
        self.input_size = int(input_size)
        self.conf = float(conf)
        self.iou = float(iou)
        self.layout = layout
        self.norm = norm
        self.mean = np.array(_parse_floats(mean), dtype=np.float32)
        self.std = np.array(_parse_floats(std), dtype=np.float32)

        self.rknn = RKNNLite()
        ret = self.rknn.load_rknn(model_path)
        if ret != 0:
            raise RuntimeError(f"RKNNLite.load_rknn({model_path!r}) вернул {ret}")

        core_mask = self._core_mask(cores)
        try:
            ret = self.rknn.init_runtime(core_mask=core_mask)
        except TypeError:  # старая версия rknnlite без core_mask
            ret = self.rknn.init_runtime()
        if ret != 0:
            raise RuntimeError(f"RKNNLite.init_runtime вернул {ret}")

        # Палитра для классов (стабильная между кадрами).
        rng = np.random.default_rng(42)
        self.colors = rng.integers(60, 256, size=(256, 3), dtype=np.uint8)

    @staticmethod
    def _core_mask(cores: str) -> int:
        cores = str(cores).lower()
        mapping = {
            "auto": getattr(RKNNLite, "NPU_CORE_AUTO", 0),
            "0": getattr(RKNNLite, "NPU_CORE_0", 1),
            "1": getattr(RKNNLite, "NPU_CORE_1", 2),
            "2": getattr(RKNNLite, "NPU_CORE_2", 4),
            "0_1_2": getattr(RKNNLite, "NPU_CORE_0_1_2", 7),
            "all": getattr(RKNNLite, "NPU_CORE_0_1_2", 7),
        }
        return mapping.get(cores, mapping["auto"])

    def _prepare(self, rgb: np.ndarray) -> np.ndarray:
        if self.norm == "255":
            array = rgb.astype(np.float32) / 255.0
        elif self.norm == "mean_std":
            array = (rgb.astype(np.float32) - self.mean) / np.maximum(
                self.std, 1e-6
            )
        else:
            array = rgb

        if self.layout == "nchw":
            array = np.transpose(array, (2, 0, 1))
        return np.ascontiguousarray(array[None, ...])

    def infer(self, bgr: np.ndarray) -> List[Detection]:
        original_h, original_w = bgr.shape[:2]
        padded, ratio, (pad_x, pad_y) = letterbox(
            bgr, (self.input_size, self.input_size)
        )
        rgb = cv2.cvtColor(padded, cv2.COLOR_BGR2RGB)
        model_input = self._prepare(rgb)

        outputs = self.rknn.inference(inputs=[model_input])
        return self._postprocess(outputs, ratio, pad_x, pad_y, original_w, original_h)

    def _postprocess(
        self,
        outputs,
        ratio: float,
        pad_x: float,
        pad_y: float,
        original_w: int,
        original_h: int,
    ) -> List[Detection]:
        if not outputs:
            return []

        # Многоголовые YOLOv5: склеиваем в один массив (N, 5+nc).
        if len(outputs) > 1:
            parts = []
            for output in outputs:
                array = np.squeeze(output)
                if array.ndim == 3 and array.shape[0] == 1:
                    array = array[0]
                if array.ndim != 2:
                    continue
                if array.shape[0] < array.shape[1]:
                    array = array.T
                parts.append(array)
            if not parts:
                return []
            prediction = np.concatenate(parts, axis=0)
        else:
            prediction = np.squeeze(outputs[0])
            if prediction.ndim == 1:
                prediction = prediction[None, :]
            if prediction.ndim != 2:
                return []
            if prediction.shape[0] < prediction.shape[1]:
                prediction = prediction.T

        count, dim = prediction.shape
        if count == 0:
            return []

        # End-to-end: (N, 6) = x1, y1, x2, y2, score, class.
        if dim == 6 and count <= 1024:
            boxes = prediction[:, :4].astype(np.float32).copy()
            scores = prediction[:, 4].astype(np.float32)
            classes = prediction[:, 5].astype(np.int32)
            keep = scores >= self.conf
            boxes, scores, classes = boxes[keep], scores[keep], classes[keep]
            boxes[:, [0, 2]] = (boxes[:, [0, 2]] - pad_x) / ratio
            boxes[:, [1, 3]] = (boxes[:, [1, 3]] - pad_y) / ratio
            return self._clip_and_nms(boxes, scores, classes, original_w, original_h)

        classes_count = max(0, len(self.labels))
        if classes_count and dim == 4 + classes_count:
            class_scores = prediction[:, 4:]
            classes = np.argmax(class_scores, axis=1).astype(np.int32)
            scores = class_scores[np.arange(count), classes].astype(np.float32)
            boxes = prediction[:, :4].astype(np.float32)
        elif classes_count and dim == 5 + classes_count:
            objectness = prediction[:, 4]
            class_scores = prediction[:, 5:]
            classes = np.argmax(class_scores, axis=1).astype(np.int32)
            scores = (
                objectness * class_scores[np.arange(count), classes]
            ).astype(np.float32)
            boxes = prediction[:, :4].astype(np.float32)
        elif dim >= 5:
            # Без файла классов: последний вариант — YOLOv8 (4+nc).
            class_scores = prediction[:, 4:]
            classes = np.argmax(class_scores, axis=1).astype(np.int32)
            scores = class_scores[np.arange(count), classes].astype(np.float32)
            boxes = prediction[:, :4].astype(np.float32)
        else:
            return []

        keep = scores >= self.conf
        boxes, scores, classes = boxes[keep], scores[keep], classes[keep]
        if len(boxes) == 0:
            return []

        # cx, cy, w, h (в координатах letterbox) -> xyxy.
        cx, cy, bw, bh = boxes.T
        boxes_xyxy = np.stack(
            [cx - bw / 2.0, cy - bh / 2.0, cx + bw / 2.0, cy + bh / 2.0], axis=1
        )
        boxes_xyxy[:, [0, 2]] = (boxes_xyxy[:, [0, 2]] - pad_x) / ratio
        boxes_xyxy[:, [1, 3]] = (boxes_xyxy[:, [1, 3]] - pad_y) / ratio
        return self._clip_and_nms(boxes_xyxy, scores, classes, original_w, original_h)

    def _clip_and_nms(
        self,
        boxes: np.ndarray,
        scores: np.ndarray,
        classes: np.ndarray,
        width: int,
        height: int,
    ) -> List[Detection]:
        boxes[:, [0, 2]] = np.clip(boxes[:, [0, 2]], 0, width - 1)
        boxes[:, [1, 3]] = np.clip(boxes[:, [1, 3]], 0, height - 1)

        result: List[Detection] = []
        for class_id in np.unique(classes):
            mask = classes == class_id
            indices = nms(boxes[mask], scores[mask], self.iou)
            subset_boxes = boxes[mask]
            subset_scores = scores[mask]
            for index in indices:
                x1, y1, x2, y2 = subset_boxes[index]
                if x2 <= x1 or y2 <= y1:
                    continue
                result.append(
                    Detection(
                        float(x1),
                        float(y1),
                        float(x2),
                        float(y2),
                        float(subset_scores[index]),
                        int(class_id),
                    )
                )
        result.sort(key=lambda item: item.score, reverse=True)
        return result

    def draw(self, bgr: np.ndarray, detections: Sequence[Detection]) -> np.ndarray:
        canvas = bgr.copy()
        thickness = max(1, int(round(min(canvas.shape[:2]) / 400)))
        for detection in detections:
            color = tuple(int(v) for v in self.colors[detection.class_id % 256])
            p1 = (int(detection.x1), int(detection.y1))
            p2 = (int(detection.x2), int(detection.y2))
            cv2.rectangle(canvas, p1, p2, color, thickness)

            if detection.class_id < len(self.labels):
                name = self.labels[detection.class_id]
            else:
                name = f"class {detection.class_id}"
            text = f"{name} {detection.score:.0%}"
            font_scale = max(0.4, min(canvas.shape[:2]) / 1600.0)
            (text_w, text_h), baseline = cv2.getTextSize(
                text, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness
            )
            top = max(0, p1[1] - text_h - baseline - 2)
            cv2.rectangle(
                canvas,
                (p1[0], top),
                (p1[0] + text_w + 2, top + text_h + baseline + 2),
                color,
                -1,
            )
            cv2.putText(
                canvas,
                text,
                (p1[0] + 1, top + text_h + 1),
                cv2.FONT_HERSHEY_SIMPLEX,
                font_scale,
                (0, 0, 0),
                thickness,
                cv2.LINE_AA,
            )
        return canvas

    def close(self) -> None:
        try:
            self.rknn.release()
        except Exception:
            pass


if __name__ == "__main__":
    print(
        "Этот модуль импортируется из orthophoto_stream.py.\n"
        "Пример: python3 orthophoto_stream.py --image plan.tif "
        "--annotator rknn --rknn-model model.rknn --rknn-labels labels.txt",
        file=sys.stderr,
    )
