#!/usr/bin/env bash
# Первая установка CareerVibe на чистый сервер.
#
# Запуск (от root, на сервере):
#   bash bootstrap.sh /tmp/careervibe-release
# где /tmp/careervibe-release — распакованный каталог с кодом (из deploy/remote-deploy.sh).
#
# Скрипт идемпотентен: повторный запуск не ломает установку, а доводит её до рабочего
# состояния. Перед изменениями делает резервную копию каталога приложения и базы.
set -euo pipefail

APP_DIR=${APP_DIR:-/opt/careervibe}
DATA_DIR=${DATA_DIR:-/var/lib/careervibe}
LOG_DIR=${LOG_DIR:-/var/log/careervibe}
BACKUP_DIR=${BACKUP_DIR:-/var/backups/careervibe}
APP_USER=${APP_USER:-careervibe}
SERVICE=${SERVICE:-careervibe}
SITE_NAME=${SITE_NAME:-careervibe.ru}
RELEASE_DIR=${1:-}

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mОШИБКА:\033[0m %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "запускать нужно от root"
[[ -n "$RELEASE_DIR" && -d "$RELEASE_DIR/careervibe" ]] || die "укажите каталог с кодом: bootstrap.sh /path/to/release"

# --- 1. Пакеты ---------------------------------------------------------------
log "Ставим системные пакеты"
export DEBIAN_FRONTEND=noninteractive
# на свежем сервере apt-daily может держать блокировку пакетного менеджера
for _ in $(seq 1 100); do
    if ! fuser /var/lib/dpkg/lock-frontend /var/lib/dpkg/lock /var/lib/apt/lists/lock >/dev/null 2>&1; then
        break
    fi
    sleep 3
done
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip nginx rsync curl ca-certificates sudo \
    >/dev/null

# --- 2. Пользователь и каталоги ---------------------------------------------
if ! id "$APP_USER" >/dev/null 2>&1; then
    log "Создаём системного пользователя $APP_USER"
    useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
fi

mkdir -p "$APP_DIR" "$DATA_DIR" "$LOG_DIR" "$BACKUP_DIR" /var/www/certbot
chown -R "$APP_USER:$APP_USER" "$APP_DIR" "$DATA_DIR" "$LOG_DIR"

# --- 3. Резервная копия того, что уже есть ----------------------------------
if [[ -d "$APP_DIR/careervibe" ]]; then
    stamp=$(date +%Y%m%d-%H%M%S)
    log "Сохраняем копию текущей установки в $BACKUP_DIR/$stamp.tar.gz"
    tar czf "$BACKUP_DIR/$stamp.tar.gz" \
        --exclude="$APP_DIR/.venv" --exclude="$APP_DIR/instance/uploads" \
        -C "$(dirname "$APP_DIR")" "$(basename "$APP_DIR")" 2>/dev/null || true
fi

# --- 4. Код -----------------------------------------------------------------
log "Копируем код в $APP_DIR"
rsync -a --delete \
    --exclude '.git' --exclude '.venv' --exclude '__pycache__' \
    --exclude 'instance' --exclude '.env' \
    "$RELEASE_DIR"/ "$APP_DIR"/
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

# --- 5. Окружение -----------------------------------------------------------
if [[ ! -f "$APP_DIR/.env" ]]; then
    log "Создаём .env из deploy/env.example"
    secret=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')
    sed -e "s|^SECRET_KEY=.*|SECRET_KEY=$secret|" \
        -e "s|^DATABASE_PATH=.*|DATABASE_PATH=$DATA_DIR/careervibe.db|" \
        -e "s|^UPLOAD_DIR=.*|UPLOAD_DIR=$DATA_DIR/uploads|" \
        -e "s|^SITE_URL=.*|SITE_URL=https://$SITE_NAME|" \
        "$APP_DIR/deploy/env.example" > "$APP_DIR/.env"
    chown "$APP_USER:$APP_USER" "$APP_DIR/.env"
    chmod 600 "$APP_DIR/.env"
    warn "Проверьте $APP_DIR/.env: MAIL_*, PAYMENTS_MODE, LLM_* по необходимости"
else
    log ".env уже есть — не трогаем"
fi

# shellcheck disable=SC1091
set -a; source "$APP_DIR/.env"; set +a
DB_PATH=${DATABASE_PATH:-$DATA_DIR/careervibe.db}
UPLOAD_PATH=${UPLOAD_DIR:-$DATA_DIR/uploads}
mkdir -p "$(dirname "$DB_PATH")" "$UPLOAD_PATH"
chown -R "$APP_USER:$APP_USER" "$(dirname "$DB_PATH")" "$UPLOAD_PATH"

# --- 6. Python-окружение ----------------------------------------------------
log "Готовим виртуальное окружение"
if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
    python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"
chown -R "$APP_USER:$APP_USER" "$APP_DIR/.venv"

# --- 7. База ----------------------------------------------------------------
cd "$APP_DIR"
run_app() { sudo -u "$APP_USER" env FLASK_APP=manage "$APP_DIR/.venv/bin/flask" "$@"; }

detect_version() {
    "$APP_DIR/.venv/bin/python" - "$1" <<'PYV1'
import sqlite3, sys
try:
    connection = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
    columns = {row[1] for row in connection.execute("PRAGMA table_info(users)")}
    connection.close()
except Exception:
    print("unknown")
else:
    if not columns:
        print("empty")
    elif "role" in columns:
        print("v2")
    else:
        print("v1")
PYV1
}

LEGACY_DB="$DATA_DIR/legacy-v1.db"
LEGACY_UPLOADS=""
for candidate in "$DB_PATH" "$APP_DIR/instance/careervibe.db"; do
    [[ -f "$candidate" ]] || continue
    version=$(detect_version "$candidate")
    case "$version" in
        v1)
            warn "Найдена база первой версии: $candidate"
            if [[ -f "$LEGACY_DB" ]]; then
                warn "Копия уже сохранена в $LEGACY_DB — файл не перезаписываем"
            else
                mv "$candidate" "$LEGACY_DB"
                chown "$APP_USER:$APP_USER" "$LEGACY_DB"
            fi
            for uploads_guess in "$APP_DIR/instance/uploads" "$APP_DIR/static/uploads"; do
                if [[ -z "$LEGACY_UPLOADS" && -d "$uploads_guess" ]]; then
                    LEGACY_UPLOADS="$uploads_guess"
                fi
            done
            ;;
        empty)
            rm -f "$candidate"
            ;;
    esac
done

if [[ -f "$LEGACY_DB" ]]; then
    warn "Импорт данных: run_app import-v1 --from $LEGACY_DB --uploads ${LEGACY_UPLOADS:-<каталог старых файлов>}"
fi

log "Создаём схему и применяем миграции"
run_app init-db >/dev/null
run_app migrate

# --- 8. systemd -------------------------------------------------------------
log "Устанавливаем systemd-юнит"
install -m 644 "$APP_DIR/deploy/careervibe.service" /etc/systemd/system/"$SERVICE".service
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1 || true
systemctl restart "$SERVICE"

# --- 9. nginx ---------------------------------------------------------------
log "Настраиваем nginx"
if [[ -f "/etc/letsencrypt/live/$SITE_NAME/fullchain.pem" ]]; then
    install -m 644 "$APP_DIR/deploy/nginx.conf" /etc/nginx/sites-available/careervibe.conf
else
    install -m 644 "$APP_DIR/deploy/nginx-http.conf" /etc/nginx/sites-available/careervibe.conf
    warn "Сертификата нет: включён HTTP-конфиг. После certbot замените конфиг на deploy/nginx.conf"
fi

nginx -t
mkdir -p /etc/nginx/sites-enabled
ln -sf /etc/nginx/sites-available/careervibe.conf /etc/nginx/sites-enabled/careervibe.conf
rm -f /etc/nginx/sites-enabled/default
systemctl enable nginx >/dev/null 2>&1 || true
systemctl reload nginx || systemctl restart nginx

# --- 10. Проверка -----------------------------------------------------------
log "Проверяем приложение"
for attempt in $(seq 1 20); do
    if curl -fsS --max-time 3 http://127.0.0.1:8000/healthz | grep -q '"status":"ok"'; then
        log "Приложение отвечает на 127.0.0.1:8000"
        break
    fi
    sleep 1
    [[ $attempt -eq 20 ]] && { journalctl -u "$SERVICE" -n 50 --no-pager; die "сервис не поднялся"; }
done

log "Проверяем nginx"
curl -fsS --max-time 5 -H "Host: $SITE_NAME" http://127.0.0.1/healthz | grep -q '"status":"ok"' \
    && log "nginx проксирует запросы" \
    || warn "nginx не отдал /healthz — проверьте nginx -t и логи"

cat <<EOF

Готово. Дальше:

  1. Заполните $APP_DIR/.env (почта, платежи, LLM) и перезапустите:
       sudo systemctl restart $SERVICE
  2. Выпустите сертификат:
       apt-get install -y certbot python3-certbot-nginx
       certbot --nginx -d $SITE_NAME -d www.$SITE_NAME
       install -m 644 $APP_DIR/deploy/nginx.conf /etc/nginx/sites-available/careervibe.conf
       nginx -t && systemctl reload nginx
  3. Если была база первой версии:
       sudo -u $APP_USER env FLASK_APP=manage $APP_DIR/.venv/bin/flask \\
         import-v1 --from $DATA_DIR/legacy-v1.db --uploads $APP_DIR/instance/uploads
  4. Демо-данные (только для тестового стенда):
       sudo -u $APP_USER env FLASK_APP=manage $APP_DIR/.venv/bin/flask seed

EOF
