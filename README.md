# CareerVibe

Платформа стажировок и первых позиций для студентов и выпускников: вакансии с прозрачным отбором,
сообщество карьерных вопросов и кабинет для карьерных центров и работодателей.

Сайт: careervibe.ru

## Что внутри

- **Вакансии и стажировки** — фильтры по типу занятости, формату работы, городу и зарплате;
  сортировка по дате и зарплате; продвигаемые вакансии показываются первыми.
- **Отклик с оценкой** — сопроводительное письмо, снимок резюме, оценка соответствия по пяти
  критериям, отборочные вопросы работодателя, статусы отклика и приглашение.
- **Резюме** — профиль с индикатором заполненности, навыки, опыт, образование, достижения.
- **Кабинет работодателя** — страница компании и логотип, вакансии и их статусы, отклики с
  оценками, тариф, бусты, база соискателей (на платных тарифах).
- **Сообщество** — вопросы и ответы, вложенные ответы, лучший ответ, голоса, теги, поиск.
- **Модерация** — жалобы на контент, админ-панель, журнал действий, роли и блокировки.
- **Вход по ФА ID** — OIDC-клиент, включается конфигурацией вуза.

## Стек

Python 3.11, Flask 3.1, Jinja2, SQLite (WAL, внешние ключи), bleach + Markdown, gunicorn, nginx.
Фронтенд — серверный HTML, собственный CSS (без фреймворков и CDN), минимальный JS (меню,
подтверждения, индикаторы). Шрифт Golos локально.

## Локальный запуск

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cp .env.example .env          # если файла нет — создайте по deploy/env.example
FLASK_APP=manage .venv/bin/flask init-db
FLASK_APP=manage .venv/bin/flask seed        # демо-данные, только для разработки
FLASK_APP=manage .venv/bin/flask run --debug
```

Приложение: http://127.0.0.1:5000. Письма по умолчанию печатаются в консоль
(`MAIL_BACKEND=console`): ссылка подтверждения и ссылка восстановления пароля видны прямо в
терминале. Подключение реального ящика — `docs/DEPLOY.md`, раздел 9.

Демо-аккаунты после `seed` — пароль `DemoPass123`:
`anna.k@student.example` (соискатель), `hr@severny-bank.ru` (работодатель),
`career@fa.ru` (вуз). Администратор создаётся командой
`FLASK_APP=manage .venv/bin/flask create-admin admin@example.com`.

## Тесты и линтер

```bash
.venv/bin/pytest
.venv/bin/ruff check careervibe manage.py wsgi.py
```

## Структура

```
careervibe/
  __init__.py        фабрика приложения, регистрация блюпринтов и фильтров
  config.py          конфигурация из переменных окружения
  db.py              подключение к SQLite, запросы, миграции
  security.py        CSRF, заголовки, ограничение частоты, загрузки файлов
  auth.py            сессии, роли, проверки доступа
  utils.py           Markdown, форматирование, пагинация, slug
  domain.py          справочники (занятость, форматы, статусы)
  icons.py           SVG-иконки
  blueprints/        public, auth, community, jobs, profiles, employer, assessment, admin, sso
  services/          plans, boosts, assessment, audit
  schema.sql         схема базы
  templates/         Jinja-шаблоны
  static/            CSS, JS, шрифты
deploy/              systemd, nginx, скрипт деплоя, пример .env
docs/                AUDIT.md, PRODUCT.md, DEPLOY.md
migrations/          SQL-миграции
tests/               pytest
manage.py            CLI: init-db, migrate, seed, create-admin, stats
wsgi.py              точка входа для gunicorn
```

## Документация

- [docs/AUDIT.md](docs/AUDIT.md) — аудит версии 1.0, найденные дефекты и что изменено.
- [docs/PRODUCT.md](docs/PRODUCT.md) — рынок, конкуренты, тарифы, план развития.
- [docs/DEPLOY.md](docs/DEPLOY.md) — установка, systemd, nginx, обновление, бэкапы.

## Лицензия

См. [LICENSE](LICENSE).
