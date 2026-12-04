#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Веб-интерфейс для orthophoto_stream.py: два MJPEG-потока в браузере.

Почему MJPEG, а не WebRTC/HLS:
  * работает в любом браузере без JS-библиотек и без установки зависимостей;
  * задержка ~1 кадр, сервер отдаёт уже готовый JPEG;
  * на Orange Pi не нужен аппаратный энкодер и пакет aiortc.

Страница:  http://<ip-платы>:8080/
Потоки:    /stream/raw, /stream/annotated
Снимок:    /snapshot/raw, /snapshot/annotated
Статус:    /stats
Управление: GET/POST /control, список: /people
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

STREAMS = ("raw", "annotated")

PAGE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PT Detector — эмуляция камеры</title>
<style>
  :root { color-scheme: dark; --bg:#0f1216; --panel:#171c22; --line:#2a323c;
          --text:#e8edf2; --muted:#93a1b0; --accent:#39d98a; }
  * { box-sizing: border-box; }
  body { margin:0; font:15px/1.4 system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
         background:var(--bg); color:var(--text); }
  header { display:flex; flex-wrap:wrap; gap:12px; align-items:center;
           justify-content:space-between; padding:16px 22px; border-bottom:1px solid var(--line); }
  h1 { margin:0; font-size:18px; font-weight:600; letter-spacing:.2px; }
  #status { color:var(--muted); font-size:13px; font-variant-numeric:tabular-nums; }
  .controls { display:flex; flex-wrap:wrap; align-items:center; gap:10px;
              padding:12px 22px; border-bottom:1px solid var(--line); }
  .controls button { border:1px solid var(--line); border-radius:8px;
                     color:var(--text); background:#202832; padding:8px 12px;
                     font:inherit; cursor:pointer; touch-action:manipulation; }
  .controls button:hover { border-color:var(--accent); }
  .controls button.active { background:#174c37; border-color:var(--accent); }
  #cameraState, .key-hint { color:var(--muted); font-size:13px; }
  .arrows { display:grid; grid-template-columns:repeat(3,40px); grid-template-rows:repeat(2,36px);
            gap:4px; margin-left:auto; }
  .arrows button { padding:2px; font-size:18px; }
  .arrows [data-move="up"] { grid-column:2; grid-row:1; }
  .arrows [data-move="left"] { grid-column:1; grid-row:2; }
  .arrows [data-move="down"] { grid-column:2; grid-row:2; }
  .arrows [data-move="right"] { grid-column:3; grid-row:2; }
  main { display:grid; gap:16px; padding:16px 22px 24px;
         grid-template-columns:minmax(230px, .75fr) repeat(2, minmax(300px, 1.4fr)); }
  section { background:var(--panel); border:1px solid var(--line); border-radius:12px;
             overflow:hidden; }
  h2 { margin:0; padding:11px 14px; font-size:14px; font-weight:600;
       border-bottom:1px solid var(--line); display:flex; gap:8px; align-items:center; }
  #peopleCount { margin-left:auto; color:var(--muted); font-variant-numeric:tabular-nums; }
  .people-panel { display:flex; flex-direction:column; min-height:0; }
  .people-note { padding:8px 12px 0; margin:0; color:var(--muted); font-size:12px; }
  .people-list { list-style:none; overflow:auto; margin:0; padding:8px; }
  .person-row { border-bottom:1px solid var(--line); padding:9px 5px; }
  .person-coordinate { color:var(--text); font-size:12px; line-height:1.35;
                       overflow-wrap:anywhere; }
  .person-clothes { display:flex; align-items:center; gap:7px; margin-top:5px;
                    padding-left:2px; color:var(--muted); font-size:13px; }
  .color-chip { width:13px; height:13px; border:1px solid #ffffff55; border-radius:50%; flex:none; }
  .empty-list { padding:12px 5px; color:var(--muted); font-size:13px; }
  #miniMapPanel { position:fixed; z-index:20; left:50%; bottom:12px;
                  transform:translateX(-50%); width:min(320px, 42vw);
                  padding:7px 8px 8px; background:#171c22e8;
                  border:1px solid #52616f; border-radius:10px;
                  box-shadow:0 4px 18px #0009; pointer-events:none; }
  #miniMapTitle { padding-bottom:5px; color:var(--text); font-size:11px;
                  text-align:center; font-variant-numeric:tabular-nums; }
  #miniMapStage { position:relative; width:100%; line-height:0; }
  #miniMapImage { display:block; width:100%; height:auto; opacity:.82; }
  #miniMapOverlay { position:absolute; inset:0; width:100%; height:100%; }
  #cameraRect { fill:rgba(57,217,138,.34); stroke:#39d98a; stroke-width:18; }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--accent); }
  .video { position:relative; background:#07090b; aspect-ratio:1/1; }
  .video img { width:100%; height:100%; object-fit:contain; display:block; }
  .hint { position:absolute; inset:0; display:grid; place-items:center;
          color:var(--muted); font-size:13px; pointer-events:none; }
  @media (max-width: 1100px) {
    main { grid-template-columns:minmax(220px, 280px) minmax(0, 1fr); }
    .people-panel { grid-row:span 2; }
  }
  @media (max-width: 720px) {
    main { padding:12px; grid-template-columns:1fr; }
    .people-panel { grid-row:auto; max-height:260px; }
    header { padding:12px 14px; }
    .controls { padding:10px 14px; } .arrows { margin-left:0; }
    #miniMapPanel { width:min(280px, 78vw); bottom:8px; }
  }
</style>
</head>
<body>
<header>
  <h1>Эмуляция камеры по ортофотоплану</h1>
  <div id="status">подключение…</div>
</header>
<nav class="controls" aria-label="Управление камерой">
  <span>Камера:</span>
  <button id="autoMode" type="button">Автоматически</button>
  <button id="manualMode" type="button">Ручной режим</button>
  <span id="cameraState">загрузка…</span>
  <div class="arrows" aria-label="Перемещение камеры">
    <button type="button" data-move="up" aria-label="Вверх" title="Вверх (↑)">↑</button>
    <button type="button" data-move="left" aria-label="Влево" title="Влево (←)">←</button>
    <button type="button" data-move="down" aria-label="Вниз" title="Вниз (↓)">↓</button>
    <button type="button" data-move="right" aria-label="Вправо" title="Вправо (→)">→</button>
  </div>
  <span class="key-hint">Управление также клавишами ← ↑ → ↓</span>
</nav>
<main>
  <section class="people-panel">
    <h2><span class="dot" style="background:#5b9cff"></span>Найденные люди
      <span id="peopleCount">0</span></h2>
    <p class="people-note">Запись появляется после обнаружения в двух кадрах.</p>
    <ul id="peopleList" class="people-list">
      <li class="empty-list">Пока никого не обнаружено</li>
    </ul>
  </section>
  <section>
    <h2><span class="dot"></span>Сырой поток (эмуляция камеры)</h2>
    <div class="video">
      <img src="/stream/raw" alt="Сырой поток">
      <div class="hint">ожидание кадров…</div>
    </div>
  </section>
  <section>
    <h2><span class="dot" style="background:#f5a524"></span>Разметка ptpeople</h2>
    <div class="video">
      <img src="/stream/annotated" alt="Размеченный поток">
      <div class="hint">ожидание кадров…</div>
    </div>
  </section>
</main>
<aside id="miniMapPanel" aria-label="Мини-карта ортофотоплана">
  <div id="miniMapTitle">Мини-карта · камера <span id="mapPosition">x: 0 ; y: 0</span></div>
  <div id="miniMapStage">
    <img id="miniMapImage" src="/map.jpg" alt="Уменьшенная карта">
    <svg id="miniMapOverlay" viewBox="0 0 1 1" preserveAspectRatio="none"
         aria-hidden="true">
      <rect id="cameraRect" x="0" y="0" width="0" height="0"></rect>
    </svg>
  </div>
</aside>
<script>
const statusEl = document.getElementById("status");
const cameraStateEl = document.getElementById("cameraState");
const autoButton = document.getElementById("autoMode");
const manualButton = document.getElementById("manualMode");
const peopleCountEl = document.getElementById("peopleCount");
const peopleListEl = document.getElementById("peopleList");
const miniMapOverlay = document.getElementById("miniMapOverlay");
const cameraRect = document.getElementById("cameraRect");
const mapPositionEl = document.getElementById("mapPosition");
let cameraMode = "auto";
document.querySelectorAll(".video img").forEach((img) => {
  img.addEventListener("load", () => {
    const hint = img.parentElement.querySelector(".hint");
    if (hint) hint.style.display = "none";
  });
});
async function tick() {
  try {
    const response = await fetch("/stats", { cache: "no-store" });
    const stats = await response.json();
    const parts = [];
    for (const name of ["raw", "annotated"]) {
      const item = stats[name];
      if (!item) { parts.push(name + ": нет кадров"); continue; }
      const age = item.age < 1 ? "<1" : item.age.toFixed(0);
      parts.push(name + ": " + item.fps.toFixed(1) + " fps, " + age + " c назад");
    }
    statusEl.textContent = parts.join("  ·  ");
    await refreshPeople();
  } catch (error) {
    statusEl.textContent = "сервер недоступен";
  }
}

function showCamera(camera) {
  cameraMode = camera.mode;
  autoButton.classList.toggle("active", cameraMode === "auto");
  manualButton.classList.toggle("active", cameraMode === "manual");
  const modeName = cameraMode === "auto" ? "авто" : "ручной";
  cameraStateEl.textContent = modeName + " · x=" + Math.round(camera.x) +
    " y=" + Math.round(camera.y);
  if (camera.image_width && camera.image_height) {
    miniMapOverlay.setAttribute(
      "viewBox", "0 0 " + camera.image_width + " " + camera.image_height
    );
    cameraRect.setAttribute("x", camera.x);
    cameraRect.setAttribute("y", camera.y);
    cameraRect.setAttribute("width", camera.view_width);
    cameraRect.setAttribute("height", camera.view_height);
    mapPositionEl.textContent = "x: " + Math.round(camera.x) +
      " ; y: " + Math.round(camera.y);
  }
}

async function refreshCamera() {
  try {
    const response = await fetch("/control", { cache: "no-store" });
    if (!response.ok) throw new Error("camera state unavailable");
    showCamera(await response.json());
  } catch (error) {
    cameraStateEl.textContent = "управление недоступно";
  }
}

async function refreshPeople() {
  const response = await fetch("/people", { cache: "no-store" });
  if (!response.ok) throw new Error("people list unavailable");
  const data = await response.json();
  peopleCountEl.textContent = String(data.total || 0);
  peopleListEl.replaceChildren();
  if (!data.people || data.people.length === 0) {
    const empty = document.createElement("li");
    empty.className = "empty-list";
    empty.textContent = "Пока никого не обнаружено";
    peopleListEl.appendChild(empty);
    return;
  }
  for (const person of data.people) {
    const row = document.createElement("li");
    row.className = "person-row";
    const coordinates = document.createElement("div");
    coordinates.className = "person-coordinate";
    coordinates.textContent = "Обнаружен человек по координатам: x: " +
      person.x + " ; y: " + person.y;
    const clothes = document.createElement("div");
    clothes.className = "person-clothes";
    const chip = document.createElement("span");
    chip.className = "color-chip";
    chip.style.backgroundColor = person.color_hex;
    chip.title = person.color;
    const colorLabel = document.createElement("span");
    colorLabel.textContent = "Одежда: " + person.color;
    clothes.append(chip, colorLabel);
    row.append(coordinates, clothes);
    peopleListEl.appendChild(row);
  }
}

async function sendControl(command) {
  try {
    const response = await fetch("/control", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(command),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "control failed");
    showCamera(result);
  } catch (error) {
    cameraStateEl.textContent = "управление недоступно";
  }
}

autoButton.addEventListener("click", () => sendControl({ mode: "auto" }));
manualButton.addEventListener("click", () => sendControl({ mode: "manual" }));
document.querySelectorAll("[data-move]").forEach((button) => {
  button.addEventListener("click", () => {
    sendControl({ direction: button.dataset.move });
  });
});
document.addEventListener("keydown", (event) => {
  const directions = {
    ArrowLeft: "left", ArrowRight: "right", ArrowUp: "up", ArrowDown: "down",
  };
  const direction = directions[event.key];
  if (!direction || event.target.closest("input, textarea, select")) return;
  event.preventDefault();
  sendControl({ direction });
});

tick();
setInterval(tick, 2000);
refreshCamera();
setInterval(refreshCamera, 300);
</script>
</body>
</html>
"""


class FrameHub:
    """Хранит последний JPEG каждого потока и будит MJPEG-клиентов."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._frames: dict[str, tuple[bytes, int, float]] = {}
        self._sequence = 0
        self._counts: dict[str, int] = {name: 0 for name in STREAMS}
        self._rates: dict[str, tuple[float, int, float]] = {
            name: (time.monotonic(), 0, 0.0) for name in STREAMS
        }

    def publish(self, name: str, jpeg: bytes) -> None:
        now = time.monotonic()
        with self._condition:
            self._sequence += 1
            self._frames[name] = (jpeg, self._sequence, time.time())
            self._counts[name] = self._counts.get(name, 0) + 1

            last_time, last_count, _ = self._rates.get(name, (now, 0, 0.0))
            elapsed = now - last_time
            if elapsed >= 1.0:
                self._rates[name] = (
                    now,
                    self._counts[name],
                    (self._counts[name] - last_count) / elapsed,
                )
            self._condition.notify_all()

    def wait(self, name: str, last_sequence: int,
             timeout: float = 10.0) -> tuple[bytes, int] | None:
        with self._condition:
            while True:
                item = self._frames.get(name)
                if item is not None and item[1] != last_sequence:
                    return item[0], item[1]
                if not self._condition.wait(timeout):
                    return None

    def snapshot(self, name: str) -> bytes | None:
        with self._condition:
            item = self._frames.get(name)
            return item[0] if item else None

    def stats(self) -> dict:
        now = time.time()
        with self._condition:
            result = {}
            for name in STREAMS:
                item = self._frames.get(name)
                rate = self._rates.get(name, (0.0, 0, 0.0))[2]
                result[name] = {
                    "fps": round(rate, 2),
                    "age": round(now - item[2], 2) if item else None,
                    "bytes": len(item[0]) if item else 0,
                    "frames": self._counts.get(name, 0),
                }
            return result


class _Handler(BaseHTTPRequestHandler):
    hub: FrameHub
    camera = None
    people = None
    map_jpeg = None
    server_version = "PTWeb/1.0"

    def log_message(self, _format, *_args):
        # Не засоряем консоль строкой на каждый кадр/клиент.
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send_bytes(PAGE.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/stats":
            self._send_bytes(
                json.dumps(self.hub.stats(), ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8",
            )
        elif path == "/control" and self.camera is not None:
            self._send_json(self.camera.state(time.perf_counter()))
        elif path == "/people":
            payload = self.people.list_people() if self.people is not None else {
                "total": 0, "people": []
            }
            self._send_json(payload)
        elif path == "/map.jpg" and self.map_jpeg is not None:
            self._send_bytes(self.map_jpeg, "image/jpeg")
        elif path.startswith("/stream/"):
            self._stream(path.rsplit("/", 1)[-1])
        elif path.startswith("/snapshot/"):
            self._snapshot(path.rsplit("/", 1)[-1])
        else:
            self.send_error(404, "Not found")

    def do_POST(self):
        if urlparse(self.path).path != "/control" or self.camera is None:
            self.send_error(404, "Not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 4096:
                raise ValueError("invalid request size")
            command = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(command, dict):
                raise ValueError("expected a JSON object")
            now = time.perf_counter()
            if "mode" in command:
                state = self.camera.set_mode(str(command["mode"]), now)
            elif "direction" in command:
                state = self.camera.move(str(command["direction"]), now)
            else:
                raise ValueError("expected mode or direction")
            self._send_json(state)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self._send_json({"error": str(exc)}, status=400)

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, payload: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _snapshot(self, name: str) -> None:
        jpeg = self.hub.snapshot(name)
        if jpeg is None:
            self.send_error(404, "No frame yet")
            return
        self._send_bytes(jpeg, "image/jpeg")

    def _stream(self, name: str) -> None:
        if name not in STREAMS:
            self.send_error(404, "Unknown stream")
            return

        self.send_response(200)
        self.send_header(
            "Content-Type", "multipart/x-mixed-replace; boundary=frame"
        )
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()

        last_sequence = -1
        try:
            while True:
                item = self.hub.wait(name, last_sequence)
                if item is None:
                    continue
                jpeg, last_sequence = item
                self.wfile.write(b"--frame\r\n")
                self.wfile.write(b"Content-Type: image/jpeg\r\n")
                self.wfile.write(
                    f"Content-Length: {len(jpeg)}\r\n\r\n".encode("ascii")
                )
                self.wfile.write(jpeg)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def start_server(hub: FrameHub, host: str = "0.0.0.0",
                 port: int = 8080, camera=None,
                 people=None, map_jpeg: bytes | None = None
                 ) -> tuple[ThreadingHTTPServer, threading.Thread]:
    handler = type(
        "PTWebHandler", (_Handler,),
        {"hub": hub, "camera": camera, "people": people, "map_jpeg": map_jpeg},
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=server.serve_forever, name="web-server", daemon=True
    )
    thread.start()
    return server, thread


def stop_server(server: ThreadingHTTPServer | None) -> None:
    if server is None:
        return
    try:
        server.shutdown()
    finally:
        server.server_close()
