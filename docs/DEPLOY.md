# Развёртывание и эксплуатация

## 1. Требования

- Linux (проверено на Debian 12 / Ubuntu 22.04), Python 3.11+, nginx, sqlite3.
- Пользователь `careervibe` без `/bin/bash` (домашний каталог `/opt/careervibe`).
- Каталоги: `/opt/careervibe` (код), `/var/lib/careervibe` (база и загрузки),
  `/var/log/careervibe` (логи).

## 2. Первичная установка

```bash
# пакеты
apt-get update && apt-get install -y python3 python3-venv nginx sqlite3 curl

# пользователь и каталоги
useradd --system --home /opt/careervibe --shell /usr/sbin/nologin careervibe
mkdir -p /opt/careervibe /var/lib/careervibe/uploads /var/log/careervibe
chown -R careervibe:careervibe /opt/careervibe /var/lib/careervibe /var/log/careervibe

# код
sudo -u careervibe git clone https://github.com/Y-deva/careervibe.git /opt/careervibe
sudo -u careervibe python3 -m venv /opt/careervibe/.venv
sudo -u careervibe /opt/careervibe/.venv/bin/pip install -r /opt/careervibe/requirements.txt

# конфигурация
sudo -u careervibe cp /opt/careervibe/deploy/env.example /opt/careervibe/.env
chmod 600 /opt/careervibe/.env
# отредактируйте SECRET_KEY, SITE_URL, CONTACT_EMAIL

# схема и администратор
cd /opt/careervibe
sudo -u careervibe env FLASK_APP=manage .venv/bin/flask init-db
sudo -u careervibe env FLASK_APP=manage .venv/bin/flask create-admin admin@careervibe.ru
```

## 3. systemd

```bash
cp /opt/careervibe/deploy/careervibe.service /etc/systemd/system/careervibe.service
systemctl daemon-reload
systemctl enable careervibe
systemctl start careervibe
systemctl status careervibe --no-pager
```

Юнит запускает gunicorn на `127.0.0.1:8000` (3 воркера × 4 потока), перезапускает при падении,
ограничивает права процесса. Логи: `journalctl -u careervibe -f`, файлы в `/var/log/careervibe/`.

## 4. nginx и TLS

```bash
cp /opt/careervibe/deploy/nginx.conf /etc/nginx/sites-available/careervibe.conf
ln -s /etc/nginx/sites-available/careervibe.conf /etc/nginx/sites-enabled/
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx

apt-get install -y certbot python3-certbot-nginx
certbot --nginx -d careervibe.ru -d www.careervibe.ru
```

После получения сертификата включите в `.env`:

```
TRUST_PROXY=1
HSTS_ENABLED=1
SESSION_COOKIE_SECURE=1
SITE_URL=https://careervibe.ru
```

и перезапустите сервис.

## 5. Обновление кода

```bash
sudo /opt/careervibe/deploy/deploy.sh
```

Скрипт делает `git fetch`, `git reset --hard origin/main`, обновляет зависимости, применяет
миграции, перезапускает сервис и ждёт ответа `/healthz`. Если сервис не поднялся, печатает
последние строки журнала и выходит с ошибкой.

Ручной эквивалент последнего шага после правки кода:

```bash
sudo systemctl restart careervibe
curl -fsS http://127.0.0.1:8000/healthz
```

## 6. Резервное копирование

```bash
# база: безопасный снимок на работающей базе
sqlite3 /var/lib/careervibe/careervibe.db ".backup '/var/backups/careervibe-$(date +%F).db'"

# файлы
tar -czf /var/backups/careervibe-uploads-$(date +%F).tar.gz -C /var/lib/careervibe uploads
```

В cron — ежедневно, хранение 14 дней. Загрузки и база лежат вне каталога кода, поэтому деплой их
не затрагивает.

## 7. Проверки после деплоя

```bash
systemctl is-active careervibe          # active
curl -fsS https://careervibe.ru/healthz # {"status":"ok",...}
curl -sI https://careervibe.ru | grep -i strict-transport-security
sudo -u careervibe sqlite3 /var/lib/careervibe/careervibe.db "PRAGMA integrity_check;"
```

## 8. Если что-то сломалось

```bash
journalctl -u careervibe -n 100 --no-pager   # ошибки приложения
tail -100 /var/log/nginx/careervibe.error.log
sudo -u careervibe env FLASK_APP=manage /opt/careervibe/.venv/bin/flask stats
```

Откат: `git reset --hard <предыдущий коммит>`, `deploy.sh`, при необходимости восстановить базу из
бэкапа. Миграции только добавляют объекты, поэтому откат кода без отката схемы безопасен.

## 9. Почта

Собственный почтовый сервер (Postfix + Dovecot) для этого проекта не нужен и вреден: без
выделенного IP с обратной зоной, SPF, DKIM и репутации письма уходят в спам, а обслуживание
MTA и защита от релея — отдельная работа. Рабочая схема: **ящики у провайдера + SMTP-релей**.

### Что сделать у провайдера

1. Завести домен `careervibe.ru` в Яндекс 360, VK WorkMail или Mail.ru для бизнеса, создать
   ящики `hello@` (поддержка, она же в `CONTACT_EMAIL`) и `no-reply@` (транзакционные письма).
2. Прописать в DNS Beget записи, которые выдаст провайдер:
   - `MX` на его серверы;
   - `TXT @ "v=spf1 include:... ~all"`;
   - `DKIM` (селектор вида `mail._domainkey`);
   - `TXT _dmarc "v=DMARC1; p=none; rua=mailto:dmarc@careervibe.ru"` — сначала `p=none`,
     через две недели отчётов переключать на `quarantine`.
3. Включить у провайдера SMTP-доступ для `no-reply@` и получить пароль приложения.

### Что прописать на сервере

В `/opt/careervibe/.env` (см. `deploy/env.example`):

```ini
MAIL_BACKEND=smtp
MAIL_HOST=smtp.yandex.ru
MAIL_PORT=587
MAIL_USE_TLS=1
MAIL_USERNAME=no-reply@careervibe.ru
MAIL_PASSWORD=<пароль приложения>
MAIL_FROM=no-reply@careervibe.ru
MAIL_FROM_NAME=CareerVibe
MAIL_REPLY_TO=hello@careervibe.ru
```

Проверка после правки окружения и `sudo systemctl restart careervibe`:

```bash
sudo -u careervibe env FLASK_APP=manage /opt/careervibe/.venv/bin/flask mail-test --to hello@careervibe.ru
journalctl -u careervibe -n 30 --no-pager | grep -i mail
```

`MAIL_BACKEND=console` печатает письма в журнал — удобно в первые дни, пока домен не
прогрет: в журнале видно, что письмо сформировано и какую ссылку получил бы пользователь.
`MAIL_BACKEND=disabled` полностью выключает отправку, не ломая запросы.

### Что делает приложение

- при регистрации отправляет письмо со ссылкой подтверждения (действует 48 часов);
- при входе неподтверждённого пользователя показывает постоянную плашку с повторной отправкой
  (не чаще трёх раз в 15 минут);
- восстанавливает пароль по одноразовой ссылке (действует 2 часа);
- хранит только SHA-256 от токена, поэтому по базе нельзя воспользоваться чужой ссылкой;
- ответ на «забыли пароль» одинаков для существующей и несуществующей почты — адреса не
  перебираются.

Письма — только текст, без HTML-вёрстки и трекинговых пикселей: меньше поводов попасть в спам
и меньше данных о получателе.

### Что осталось за рамками

- обработка bounce и жалоб на спам (провайдер присылает их на `dmarc@`/`abuse@`, нужен разбор);
- ограничение частоты писем на уровне релея (сейчас — на уровне приложения);
- отдельный поддомен для рассылок (`news.`) при появлении дайджеста.

## 10. Состояние хостинга на 2 ноября 2026

Сервер `45.12.236.89` не принимал соединения (22, 80, 443 — таймаут), домен `careervibe.ru` не
резолвился: делегирование на `ns1.beget.com` не отвечало. Поэтому шаги 2–5 на сервере не
выполнялись. Когда доступ восстановится:

1. Проверить DNS-зону в панели Beget: A-запись `careervibe.ru → 45.12.236.89`, NS отвечают.
2. Выполнить разделы 2–4 (установка, systemd, nginx).
3. Перенести существующую базу из каталога приложения в `/var/lib/careervibe/` и сверить схему
   (`flask init-db` создаёт схему версии 2.0; старые таблицы не совместимы — нужен экспорт).
4. Запустить `deploy.sh` и убедиться, что `/healthz` отвечает.
