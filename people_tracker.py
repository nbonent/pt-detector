"""Color classification and cross-frame deduplication for native ptpeople."""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from typing import Dict, Optional, Tuple

import cv2
import numpy as np


COLORS = {
    "чёрный": "#242424",
    "белый": "#f4f4f4",
    "серый": "#9299a1",
    "красный": "#e53935",
    "оранжевый": "#fb8c00",
    "жёлтый": "#fdd835",
    "зелёный": "#43a047",
    "голубой": "#00acc1",
    "синий": "#1e88e5",
    "фиолетовый": "#8e24aa",
    "розовый": "#ec407a",
    "коричневый": "#795548",
}


def dominant_clothing_color(frame: np.ndarray, box) -> str:
    """Choose the most common HSV base-color mask in the inner person box."""
    x1, y1, x2, y2 = box
    height, width = frame.shape[:2]
    x1 = max(0, min(width, int(np.floor(x1))))
    x2 = max(0, min(width, int(np.ceil(x2))))
    y1 = max(0, min(height, int(np.floor(y1))))
    y2 = max(0, min(height, int(np.ceil(y2))))
    box_w, box_h = x2 - x1, y2 - y1
    if box_w <= 0 or box_h <= 0:
        return "серый"

    # Focus on the torso to reduce background, head and ground pixels.
    left = x1 + int(box_w * 0.18)
    right = x2 - int(box_w * 0.18)
    top = y1 + int(box_h * 0.22)
    bottom = y2 - int(box_h * 0.12)
    if right <= left or bottom <= top:
        left, right, top, bottom = x1, x2, y1, y2

    roi = np.ascontiguousarray(frame[top:bottom, left:right])
    if roi.size == 0:
        return "серый"
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    hue, saturation, value = cv2.split(hsv)

    low_sat = saturation < 35
    dark = value < 45
    bright = value >= 200
    masks = {
        "чёрный": dark,
        "белый": low_sat & bright,
        "серый": low_sat & ~dark & ~bright,
    }

    chromatic = (saturation >= 35) & (value >= 45)
    brown = chromatic & (hue >= 5) & (hue <= 24) & (value < 145)
    masks.update({
        "коричневый": brown,
        "красный": chromatic & ((hue <= 8) | (hue >= 171)),
        "оранжевый": chromatic & (hue >= 9) & (hue <= 19) & ~brown,
        "жёлтый": chromatic & (hue >= 20) & (hue <= 34) & ~brown,
        "зелёный": chromatic & (hue >= 35) & (hue <= 79),
        "голубой": chromatic & (hue >= 80) & (hue <= 99),
        "синий": chromatic & (hue >= 100) & (hue <= 124),
        "фиолетовый": chromatic & (hue >= 125) & (hue <= 144),
        "розовый": chromatic & (hue >= 145) & (hue <= 170),
    })
    counts = {name: int(np.count_nonzero(mask)) for name, mask in masks.items()}
    return max(counts, key=counts.get) if counts else "серый"


def deduplicate_boxes(boxes):
    """Keep the strongest box when detections substantially overlap."""
    valid = []
    for box in boxes:
        if not isinstance(box, (list, tuple)) or len(box) < 5:
            continue
        x1, y1, x2, y2, confidence = map(float, box[:5])
        area = max(0.0, x2 - x1) * max(0.0, y2 - y1)
        if area <= 0.0:
            continue
        valid.append((x1, y1, x2, y2, confidence, area))

    # Process the strongest detection first so a weak duplicate cannot
    # replace the better box.
    valid.sort(key=lambda item: item[4], reverse=True)
    kept = []
    for box in valid:
        x1, y1, x2, y2, _, area = box
        duplicate = False
        for other in kept:
            ox1, oy1, ox2, oy2, _, other_area = other
            intersection = max(0.0, min(x2, ox2) - max(x1, ox1)) * max(
                0.0, min(y2, oy2) - max(y1, oy1)
            )
            if intersection <= 0.0:
                continue
            union = area + other_area - intersection
            iou = intersection / union if union > 0 else 0.0
            overlap_of_smaller = intersection / min(area, other_area)
            if iou >= 0.65 or overlap_of_smaller >= 0.85:
                duplicate = True
                break
        if not duplicate:
            kept.append(box)

    return [box[:5] for box in kept]


class PeopleTracker:
    """Maintains one list entry per same-color detection in source-image space."""

    CONFIRMATIONS_REQUIRED = 2
    CANDIDATE_TTL_NS = 5_000_000_000
    MIN_CONFIDENCE = 0.6

    def __init__(
        self,
        view_width: int,
        view_height: int,
        frame_width: int,
        frame_height: int,
        pending_limit: int = 64,
        min_confidence: float = MIN_CONFIDENCE,
    ) -> None:
        self.scale_x = float(view_width) / max(1, frame_width)
        self.scale_y = float(view_height) / max(1, frame_height)
        self.pending_limit = pending_limit
        # Записи с меньшей уверенностью не попадают в веб-список: так
        # отсекаются ложные срабатывания, набравшие один-два кадра.
        self.min_confidence = min(1.0, max(0.0, float(min_confidence)))
        self._lock = threading.Lock()
        self._pending: "OrderedDict[int, Tuple[np.ndarray, float, float]]" = OrderedDict()
        self._people: Dict[int, dict] = {}
        self._candidates: Dict[int, dict] = {}
        self._next_id = 1
        self._next_candidate_id = 1

    def register_frame(self, pts: int, frame: np.ndarray,
                       camera_x: float, camera_y: float) -> None:
        with self._lock:
            self._pending[int(pts)] = (frame, float(camera_x), float(camera_y))
            self._pending.move_to_end(int(pts))
            while len(self._pending) > self.pending_limit:
                self._pending.popitem(last=False)

    def consume_message(self, pts: int, encoded_boxes: str) -> None:
        try:
            boxes = json.loads(encoded_boxes)
        except (TypeError, ValueError):
            return
        with self._lock:
            origin = self._pending.pop(int(pts), None)
        if origin is None:
            return

        frame, camera_x, camera_y = origin
        detections = []
        for box in deduplicate_boxes(boxes):
            x1, y1, x2, y2, confidence = map(float, box[:5])
            color = dominant_clothing_color(frame, (x1, y1, x2, y2))
            center_x = camera_x + ((x1 + x2) * 0.5) * self.scale_x
            center_y = camera_y + ((y1 + y2) * 0.5) * self.scale_y
            detections.append((center_x, center_y, color, confidence))

        with self._lock:
            for candidate_id, candidate in list(self._candidates.items()):
                if int(pts) - candidate["last_pts"] > self.CANDIDATE_TTL_NS:
                    del self._candidates[candidate_id]
            for center_x, center_y, color, confidence in detections:
                track = self._find_match(
                    self._people.values(), center_x, center_y, color
                )
                if track is not None:
                    track["x"] = center_x
                    track["y"] = center_y
                    track["confidence"] = confidence
                    track["best_confidence"] = max(
                        track.get("best_confidence", 0.0), confidence
                    )
                    if track["last_pts"] != int(pts):
                        track["sightings"] += 1
                        track["last_pts"] = int(pts)
                    continue

                candidate = self._find_match(
                    self._candidates.values(), center_x, center_y, color
                )
                if candidate is None:
                    candidate_id = self._next_candidate_id
                    self._next_candidate_id += 1
                    self._candidates[candidate_id] = {
                        "color": color,
                        "x": center_x,
                        "y": center_y,
                        "confidence": confidence,
                        "best_confidence": confidence,
                        "sightings": 1,
                        "last_pts": int(pts),
                    }
                    if len(self._candidates) > 1024:
                        oldest_id = min(
                            self._candidates,
                            key=lambda key: self._candidates[key]["last_pts"],
                        )
                        del self._candidates[oldest_id]
                    continue

                candidate["x"] = center_x
                candidate["y"] = center_y
                candidate["confidence"] = confidence
                candidate["best_confidence"] = max(
                    candidate.get("best_confidence", 0.0), confidence
                )
                if candidate["last_pts"] != int(pts):
                    candidate["sightings"] += 1
                    candidate["last_pts"] = int(pts)
                if candidate["sightings"] < self.CONFIRMATIONS_REQUIRED:
                    continue
                # Кандидат остаётся в списке до TTL: если уверенность ещё
                # поднимется выше порога, запись появится позже.
                if candidate["best_confidence"] < self.min_confidence:
                    continue

                self._people[self._next_id] = {
                    "id": self._next_id,
                    "color": candidate["color"],
                    "color_hex": COLORS.get(candidate["color"], "#888888"),
                    "x": candidate["x"],
                    "y": candidate["y"],
                    "confidence": candidate["confidence"],
                    "best_confidence": candidate["best_confidence"],
                    "sightings": candidate["sightings"],
                    "last_pts": candidate["last_pts"],
                }
                self._next_id += 1
                candidate_id = next(
                    key for key, value in self._candidates.items()
                    if value is candidate
                )
                del self._candidates[candidate_id]

    def _find_match(self, records, x: float, y: float,
                    color: str) -> Optional[dict]:
        best = None
        best_distance = float("inf")
        for track in records:
            if track["color"] != color:
                continue
            dx = abs(track["x"] - x)
            dy = abs(track["y"] - y)
            distance_sq = dx * dx + dy * dy
            # Match within a 50px radius, or on an approximately horizontal/
            # vertical motion line (8px tolerance, at most 50px along it).
            near = distance_sq <= 50.0 * 50.0
            same_line = (dx <= 8.0 and dy <= 50.0) or (dy <= 8.0 and dx <= 50.0)
            if (near or same_line) and distance_sq < best_distance:
                best = track
                best_distance = distance_sq
        return best

    def list_people(self) -> dict:
        with self._lock:
            people = []
            for track in sorted(self._people.values(), key=lambda item: item["id"]):
                best = track.get("best_confidence", track["confidence"])
                if best < self.min_confidence:
                    continue
                people.append({
                    "id": track["id"],
                    "color": track["color"],
                    "color_hex": track["color_hex"],
                    "x": round(track["x"]),
                    "y": round(track["y"]),
                    "confidence": round(best, 3),
                    "sightings": track["sightings"],
                })
            return {"total": len(people), "people": people}
