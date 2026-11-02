#!/usr/bin/env bash
# Деплой CareerVibe на сервер.
#
# Использование (на сервере, от root или через sudo):
#   /opt/careervibe/deploy/deploy.sh
#
# Скрипт идемпотентен: обновляет код, зависимости, применяет миграции,
# перезапускает сервис и проверяет, что приложение ответило.
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/careervibe}
APP_USER=${APP_USER:-careervibe}
SERVICE=${SERVICE:-careervibe}
HEALTH_URL=${HEALTH_URL:-http://127.0.0.1:8000/healthz}
BRANCH=${BRANCH:-main}

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mОШИБКА:\033[0m %s\n' "$*" >&2; exit 1; }

[[ -d "$APP_DIR/.git" ]] || die "нет git-репозитория в $APP_DIR"
[[ -f "$APP_DIR/.env" ]] || die "нет $APP_DIR/.env (см. deploy/env.example)"

cd "$APP_DIR"

log "Обновляем код из origin/$BRANCH"
sudo -u "$APP_USER" git fetch --prune origin
sudo -u "$APP_USER" git reset --hard "origin/$BRANCH"

log "Обновляем зависимости"
if [[ ! -x .venv/bin/pip ]]; then
    sudo -u "$APP_USER" python3 -m venv .venv
fi
sudo -u "$APP_USER" .venv/bin/pip install --quiet --upgrade pip
sudo -u "$APP_USER" .venv/bin/pip install --quiet -r requirements.txt

log "Применяем миграции"
sudo -u "$APP_USER" env FLASK_APP=manage .venv/bin/flask migrate

log "Проверяем конфигурацию приложения"
sudo -u "$APP_USER" env FLASK_APP=manage .venv/bin/flask stats >/dev/null

log "Перезапускаем systemd-сервис $SERVICE"
systemctl restart "$SERVICE"

for attempt in $(seq 1 20); do
    if curl -fsS --max-time 3 "$HEALTH_URL" | grep -q '"status":"ok"'; then
        log "Сервис отвечает: $HEALTH_URL"
        systemctl --no-pager --lines=0 status "$SERVICE" | head -5
        exit 0
    fi
    sleep 1
done

log "Сервис не ответил, последние логи:"
journalctl -u "$SERVICE" -n 50 --no-pager || true
die "деплой завершился неудачно"
