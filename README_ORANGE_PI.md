# pt-detector на Orange Pi 5 Pro (NPU RK3588)

Проверено на `orangepi5pro`, Ubuntu 20.04, Python 3.8, GStreamer 1.16,
RKNPU driver 0.9.6.

## Запуск

На плате:

```bash
cd ~/pt-detector
./run_web_npu.sh
```

Открыть: **`http://<IP-платы>:8080/`**

Над рамкой человека отображается `person 87%` — уверенность модели в
детекции (исходный score от 0 до 1, показан в процентах).

## Автозапуск при включении платы (systemd)

Служба `pt-detector.service` запускает `run_web_npu.sh` при загрузке платы
и поднимает поток снова, если процесс упал:

```bash
systemctl status pt-detector          # состояние и последние строки лога
journalctl -u pt-detector -f          # лог в реальном времени
sudo systemctl restart pt-detector    # перезапуск
sudo systemctl stop pt-detector       # остановка
sudo systemctl disable pt-detector    # убрать из автозапуска
```

Юнит установлен в `/etc/systemd/system/pt-detector.service`
(`Type=simple`, `Restart=always`, `RestartSec=3`, `User=orangepi`).
Копия лежит в репозитории: `deploy/pt-detector.service`, шаблон параметров —
`deploy/pt-detector.env`. Переустановить или поставить заново:

```bash
cd ~/pt-detector
sudo ./deploy/install_service.sh
```
Параметры запуска (`IMAGE`, `MODEL`, `WEB_PORT`, `WIDTH`, `HEIGHT`, `FPS`,
`JPEG_QUALITY`, `CONFIDENCE`, `MIN_CONFIDENCE`) задаются в
`~/pt-detector/pt-detector.env`;
после правки — `sudo systemctl restart pt-detector`. Так как `IMAGE`
относителен, загруженный через веб снимок подставляется явным аргументом
`--image uploads/...` только до перезапуска службы: после рестарта
используется значение из `pt-detector.env` (по умолчанию `plan_test.jpg`).

Кнопка **⟳ Перезапустить процесс** гасит потоки и перезапускает процесс
через `execv`: PID не меняется, поэтому systemd этого не замечает и
`NRestarts` не растёт. Аварийное завершение процесса, наоборот, поднимается
`Restart=always` через 3 секунды с теми же аргументами.

Перед первым запуском службы остановите ручной экземпляр
(`pkill -f orthophoto_stream.py`), иначе порт 8080 будет занят и служба
не сможет стартовать.

В веб-панели есть режимы **Автоматически** и **Ручной режим**. В ручном
режиме перемещайте камеру кнопками со стрелками или клавишами `← ↑ → ↓`.
Нажатие стрелки в автоматическом режиме также переключает управление на
ручное; при возврате в авто камера продолжает маршрут с ближайшей его точки.
Размер кадра по умолчанию — **640×640**. Внизу по центру страницы показана
мини-карта исходного плана, уменьшенная до 320×240 или меньше; полупрозрачная
зелёная рамка показывает текущую область кадра.

Слева показывается список уникальных обнаружений. Порог модели (`CONFIDENCE`)
и порог для списка (`MIN_CONFIDENCE`) по умолчанию равны 60%. Запись появляется
после детекции человека в двух кадрах с уверенностью не ниже порога;
параметр списка можно изменять через `MIN_CONFIDENCE` в `pt-detector.env`
или `--min-confidence` (значение от 0 до 1). Перекрывающиеся боксы
объединяются, чтобы повторная детекция одного человека не создавала
дополнительные записи. Запись содержит координаты
центра `x; y` в пикселях исходного плана и цвет одежды.
Цвет выбирается по самой большой HSV-маске в центральной части бокса
(чёрный, белый, серый, красный, оранжевый, жёлтый, зелёный, голубой,
синий, фиолетовый, розовый, коричневый). Повторное обнаружение объединяется
с существующей записью, если цвет совпадает и центр находится в радиусе
50 px либо примерно на той же горизонтальной/вертикальной линии (допуск 8 px).
Строки выводятся в формате `Обнаружен человек по координатам: x: ... ; y: ...`
и `Одежда: цвет`.

Остановить:

```bash
pkill -f orthophoto_stream.py
```

`run_web_npu.sh` можно настраивать переменными окружения:

```bash
WIDTH=800 HEIGHT=800 ./run_web_npu.sh
IMAGE=/path/to/plan.tif WEB_PORT=8080 ./run_web_npu.sh
```

По умолчанию FPS не ограничен (`--fps 0`): генератор выдаёт кадры с
максимальной для платы скоростью, а инференс обрабатывает их с собственной
максимальной скоростью. Если нужен фиксированный предел, задайте `FPS`,
например `FPS=8`.

## Веб-панель: перезапуск и свой снимок

Над потоками есть две кнопки:

- **⟳ Перезапустить процесс** (`POST /restart`) — процесс перезапускается
  тем же интерпретатором через `execv`, поэтому окружение `gst-env.sh`
  (plugin path и RKNN 2.5.0 в приватном mount namespace) сохраняется.
  Камера и список найденных людей начинаются заново, MJPEG-потоки в
  браузере переподключаются сами.
- **Загрузить снимок** (`POST /upload`) — вместо статического
  `plan_test.jpg` можно подставить свой кадр: JPEG/PNG/TIFF до 64 МБ и до
  12000 px по стороне. Сервер проверяет файл через OpenCV, пересохраняет
  его в `uploads/<имя>-<дата>.jpg` (JPEG q92), оставляет пять последних
  загрузок и сразу перезапускается с `--image uploads/...`. Новый снимок
  подхватывают и мини-карта, и авто-маршрут; он действует до следующего
  запуска из терминала.

Текущий снимок и его размеры отдаёт `GET /image`:

```bash
curl -s http://<IP-платы>:8080/image
# {"name": "plan_test.jpg", "width": 4056, "height": 3040}
```

Очень большие TIFF-планы лучше запускать через
`IMAGE=/path/to/plan.tif ./run_web_npu.sh`: веб-форма держит файл в памяти
и рассчитана на обычные снимки, а не на многослойные гигабайтные TIFF.

## Нативный GStreamer-плагин

На плате собран и установлен нативный C-плагин
`~/.local/lib/gstreamer-1.0/libgstptpeople.so` из `native/ptpeople.c`.
Это не Python-элемент и не требует `run.py` или gst-python loader.
`gst-env.sh` задаёт пользовательский plugin path и использует RKNN runtime
2.5.0 в приватном mount namespace.

Проверить обнаружение элемента:

```bash
cd ~/pt-detector
./gst-env.sh gst-inspect-1.0 ptpeople
```

Запустить обычный GStreamer pipeline:

```bash
./gst-env.sh gst-launch-1.0 -e \
  videotestsrc num-buffers=30 \
  ! video/x-raw,width=640,height=640,framerate=30/1 \
  ! videoconvert ! video/x-raw,format=BGR \
  ! ptpeople model=best.rknn confidence=0.6 drop-empty=false \
      rknn-cores=2 overlap=96 interval=1 \
  ! fakesink sync=false
```

Поддерживаются свойства `model`, `confidence`, `iou`, `rknn-cores`,
`drop-empty`, `overlap` и `interval`. Плагин рассчитан на фиксированную
RKNN-модель YOLO с входом 640×640 и выходом `[1,5,N]`/`[1,N,5]`.

Для пересборки нужны GStreamer development headers, C compiler, `rknn_api.h`
из RKNN SDK и runtime library. На этой плате:

```bash
make -C native \
  RKNN_API_DIR=/path/to/rknpu2/runtime/RK3588/Linux/librknn_api/include \
  RKNN_LIB_DIR="$HOME/lib"
make -C native install
```

## Что установлено (без sudo, в профиль пользователя `orangepi`)

- Python-зависимости веб-обёртки (`numpy`, OpenCV, PyGObject overrides) лежат
  в пользовательском окружении; сам native GStreamer plugin работает на C;
- `librknnrt.so 2.5.0` лежит в `~/lib/librknnrt.so`; системный runtime
  платы — 1.4.0 и модель 2.x не грузит. Лаунчер подменяет его на 2.5.0
  только внутри приватного mount namespace (`unshare -rm`), поэтому sudo
  не нужен и системные файлы не меняются;
- модель `last.rknn` — **FP16**, получена из checkpoint, совпадающего
  побайтно с `last.pt`; модель `best.rknn` содержит те же веса.
  Исходная конвертация выполнена `rknn-toolkit2 2.3.2`
  под `rk3588`. INT8-вариант (`best_int8.rknn`) не используется: при
  квантовании канал уверенности обнулялся.

## Проверка NPU через native plugin

Проверочная команда `gst-env.sh gst-launch-1.0 ... ! ptpeople model=best.rknn
... ! fakesink` загружает модель через C API `librknnrt` и выполняет
инференс напрямую из нативного GStreamer-элемента.

## Данные, не включаемые в репозиторий

Веса и исходные изображения/видео не хранятся в Git. В текущей установке
совместимый `last.rknn` лежит в корне проекта; модель для systemd задаётся
переменной `MODEL` в `pt-detector.env`. При необходимости тестовый план
можно создать через `make_test_plan.py`.

## Переконвертировать модель (на x86)

```bash
python3 convert_rknn.py --weights best.pt --out best.rknn \
    --platform rk3588 --video input.mp4 --calib-count 120 --no-quant
```

## Совместимость с Python 3.8 / GStreamer 1.16

В проекте уже поправлены:

- `orthophoto_stream.py` — backport `argparse.BooleanOptionalAction`;
  `appsrc max-buffers=4` заменён на `max-bytes=0` (в GStreamer 1.16 нет
  свойства `max-buffers`);
- `plugins/python/ptpeople.py` — `GstVideo.VideoInfo` через `from_caps`
  на старых GStreamer.
