from pathlib import Path

import gi
import cv2
import numpy as np

gi.require_version("Gst", "1.0")
gi.require_version("GstBase", "1.0")
gi.require_version("GstVideo", "1.0")
from gi.repository import GLib, GObject, Gst, GstBase, GstVideo
from tilecore import detect

try:
    from rknn_detector import RknnYolo
except Exception:  # на Windows/без rknnlite остаётся только CPU
    RknnYolo = None

CAPS = Gst.Caps.from_string("video/x-raw,format=BGR,interlace-mode=progressive")
FLAGS = GObject.ParamFlags.READWRITE | Gst.PARAM_MUTABLE_READY


class PtPeople(GstBase.BaseTransform):
    __gstmetadata__ = ("Tiled PT person detector", "Filter/Video", "Outputs annotated positive frames", "PtPeople")
    __gsttemplates__ = tuple(Gst.PadTemplate.new(name, direction, Gst.PadPresence.ALWAYS, CAPS)
                             for name, direction in (("sink", Gst.PadDirection.SINK), ("src", Gst.PadDirection.SRC)))
    model = GObject.Property(type=str, default="", flags=FLAGS)
    person_class = GObject.Property(type=int, minimum=0, maximum=9999, default=0, flags=FLAGS)
    interval = GObject.Property(type=int, minimum=1, maximum=100000, default=1, flags=FLAGS)
    overlap = GObject.Property(type=int, minimum=0, maximum=320, default=96, flags=FLAGS)
    confidence = GObject.Property(type=float, minimum=0., maximum=1., default=0.25, flags=FLAGS)
    iou = GObject.Property(type=float, minimum=0.01, maximum=1., default=0.45, flags=FLAGS)
    backend = GObject.Property(type=str, default="auto", flags=FLAGS)
    rknn_cores = GObject.Property(type=str, default="auto", flags=FLAGS)
    rknn_layout = GObject.Property(type=str, default="nhwc", flags=FLAGS)
    rknn_norm = GObject.Property(type=str, default="none", flags=FLAGS)
    rknn_labels = GObject.Property(type=str, default="", flags=FLAGS)
    drop_empty = GObject.Property(type=bool, default=True, flags=FLAGS)

    def fail(self, exc):
        error = GLib.Error.new_literal(Gst.CoreError.quark(), str(exc), Gst.CoreError.FAILED)
        self.post_message(Gst.Message.new_error(self, error, repr(exc)))

    def do_start(self):
        try:
            path = Path(self.model)
            backend = (self.backend or "auto").lower()
            if backend == "auto":
                backend = "rknn" if path.suffix.lower() == ".rknn" else "cpu"

            self.net = None
            self.rknn = None
            if backend == "rknn":
                if RknnYolo is None:
                    raise RuntimeError(
                        "rknn_detector.py не найден или не установлен rknnlite"
                    )
                if path.suffix.lower() != ".rknn" or not path.is_file():
                    raise ValueError(f"Expected existing model=.rknn file, got {path}")

                labels = None
                if self.rknn_labels:
                    labels = [
                        line.strip().split(":", 1)[-1].strip()
                        for line in Path(self.rknn_labels).read_text(
                            encoding="utf-8"
                        ).splitlines()
                        if line.strip()
                    ]
                self.rknn = RknnYolo(
                    model_path=str(path),
                    labels=labels,
                    input_size=640,
                    conf=self.confidence,
                    iou=self.iou,
                    cores=self.rknn_cores,
                    layout=self.rknn_layout,
                    norm=self.rknn_norm,
                )
                self.backend_name = "rknn"
            elif backend == "cpu":
                from ultralytics import YOLO

                if path.suffix.lower() != ".pt" or not path.is_file():
                    raise ValueError(f"Expected existing model=.pt file, got {path}")
                self.net = YOLO(str(path))
                if self.net.task != "detect" or self.person_class not in self.net.names:
                    raise ValueError(
                        f"Expected detection model and valid person-class: {self.net.names}"
                    )
                self.backend_name = "cpu"
            else:
                raise ValueError(f"Unknown backend: {self.backend!r}")

            self.index = 0
            return True
        except Exception as exc:
            self.fail(exc)
            return False

    def do_stop(self):
        rknn = getattr(self, "rknn", None)
        if rknn is not None:
            try:
                rknn.close()
            except Exception:
                pass
        self.rknn = None
        self.net = None
        return True

    def do_set_caps(self, incaps, outcaps):
        # new_from_caps появился позже; на GStreamer 1.16 (Orange Pi) есть from_caps.
        factory = getattr(GstVideo.VideoInfo, "new_from_caps", None)
        if factory is not None:
            self.info = factory(incaps)
        else:
            self.info = GstVideo.VideoInfo()
            self.info.from_caps(incaps)
        return self.info is not None

    def predict(self, tile):
        if self.backend_name == "rknn":
            rows = [
                [d.x1, d.y1, d.x2, d.y2, d.score, d.class_id]
                for d in self.rknn.infer(tile)
                if d.class_id == self.person_class
            ]
            return np.asarray(rows, dtype=np.float32) if rows else np.empty((0, 6), np.float32)

        result = self.net.predict(tile, imgsz=640, device="cpu", classes=[self.person_class],
                                  conf=self.confidence, iou=self.iou, verbose=False)[0]
        return result.boxes.data.cpu().numpy()

    def do_transform_ip(self, buf):
        try:
            selected = self.index % self.interval == 0
            self.index += 1
            if not selected:
                return Gst.FlowReturn.CUSTOM_SUCCESS
            meta = GstVideo.buffer_get_video_meta(buf)
            layout = meta if meta is not None else self.info
            h, w = self.info.height, self.info.width
            offset, stride = layout.offset[0], layout.stride[0]
            data = bytearray(buf.extract_dup(0, buf.get_size()))
            frame = np.ndarray((h, w, 3), np.uint8, buffer=data, offset=offset, strides=(stride, 3, 1))
            boxes = detect(frame, self.predict, self.overlap, self.iou)
            if not boxes:
                if self.drop_empty:
                    return Gst.FlowReturn.CUSTOM_SUCCESS  # GST_BASE_TRANSFORM_FLOW_DROPPED
                return Gst.FlowReturn.OK
            font_scale = max(0.4, min(h, w) / 1600.0)
            thickness = max(1, int(round(min(h, w) / 500)))
            for x1, y1, x2, y2, score in boxes:
                x, y = int(x1), int(y1)
                r, b = int(np.ceil(x2)), int(np.ceil(y2))
                cv2.rectangle(frame, (x, y), (r, b), (0, 255, 0), thickness)

                label = f"person {float(score):.0%}"
                (text_w, text_h), baseline = cv2.getTextSize(
                    label, cv2.FONT_HERSHEY_SIMPLEX, font_scale, thickness
                )
                label_x = max(0, min(x, w - text_w - 2))
                label_top = y - text_h - baseline - 4
                if label_top < 0:
                    label_top = min(h - text_h - baseline - 2, y + 2)
                label_bottom = label_top + text_h + baseline + 2
                cv2.rectangle(
                    frame,
                    (label_x, label_top),
                    (label_x + text_w + 2, label_bottom),
                    (0, 255, 0),
                    -1,
                )
                cv2.putText(
                    frame,
                    label,
                    (label_x + 1, label_top + text_h + 1),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    font_scale,
                    (0, 0, 0),
                    thickness,
                    cv2.LINE_AA,
                )
            if buf.fill(0, bytes(data)) != len(data):
                raise RuntimeError("Incomplete output frame write")
            return Gst.FlowReturn.OK
        except Exception as exc:
            self.fail(exc)
            return Gst.FlowReturn.ERROR


GObject.type_register(PtPeople)
__gstelementfactory__ = ("ptpeople", Gst.Rank.NONE, PtPeople)
