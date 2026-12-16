# ptpeople для GStreamer

Элемент GStreamer, который находит людей на кадрах через YOLO (`.pt` на CPU или `.rknn` на NPU), рисует рамки и по умолчанию пропускает дальше только кадры с обнаруженным человеком. Кадр режется на тайлы 640 × 640 с перекрытием 96 px, рамки переносятся в координаты исходного изображения, дубли на стыках удаляются по IoU. PTS исходных кадров сохраняются.

## Эмулятор камеры по ортофотоплану + веб-интерфейс

В проект добавлен режим, где вместо камеры используется большой ортофотоплан:
по нему плавно движется окно размером с кадр, а результат уходит в браузер
двумя MJPEG-потоками — «сырой» и размеченный `ptpeople`.

| Файл | Назначение |
| --- | --- |
| `orthophoto_stream.py` | эмулятор камеры, `appsrc`, веб-вывод и/или окна GStreamer |
| `webui.py` | MJPEG-сервер и HTML-страница с двумя потоками |
| `native/ptpeople.c` | нативный GStreamer-плагин для RKNN NPU |
| `native/Makefile` | сборка `libgstptpeople.so` |
| `rknn_detector.py` | YOLO на NPU через `rknn-toolkit-lite2` |
| `convert_rknn.py` | конвертация `best.pt` → `best.rknn` (на x86 Linux) |
| `make_test_plan.py` | синтетический ортофотоплан для проверки |
| `web.ps1` / `web.sh` / `web.bat` | запуск веб-режима |

### Быстрый запуск

Windows:

```powershell
# один раз: тестовая картинка 12000x8000
.\.condaenv\python.exe make_test_plan.py --out plan_test.jpg --width 12000 --height 8000

# веб-интерфейс на http://127.0.0.1:8080/
.\web.ps1 plan_test.jpg

# свой план и порт
.\web.ps1 D:\maps\plan.tif -Port 8081
```

Linux / Orange Pi:

```bash
python3 make_test_plan.py --out plan_test.jpg --width 12000 --height 8000
chmod +x web.sh
./web.sh plan_test.jpg
# или:
python3 orthophoto_stream.py --image plan.tif --output web --web-port 8080
```

Откройте `http://<ip-платы>:8080/`. На странице два окна: сырой поток и
разметка. Камерой можно управлять автоматически или вручную: переключите
режим в панели, затем используйте стрелки на странице или клавиши `← ↑ → ↓`.
Слева отображается список подтверждённых в двух кадрах людей с доминирующим
цветом одежды и координатами центра в пикселях исходного плана. Порог модели
и порог для списка по умолчанию равны 60%; записи ниже порога в список не
попадают (порог списка меняется через `--min-confidence`). Перекрывающиеся
боксы одной детекции объединяются, чтобы один человек не создавал несколько
записей. Внизу по
центру находится мини-карта: уменьшенная копия плана с полупрозрачной зелёной
рамкой текущего кадра. На Orange Pi размер кадра по умолчанию 640×640.
Если план большой (TIFF), поставьте `libvips`:

```bash
sudo apt install libvips42 python3-pyvips
```

Полезные параметры:

| Параметр | Смысл |
| --- | --- |
| `--output web` | только браузер (по умолчанию) |
| `--output windows` | только окна GStreamer |
| `--output both` | и окна, и браузер (через `tee`) |
| `--duration 180` | секунд на проход плана в одну сторону |
| `--loop-mode pingpong` | `pingpong` / `loop` / `once` |
| `--zoom 1.4`, `--shake 2` | приближение и «дрожание» камеры |
| `--width 1280 --height 720` | размер кадра |
| `--model best.pt` | веса `ptpeople` (CPU) |
| `--model best.rknn` | веса `ptpeople` (NPU) |
| `--drop-empty` | вернуть старое поведение: не показывать кадры без людей |
| `--min-confidence 0.6` | порог уверенности для записей в веб-списке (0..1) |

По умолчанию для веба `drop-empty=false`: размеченное окно обновляется
каждый кадр, даже если людей нет. Если нужно, чтобы плагин, как раньше,
пропускал только кадры с людьми, добавьте `--drop-empty`.

Веб-эндпоинты: `/`, `/stream/raw`, `/stream/annotated`, `/snapshot/raw`,
`/snapshot/annotated`, `/stats`.

### Нативный GStreamer-плагин (Orange Pi / RK3588)

Для `gst-launch-1.0` на Orange Pi есть нативная реализация на C:
`native/ptpeople.c` → `libgstptpeople.so`. Она вызывает RKNN C API напрямую
и не зависит от Python plugin loader или `run.py`.

Сборка требует GStreamer development headers, `rknn_api.h` из RKNN SDK и
`librknnrt.so`:

```bash
make -C native \
    RKNN_API_DIR=/path/to/rknpu2/runtime/RK3588/Linux/librknn_api/include \
    RKNN_LIB_DIR="$HOME/lib"
make -C native install
./gst-env.sh gst-inspect-1.0 ptpeople
```

Запуск:

```bash
./gst-env.sh gst-launch-1.0 videotestsrc num-buffers=30 \
    ! video/x-raw,width=640,height=640,framerate=30/1 \
    ! videoconvert ! video/x-raw,format=BGR \
    ! ptpeople model=best.rknn confidence=0.6 drop-empty=false rknn-cores=2 \
    ! fakesink sync=false
```

Native элемент поддерживает `.rknn` фиксированного размера 640×640 и свойства
`confidence`, `iou`, `rknn-cores`, `overlap`, `interval`, `drop-empty`.
`gst-env.sh` выставляет rootless plugin path и runtime RKNN 2.5.0.

### Python-бэкенд RKNN / CPU

`plugins/python/ptpeople.py` — альтернативный Python-элемент для запуска через
`run.py`/`orthophoto_stream.py`; он выбирает `.pt` на CPU или `.rknn` через
`rknnlite`. Нативный C-плагин для `gst-launch` работает только с `.rknn`.

Python-реализация дополнительно принимает свойства:

```
backend=auto|cpu|rknn
rknn-cores=auto|0|1|2|0_1_2
rknn-layout=nhwc|nchw
rknn-norm=none|255|mean_std
rknn-labels=/path/labels.txt
```

Модель конвертируется на x86 Linux с `rknn-toolkit2` (не на плате):

```bash
python3 convert_rknn.py --weights best.pt --out best.rknn \
    --platform rk3588 --video input.mp4 --calib-count 120
```

Затем на плате (Python-обёртка):

```bash
python3 orthophoto_stream.py --image plan.tif --model best.rknn \
    --width 1280 --height 720 --output web
```

На Orange Pi 5 / 5B / 5 Plus (`RK3588`) используется
`RKNN_NPU_CORE_0_1_2`, на 3B (`RK3566`) — `rknn-cores=0`. Проверка runtime:

```bash
python3 -c "from rknnlite.api import RKNNLite; print('rknnlite OK')"
ldconfig -p | grep rknn
```

Если `.rknn` ещё нет, можно проверить весь тракт на CPU: `--model best.pt`.


## Быстрый старт

### Windows

1. Распакуйте архив в любую папку (кириллица и пробелы в пути допустимы).
2. Дважды щёлкните `demo.bat`. При первом запуске он сам создаст окружение `.condaenv` (GStreamer + Python + torch, ~2–3 ГБ с кэшем пакетов, нужен интернет, несколько минут) и откроет окно с результатом.
3. Свои конвейеры запускайте через `run.ps1`, запись в файл — через `record.bat`.

Права администратора и отдельная установка GStreamer не нужны: всё лежит в `.condaenv` внутри папки проекта. Если PowerShell блокирует скрипты, запускайте так:

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

`demo.bat` и `record.bat` уже вызывают PowerShell с этим флагом.

### Linux / Orange Pi

```bash
chmod +x setup.sh run.sh gst-env.sh
./setup.sh
```

`setup.sh` ставит системные пакеты GStreamer (нужен `sudo`), создаёт `.venv` с `--system-site-packages` и устанавливает `ultralytics`.

## Запуск

Windows — `run.ps1`, Linux — `run.sh`; строка конвейера одинаковая:

```powershell
.\run.ps1 'filesrc location=input.mp4 ! decodebin ! videoconvert ! video/x-raw,format=BGR,interlace-mode=progressive ! ptpeople model=best.pt person-class=0 interval=1 ! fakesink sync=false'
```

```bash
./run.sh 'filesrc location=input.mp4 ! decodebin ! videoconvert ! video/x-raw,format=BGR,interlace-mode=progressive ! ptpeople model=best.pt person-class=0 interval=1 ! fakesink sync=false'
```

- Просмотр: замените хвост на `! videoconvert ! autovideosink`.
- Запись: `! videoconvert ! video/x-raw,format=I420 ! x264enc tune=zerolatency ! matroskamux ! filesink location=people.mkv`.
- Проверка установки: `check.ps1` (Windows) или `./run.sh` с коротким клипом.

Для нативного `gst-launch-1.0` на Orange Pi:

```bash
./gst-env.sh gst-inspect-1.0 ptpeople
./gst-env.sh gst-launch-1.0 filesrc location=input.mp4 ! decodebin ! videoconvert ! video/x-raw,format=BGR,interlace-mode=progressive ! ptpeople model=best.rknn confidence=0.6 ! fakesink
```

На Windows загрузчик Python-плагинов в conda-сборке отсутствует (`gstpython.dll` без `gst_plugin_desc`), поэтому `gst-launch-1.0` элемент не увидит. Там работает только запуск через `run.py` / `run.ps1`.

## Устройство плагина

| Файл | Назначение |
| --- | --- |
| `plugins/python/ptpeople.py` | сам элемент `ptpeople` |
| `native/ptpeople.c` | нативная реализация `ptpeople` для GStreamer/RKNN |
| `native/Makefile` | собирает и устанавливает `libgstptpeople.so` |
| `tilecore.py` | нарезка на тайлы, пересчёт координат, удаление дублей |
| `run.py` | регистрирует элемент в процессе Python и запускает конвейер |
| `run.ps1` / `run.sh` | выставляют окружение и вызывают `run.py` |
| `install.ps1` / `setup.sh` | установка зависимостей |
| `check.ps1` / `check.py` | диагностика окружения и весов |

Элемент — наследник `GstBase.BaseTransform` (обработка на месте, без копирования кадра):

```python
class PtPeople(GstBase.BaseTransform):
    __gstmetadata__ = ("Tiled PT person detector", "Filter/Video",
                       "Outputs annotated positive frames", "PtPeople")
    __gsttemplates__ = (sink, src)  # video/x-raw,format=BGR,interlace-mode=progressive
    model = GObject.Property(type=str, default="")
    person_class = GObject.Property(type=int, default=0)
    interval = GObject.Property(type=int, default=1)
    overlap = GObject.Property(type=int, default=96)
    confidence = GObject.Property(type=float, default=0.6)
    iou = GObject.Property(type=float, default=0.45)
```

Что происходит по кадрам:

1. `do_start` один раз загружает `YOLO(model)`, проверяет, что это `detect`-модель и что `person-class` есть в `names`.
2. `do_set_caps` запоминает ширину, высоту, stride и offset из `GstVideo.VideoInfo`.
3. `do_transform_ip` для каждого кадра:
   - если `index % interval != 0` — кадр не анализируется и отбрасывается (`CUSTOM_SUCCESS`);
   - содержимое буфера копируется в `bytearray` и отображается как массив `numpy` BGR (учитываются stride и offset);
   - `tilecore.detect` режет кадр на тайлы, гоняет модель, переводит рамки в координаты кадра и удаляет дубли по IoU;
   - если рамок нет — кадр отбрасывается; если есть — рисуются зелёные рамки и кадр уходит дальше (`OK`).
4. `__gstelementfactory__ = ("ptpeople", Gst.Rank.NONE, PtPeople)` позволяет загрузчику плагинов найти элемент.

Два способа регистрации:

- **В процессе (Windows и Linux):** `run.py` делает `Gst.Element.register(None, "ptpeople", ...)` и сразу разбирает строку конвейера. Ничего не устанавливается в систему.
- **Через загрузчик плагинов (Linux):** файл `plugins/python/ptpeople.py` лежит в `GST_PLUGIN_PATH`, а проект — в `PYTHONPATH`; после этого `gst-inspect-1.0 ptpeople` и `gst-launch-1.0` видят элемент. Это и делает `gst-env.sh`.

## Настройки

| Свойство | По умолчанию | Смысл |
| --- | --- | --- |
| `model` | — | путь к весам `.pt`, загружаются один раз при старте |
| `person-class` | 0 | индекс класса человека в модели |
| `interval` | 1 | обрабатывать каждый N-й кадр, начиная с первого |
| `overlap` | 96 | перекрытие тайлов в пикселях, тайл 640 × 640 |
| `confidence` | 0.6 | порог уверенности |
| `iou` | 0.45 | порог NMS и удаления дублей на стыках |
| `backend` | auto | `cpu` (Ultralytics), `rknn` (NPU) или `auto` по расширению модели |
| `rknn-cores` | auto | `auto`, `0`, `1`, `2`, `0_1_2` |
| `rknn-layout` | nhwc | раскладка входа модели |
| `rknn-norm` | none | нормализация входа: `none`, `255`, `mean_std` |
| `rknn-labels` | — | файл классов для декодера RKNN |
| `drop-empty` | true | `false` — пропускать все кадры, даже без людей |

На краю кадра тайл сдвигается внутрь, маленькое изображение дополняется до 640 × 640 серым (114). Разрешение берётся из входного потока, перед элементом обязателен `videoconvert`, для чересстрочного видео — `deinterlace`.

## Результаты проверки

Замеры на Ryzen 5 5600XT (6 ядер, torch 2.15 CPU), вход 1104 × 672, 864 кадра:

| Конвейер | Время | Результат |
| --- | --- | --- |
| `interval=1 ! fakesink sync=false` | 160,2 с | 5,4 обработанных кадра/с, все 864 кадра прошли через детектор |
| `interval=5 ! fakesink sync=false` | 62,5 с | 173 кадра через детектор, остальные только декодируются |
| `interval=5` + запись `people.mkv` | 64,1 с | 151 кадр с детекциями, рамки на месте |
| `interval=1 ! autovideosink` | 18,7 с (60 кадров) | окно открывается, ошибок нет |

Инференс кадра 1920 × 1080 (8 тайлов) занимает около 0,27 с (~3,7 кадра/с). Это замеры на ПК; на Orange Pi 5 Pro пропускную способность ещё нужно измерить.

## Ограничения

- `best.pt` — 3,0 млн параметров, один класс `person` (индекс 0), обучен от `yolov8n.pt` (см. `args.yaml`). В разметке `mixed_dataset` объекты около 10 × 17 px, поэтому модель уверенно находит только очень мелких людей: на бытовых снимках и крупных планах срабатывает на фрагменты (обувь, лица). Для приёмки подавайте кадры из своей предметной области.
- `input.mp4` в комплекте — тестовая запись экрана; замените её своим видео.
- Если ни на одном кадре человека нет, выходной файл может не содержать воспроизводимой дорожки.
- Версия `.pt` считает на CPU; для NPU нужна отдельная `.rknn`-модель (см. `convert_rknn.py`).
