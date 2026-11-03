#!/usr/bin/env bash
# Обновление кода CareerVibe из распакованного релиза (без git).
#
# Запуск (от root, на сервере):
#   bash release.sh /tmp/careervibe-release-20261103
#
# Используется, когда пушить в GitHub нельзя и код приезжает архивом.
# Для git-репозитория есть deploy.sh — он делает то же самое через origin/main.
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/careervibe}
APP_USER=${APP_USER:-careervibe}
SERVICE=${SERVICE:-careervibe}
BACKUP_DIR=${BACKUP_DIR:-/var/backups/careervibe}
HEALTH_URL=${HEALTH_URL:-http://127.0.0.1:8000/healthz}
RELEASE_DIR=${1:-}

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mОШИБКА:\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "запускать нужно от root"
[[ -n "$RELEASE_DIR" && -d "$RELEASE_DIR/careervibe" ]] || die "укажите каталог релиза"
[[ -f "$APP_DIR/.env" ]] || die "нет $APP_DIR/.env — сначала выполните bootstrap.sh"

# shellcheck disable=SC1091
set -a; source "$APP_DIR/.env"; set +a
DB_PATH=${DATABASE_PATH:-$APP_DIR/instance/careervibe.db}

stamp=$(date +%Y%m%d-%H%M%S)
mkdir -p "$BACKUP_DIR"

log "Резервная копия базы"
if [[ -f "$DB_PATH" ]]; then
    cp "$DB_PATH" "$BACKUP_DIR/db-$stamp.sqlite"
    # оставляем последние 10 копий
    ls -1t "$BACKUP_DIR"/db-*.sqlite 2>/dev/null | tail -n +11 | xargs -r rm -f
fi

log "Копируем код"
rsync -a --delete \
    --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
    --exclude 'instance' --exclude '.env' \
    "$RELEASE_DIR"/ "$APP_DIR"/
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

log "Обновляем зависимости"
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"
chown -R "$APP_USER:$APP_USER" "$APP_DIR/.venv"

cd "$APP_DIR"
log "Применяем миграции"
sudo -u "$APP_USER" env FLASK_APP=manage "$APP_DIR/.venv/bin/flask" migrate

log "Перезапускаем $SERVICE"
systemctl restart "$SERVICE"

for attempt in $(seq 1 20); do
    if curl -fsS --max-time 3 "$HEALTH_URL" | grep -q '"status":"ok"'; then
        log "Сервис отвечает: $HEALTH_URL"
        sudo -u "$APP_USER" env FLASK_APP=manage "$APP_DIR/.venv/bin/flask" stats
        exit 0
    fi
    sleep 1
done

log "Сервис не ответил, последние логи:"
journalctl -u "$SERVICE" -n 60 --no-pager || true
die "обновление завершилось неудачно"
