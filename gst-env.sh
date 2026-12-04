#!/usr/bin/env bash
# Rootless environment for native GStreamer commands and RKNN runtime.
# Example: ./gst-env.sh gst-inspect-1.0 ptpeople
set -euo pipefail
cd "$(dirname "$0")"

if [[ $# -eq 0 ]]; then
    echo "Usage: $0 <command> [arguments...]" >&2
    exit 2
fi

PLUGIN_DIR="$HOME/.local/lib/gstreamer-1.0"
if [[ ! -f "$PLUGIN_DIR/libgstptpeople.so" ]]; then
    echo "Native plugin is not installed. Build it with:" >&2
    echo "  make -C native RKNN_API_DIR=/path/to/rknpu2/include RKNN_LIB_DIR=\$HOME/lib" >&2
    echo "  make -C native install" >&2
    exit 1
fi

export GST_PLUGIN_PATH="$PLUGIN_DIR${GST_PLUGIN_PATH:+:$GST_PLUGIN_PATH}"
export PYTHONPATH="$PWD/plugins/python:$PWD:$HOME/.local/lib/python3.8/site-packages${PYTHONPATH:+:$PYTHONPATH}"
export GST_REGISTRY="${GST_REGISTRY:-$HOME/.cache/gstreamer-1.0/registry-ptpeople-native.bin}"
mkdir -p "$(dirname "$GST_REGISTRY")"

# RKNN-Lite and native plugin need runtime 2.5.0; the board's system runtime
# is 1.4.0. Override only within this command's private mount namespace.
if [[ ! -f /tmp/librknnrt.so ]]; then
    cp "$HOME/librknnrt-2.5.0.so" /tmp/librknnrt.so
fi
exec unshare -rm bash -c '
    set -e
    mount --bind /tmp/librknnrt.so /usr/lib/librknnrt.so
    exec "$@"
' bash "$@"
