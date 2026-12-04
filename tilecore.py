"""Tiled inference for decoded uint8 BGR frames."""
import numpy as np

SIZE = 640


def starts(length, overlap):
    last = max(0, length - SIZE)
    return [*range(0, last, SIZE - overlap), last]


def merge(boxes, threshold):
    kept = []
    for box in sorted(boxes, key=lambda b: b[4], reverse=True):
        if all(iou(box, other) <= threshold for other in kept):
            kept.append(box)
    return kept


def iou(a, b):
    w = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    intersection = w * h
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])
    return intersection / (area(a) + area(b) - intersection)


def detect(frame, predict, overlap, threshold):
    height, width = frame.shape[:2]
    boxes = []
    for y in starts(height, overlap):
        for x in starts(width, overlap):
            tile = frame[y:y + SIZE, x:x + SIZE]
            h, w = tile.shape[:2]
            if h != SIZE or w != SIZE:
                padded = np.full((SIZE, SIZE, 3), 114, np.uint8)
                padded[:h, :w] = tile
                tile = padded
            for left, top, right, bottom, score, _ in predict(np.ascontiguousarray(tile)):
                left, top = max(0, left), max(0, top)
                right, bottom = min(w, right), min(h, bottom)
                if right > left and bottom > top:
                    boxes.append((x + left, y + top, x + right, y + bottom, score))
    return merge(boxes, threshold)
