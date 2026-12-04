"""Run the element inside the active Python environment."""
import argparse
import sys
from pathlib import Path

import gi
gi.require_version("Gst", "1.0")
from gi.repository import Gst, GLib

Gst.init(None)
sys.path.insert(0, str(Path(__file__).resolve().parent / "plugins/python"))
from ptpeople import PtPeople

if not Gst.Element.register(None, "ptpeople", Gst.Rank.NONE, PtPeople):
    raise SystemExit("Could not register ptpeople (check python3-gst-1.0).")

parser = argparse.ArgumentParser()
parser.add_argument("pipeline", help="GStreamer pipeline containing ptpeople")
args = parser.parse_args()
pipeline = Gst.parse_launch(args.pipeline)
try:
    pipeline.set_state(Gst.State.PLAYING)
    msg = pipeline.get_bus().timed_pop_filtered(
        Gst.CLOCK_TIME_NONE, Gst.MessageType.ERROR | Gst.MessageType.EOS)
    if msg.type == Gst.MessageType.ERROR:
        error, debug = msg.parse_error()
        raise SystemExit(f"{error.message}\n{debug or ''}")
except KeyboardInterrupt:
    pass
finally:
    pipeline.set_state(Gst.State.NULL)
