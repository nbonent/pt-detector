#!/bin/bash
# Устанавливает systemd-службу pt-detector на плате. Запускать через sudo:
#   sudo ./deploy/install_service.sh
set -euo pipefail
cd "$(dirname "$0")/.."

install -m 0644 deploy/pt-detector.service /etc/systemd/system/pt-detector.service

# pt-detector.env — локальные параметры запуска; существующий не перезаписываем.
if [ ! -f pt-detector.env ]; then
    install -m 0644 deploy/pt-detector.env pt-detector.env
    owner="${SUDO_USER:-}"
    if [ -n "$owner" ]; then
        chown "$owner:$owner" pt-detector.env
    fi
fi

systemctl daemon-reload
systemctl enable pt-detector.service
systemctl restart pt-detector.service
sleep 2
systemctl --no-pager --lines=8 status pt-detector.service || true
