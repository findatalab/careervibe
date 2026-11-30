"""Команды управления: инициализация базы, миграции, демо-данные, админ."""
from __future__ import annotations

import os
from pathlib import Path

import click
from werkzeug.security import generate_password_hash

from careervibe import create_app
from careervibe.db import execute, init_db, insert, migrate, query, scalar, utcnow
from careervibe.utils import render_markdown, unique_slug

app = create_app()


@app.cli.command("init-db")
@click.option("--reset", is_flag=True, help="Удалить существующую базу и создать заново")
def init_db_command(reset: bool) -> None:
    """Создаёт схему базы данных."""
    path = Path(app.config["DATABASE"])
    if reset and path.exists():
        confirm = click.prompt(f"Удалить {path} и все данные? Введите yes", default="no")
        if confirm.lower() != "yes":
            click.echo("Отменено.")
            return
        path.unlink()
    with app.app_context():
        init_db()
        migrate()
    click.echo(f"База готова: {path}")


@app.cli.command("migrate")
def migrate_command() -> None:
    """Применяет неприменённые миграции."""
    with app.app_context():
        applied = migrate()
    click.echo("Применено миграций: " + (", ".join(applied) if applied else "нет"))


@app.cli.command("create-admin")
@click.argument("email")
@click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
def create_admin(email: str, password: str) -> None:
    """Создаёт администратора."""
    from careervibe.utils import is_email, validate_password

    email = email.strip().lower()
    if not is_email(email):
        raise click.ClickException("Некорректный адрес почты")
    error = validate_password(password)
    if error:
        raise click.ClickException(error)
    with app.app_context():
        existing = query("SELECT id, role FROM users WHERE email = ?", (email,), one=True)
        if existing:
            execute("UPDATE users SET role = 'admin', password_hash = ? WHERE id = ?", (generate_password_hash(password), existing["id"]))
            click.echo(f"Права администратора выданы: {email}")
            return
        insert(
            "users",
            {
                "email": email,
                "password_hash": generate_password_hash(password),
                "role": "admin",
                "nickname": "admin",
                "first_name": "Администратор",
                "last_name": "",
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )
    click.echo(f"Администратор создан: {email}")


@app.cli.command("stats")
def stats_command() -> None:
    """Показывает счётчики записей."""
    with app.app_context():
        for table in ("users", "companies", "vacancies", "applications", "questions", "answers", "assessments"):
            click.echo(f"{table:14} {scalar(f'SELECT COUNT(*) FROM {table}')}")


@app.cli.command("seed")
@click.option("--force", is_flag=True, help="Добавить данные повторно")
def seed_command(force: bool) -> None:
    """Наполняет базу демонстрационными данными."""
    if not force and os.environ.get("SEED_ALLOW") != "1" and not app.debug:
        raise click.ClickException(
            "Демо-данные в рабочей среде запрещены. Запустите с SEED_ALLOW=1 или --force."
        )
    with app.app_context():
        if not force and scalar("SELECT COUNT(*) FROM users") > 0:
            raise click.ClickException("База уже содержит пользователей. Используйте --force.")
        seed()
    click.echo("Демо-данные добавлены.")


def _user(email, nickname, first, last, role="student", **extra) -> int:
    values = {
        "email": email,
        "password_hash": generate_password_hash("DemoPass123"),
        "role": role,
        "nickname": nickname,
        "first_name": first,
        "last_name": last,
        "created_at": utcnow(),
        "updated_at": utcnow(),
        "email_verified_at": utcnow(),
        **extra,
    }
    return insert("users", values)


def _plan_until(days: int = 30) -> str:
    from datetime import datetime, timedelta, timezone

    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def _company(owner_id, name, kind="company", **extra) -> int:
    now = utcnow()
    return insert(
        "companies",
        {
            "owner_id": owner_id,
            "name": name,
            "slug": unique_slug(
                name,
                lambda value: bool(query("SELECT 1 FROM companies WHERE slug = ?", (value,), one=True)),
            ),
            "kind": kind,
            "is_verified": 1 if extra.pop("verified", True) else 0,
            "created_at": now,
            "updated_at": now,
            **extra,
        },
    )


def _vacancy(company_id, author_id, **extra) -> int:
    now = utcnow()
    quiz = extra.pop("quiz", None)
    vacancy_id = insert(
        "vacancies",
        {
            "company_id": company_id,
            "author_id": author_id,
            "status": "published",
            "currency": "RUB",
            "work_mode": "office",
            "employment": "internship",
            "published_at": now,
            "created_at": now,
            "updated_at": now,
            **extra,
        },
    )
    if quiz:
        import json

        insert(
            "quiz_questions",
            {
                "vacancy_id": vacancy_id,
                "text": quiz["text"],
                "options_json": json.dumps(quiz["options"], ensure_ascii=False),
                "correct_index": quiz["correct"],
                "position": 1,
                "created_at": now,
            },
        )
    return vacancy_id


def seed() -> None:
    """Небольшой, но правдоподобный набор данных. Без вымышленных метрик."""
    # --- команды вузов и компаний
    bank_owner = _user(
        "hr@severny-bank.ru",
        "severny-bank",
        "Ирина",
        "Соколова",
        "employer",
        headline="Отдел подбора персонала",
    )
    bank = _company(
        bank_owner,
        "Северный банк",
        plan="start",
        plan_until=_plan_until(),
        legal_name="ПАО «Северный банк»",
        inn="7701234567",
        industry="Банки и финансы",
        size="1000–5000",
        city="Москва",
        website="https://example.com",
        description=(
            "Универсальный коммерческий банк: розничное обслуживание, кредитование "
            "малого бизнеса, инвестиционные продукты. Программа стажировок действует "
            "с 2014 года, стажёры работают над реальными задачами отделов."
        ),
    )
    data_owner = _user(
        "jobs@data-lab.ru",
        "data-lab",
        "Павел",
        "Крылов",
        "employer",
        headline="Лаборатория данных",
    )
    data_lab = _company(
        data_owner,
        "Лаборатория данных",
        plan="start",
        plan_until=_plan_until(),
        legal_name="ООО «Лаборатория данных»",
        inn="780987654321",
        industry="IT и аналитика",
        size="50–200",
        city="Санкт-Петербург",
        website="https://example.com",
        description=(
            "Аналитическая команда, которая собирает и поддерживает хранилища данных "
            "для ритейла и логистики. Работаем распределённо, код и отчётность — на "
            "GitHub, задачи — в Jira."
        ),
    )
    logistics_owner = _user(
        "hr@tensor-logistic.ru",
        "tensor-logistic",
        "Ольга",
        "Мельник",
        "employer",
    )
    logistics = _company(
        logistics_owner,
        "Тензор-Логистика",
        plan="start",
        plan_until=_plan_until(),
        legal_name="ООО «Тензор-Логистика»",
        inn="780123456789",
        industry="Транспорт и логистика",
        size="200–500",
        city="Санкт-Петербург",
        website="https://example.com",
        description=(
            "Организуем сборные грузоперевозки по Северо-Западу. Стажёры работают "
            "с закупками, тарифами и претензионной работой под руководством наставника."
        ),
    )
    uni_owner = _user(
        "career@fa.ru",
        "fa-career",
        "Наталья",
        "Громова",
        "university",
        headline="Карьерный центр",
    )
    _company(
        uni_owner,
        "Финансовый университет",
        kind="university",
        legal_name="ФГОБУ ВО «Финансовый университет при Правительстве РФ»",
        inn="7710000000",
        industry="Образование",
        size="5000+",
        city="Москва",
        description=(
            "Карьерный центр помогает студентам найти стажировку в банках, "
            "консалтинге и госсекторе, а работодателям — познакомиться с "
            "выпускниками финансовых и IT-направлений."
        ),
    )

    # --- соискатели
    anna = _user(
        "anna.k@student.example",
        "anna.k",
        "Анна",
        "Ковалёва",
        university="Финансовый университет",
        faculty="Финансовый факультет",
        graduation_year=2027,
        city="Москва",
        skills="excel, sql, финансовая отчётность, английский язык",
        headline="Студентка 3 курса, интересуюсь риск-менеджментом",
        telegram="anna_kov",
    )
    dmitry = _user(
        "dmitry.s@student.example",
        "dmitry_s",
        "Дмитрий",
        "Смирнов",
        university="НИУ ВШЭ",
        faculty="Факультет компьютерных наук",
        graduation_year=2026,
        city="Санкт-Петербург",
        skills="python, pandas, sql, git",
        headline="Ищу стажировку в аналитике данных",
        telegram="dmitry_data",
    )
    _user(
        "maria.i@student.example",
        "maria.ivanova",
        "Мария",
        "Иванова",
        university="Финансовый университет",
        faculty="Факультет международных экономических отношений",
        graduation_year=2028,
        city="Москва",
        skills="маркетинг, copywriting, powerpoint",
        headline="Первокурсница, хочу попробовать маркетинг",
    )

    for owner, summary, title, skills, experience in (
        (
            anna,
            "Третий курс Финансового университета. Ищу стажировку в риск-менеджменте или "
            "финансовом анализе. Два года участвую в кейс-чемпионатах, готова работать "
            "от четырёх дней в неделю.",
            "Стажёр-аналитик",
            "excel, sql, финансовая отчётность, английский язык",
            "2024 — учебная практика в отделе корпоративного кредитования: готовила "
            "выборки по заёмщикам и проверяла комплектность документов.\n"
            "2025 — кейс-чемпионат банка: команда заняла второе место в треке "
            "«Оценка кредитного риска».",
        ),
        (
            dmitry,
            "Четвёртый курс, специализация — анализ данных. Свободно пишу на Python, "
            "есть учебные проекты на pandas и SQL. Ищу стажировку с наставником и "
            "задачами на реальных данных.",
            "Junior Data Analyst",
            "python, pandas, sql, git",
            "Учебный проект: собрал дашборд по открытым данным о зарядках "
            "электромобилей, обработал 120 тысяч строк.\n"
            "2025 — стажировка в небольшой студии: подготовка выгрузок для отдела "
            "маркетинга, 3 месяца.",
        ),
        (
            _user(
                "olga.p@student.example",
                "olga.p",
                "Ольга",
                "Петрова",
                university="СПбГЭУ",
                faculty="Факультет логистики",
                graduation_year=2026,
                city="Санкт-Петербург",
                skills="логистика, excel, документооборот",
            ),
            "Студентка выпускного курса, ищу проектную работу в закупках или логистике. "
            "Есть опыт работы с первичной документацией.",
            "Стажёр в отделе закупок",
            "логистика, excel, документооборот",
            "2025 — практика в транспортной компании: вела реестр заявок и "
            "сверяла счета с договорами.",
        ),
    ):
        insert(
            "resumes",
            {
                "user_id": owner,
                "title": title,
                "summary": summary,
                "experience": experience,
                "education": "Высшее, профильные дисциплины по направлению",
                "skills": skills,
                "achievements": "",
                "is_public": 1,
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )

    # --- вакансии
    _vacancy(
        bank,
        bank_owner,
        title="Стажёр-аналитик в отдел риск-моделирования",
        city="Москва",
        work_mode="hybrid",
        employment="internship",
        salary_from=60000,
        salary_to=80000,
        skills="sql, python, excel, статистика",
        description=(
            "Отдел риск-моделирования строит и сопровождает модели кредитных рисков. "
            "Стажёр помогает готовить данные для валидации, разбирает расхождения в "
            "отчётности и оформляет результаты расчётов.\n\n"
            "Что мы предлагаем: наставника из числа старших аналитиков, оплату по "
            "итогам трёхмесячной стажировки и возможность перейти в штат."
        ),
        requirements=(
            "Учитесь на 3–5 курсе по финансовому или техническому направлению.\n"
            "Уверенно работаете в Excel, знаете основы SQL.\n"
            "Готовы выходить в офис 3 дня в неделю."
        ),
        responsibilities="Готовить выборки, проверять данные, оформлять расчёты и презентации для команды.",
        quiz={
            "text": "Данные о просрочках пришли за два месяца, а модели нужен год. Что сделаете первым?",
            "options": [
                "Уточню у наставника источник и период выгрузки",
                "Возьму данные за два месяца и не буду говорить",
                "Заполню пропуски нулями",
            ],
            "correct": 0,
        },
    )
    _vacancy(
        bank,
        bank_owner,
        title="Младший специалист по маркетингу",
        city="Москва",
        work_mode="office",
        employment="junior",
        salary_from=55000,
        salary_to=70000,
        skills="маркетинг, аналитика, excel",
        description=(
            "Ищем начинающего специалиста в команду маркетинга розничных продуктов. "
            "Вы будете помогать запускать кампании, следить за отчётностью и готовить "
            "материалы для партнёров.\n\n"
            "Для нас важны аккуратность и готовность разбираться в цифрах — остальному научим."
        ),
        requirements="Законченное или незаконченное высшее, интерес к маркетингу, уверенный Excel.",
    )
    _vacancy(
        data_lab,
        data_owner,
        title="Junior Data Analyst",
        city="Санкт-Петербург",
        work_mode="remote",
        employment="internship",
        salary_from=70000,
        salary_to=100000,
        skills="python, pandas, sql, git",
        description=(
            "Команда аналитики собирает витрины данных для логистических компаний. "
            "Нужен начинающий аналитик, который будет писать SQL-запросы, проверять "
            "качество данных и собирать короткие отчёты для клиентов.\n\n"
            "Работаем удалённо, созвон в 11:00 по московскому времени, задачи — в Jira."
        ),
        requirements=(
            "Знаете SQL на уровне JOIN и оконных функций.\n"
            "Пишете на Python, знакомы с pandas.\n"
            "Готовы учиться и задавать вопросы."
        ),
        quiz={
            "text": "Запрос возвращает дубли по заказам. Что проверите в первую очередь?",
            "options": [
                "Ключ соединения и гранулярность таблицы",
                "Цвет дашборда",
                "Количество колонок",
            ],
            "correct": 0,
        },
    )
    _vacancy(
        data_lab,
        data_owner,
        title="Стажёр Python-разработчик",
        city="Санкт-Петербург",
        work_mode="remote",
        employment="internship",
        salary_from=60000,
        salary_to=85000,
        skills="python, postgresql, docker, git",
        description=(
            "Внутренние сервисы лаборатории ведут данные из нескольких источников. "
            "Стажёр будет разрабатывать небольшие сервисы на Python, писать тесты и "
            "помогать с развёртыванием в Docker.\n\n"
            "Наставник выделяет задачи на неделю и разбирает решения на код-ревью."
        ),
        requirements="Python на уровне учебных проектов, базовый SQL, желание разобраться в Docker.",
    )
    _vacancy(
        logistics,
        logistics_owner,
        title="Стажёр в отдел закупок",
        city="Санкт-Петербург",
        work_mode="office",
        employment="internship",
        salary_from=40000,
        salary_to=50000,
        skills="excel, документооборот, логистика",
        description=(
            "Отдел закупок сопровождает договоры с перевозчиками. Стажёр помогает "
            "собирать коммерческие предложения, вести реестр договоров и готовить "
            "сводки по тарифам.\n\n"
            "Стажировка оплачиваемая, график согласуем с расписанием занятий."
        ),
        requirements="Внимательность при работе с документами, Excel, готовность учиться.",
    )
    _vacancy(
        logistics,
        logistics_owner,
        title="Помощник менеджера проектов",
        city="Санкт-Петербург",
        work_mode="hybrid",
        employment="part_time",
        salary_from=35000,
        salary_to=45000,
        skills="коммуникация, excel, jira",
        description=(
            "Помощник менеджера ведёт протоколы встреч, собирает статусы задач и "
            "сопровождает запуск новых маршрутов. Подойдёт студенту, который хочет "
            "попробовать проектную работу."
        ),
        requirements="Умение понятно писать, дисциплина, базовый Excel.",
    )

    # --- сообщество
    questions = [
        (
            anna,
            "Как студенту без опыта составить резюме?",
            "На третьем курсе ещё нет работы по специальности, но есть учебные проекты "
            "и подработка. Как показать это в резюме, чтобы не выглядело пусто?",
            ["резюме", "начало карьеры", "стажировка"],
            [
                (
                    dmitry,
                    "Опишите проекты по схеме «задача — что сделали — результат». "
                    "Например: «Собрал отчёт по 10 тысячам строк в Excel, сэкономил "
                    "команде два часа в неделю». Ещё стоит добавить курсы, олимпиады и "
                    "стажировки, даже короткие. Главное — конкретика и цифры, если они есть.",
                ),
                (
                    _user(
                        "mentor@example.com",
                        "mentor_career",
                        "Сергей",
                        "Волков",
                        "employer",
                        headline="Рекрутер",
                    ),
                    "Рекрутер тратит на резюме около минуты. Сверху — короткое описание "
                    "того, кем вы хотите стать, ниже — проекты и навыки. Не стоит "
                    "перечислять все школьные достижения: лучше два сильных пункта, чем десять общих.",
                ),
            ],
        ),
        (
            dmitry,
            "Стоит ли идти на неоплачиваемую стажировку?",
            "Компания предлагает стажировку без оплаты, обещая обучение и запись в "
            "резюме. Как понять, что это не трата времени?",
            ["стажировка", "опыт"],
            [
                (
                    anna,
                    "Смотрите на задачи: если это реальная работа с наставником и "
                    "понятными сроками, несколько месяцев могут быть полезны. Если "
                    "просят только «помогать с документами» без обучения, я бы отказалась. "
                    "И всегда уточняйте, что будет в справке об опыте.",
                ),
            ],
        ),
        (
            anna,
            "Как подготовиться к собеседованию в банк?",
            "Позвали на стажировку в риск-подразделение. Что нужно знать про банк и "
            "какие вопросы обычно задают?",
            ["собеседование", "банк", "стажировка"],
            [
                (
                    dmitry,
                    "Пройдитесь по уставу и годовой отчётности, посмотрите последние "
                    "новости о банке. Будьте готовы объяснить базовые показатели: "
                    "прибыль, кредитный портфель, уровень просрочки. И подготовьте "
                    "вопросы наставнику — это ценится.",
                ),
            ],
        ),
        (
            _user("lecturer@fa.example", "lecturer_finance", "Елена", "Морозова", "university"),
            "Что писать в сопроводительном письме, если нет опыта?",
            "Откликаюсь на вакансии первую неделю и уже устал от шаблонных писем. "
            "Что действительно стоит писать, если в резюме только учёба и пара проектов?",
            ["сопроводительное письмо", "резюме"],
            [
                (
                    anna,
                    "Три абзаца: кто вы и где учитесь; почему эта команда и вакансия; "
                    "что можете принести уже сейчас. Если опыта нет — возьмите учебный "
                    "проект и покажите, как он связан с задачами вакансии. Без общих слов "
                    "про «стрессоустойчивость».",
                ),
            ],
        ),
        (
            _user("nikita@student.example", "nikita.b", "Никита", "Белов"),
            "Как выбрать между двумя офферами на стажировку?",
            "Получил два предложения: банк и IT-компания. Условия похожи, платят "
            "одинаково. По каким критериям выбирать, если хочется и то и другое?",
            ["стажировка", "офферы"],
            [
                (
                    dmitry,
                    "Сравните три вещи: чему научитесь за полгода, кто будет "
                    "наставником и что записано про возврат в штат. Деньги важны, "
                    "но на стажировке роль наставника почти всегда важнее зарплаты.",
                ),
            ],
        ),
    ]

    for author, title, body, tags, answers in questions:
        now = utcnow()
        question_id = insert(
            "questions",
            {
                "user_id": author,
                "title": title,
                "content": body,
                "content_html": render_markdown(body),
                "views": 40 + len(title) * 3,
                "created_at": now,
                "updated_at": now,
            },
        )
        for name in tags:
            tag = query("SELECT id FROM tags WHERE name = ?", (name,), one=True)
            tag_id = tag["id"] if tag else insert("tags", {"name": name, "created_at": now})
            execute(
                "INSERT OR IGNORE INTO question_tags (question_id, tag_id) VALUES (?, ?)",
                (question_id, tag_id),
            )
        for index, (answer_author, answer_body) in enumerate(answers):
            answer_id = insert(
                "answers",
                {
                    "question_id": question_id,
                    "user_id": answer_author,
                    "content": answer_body,
                    "content_html": render_markdown(answer_body),
                    "is_best": 1 if index == 0 else 0,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            if index == 0:
                execute("UPDATE questions SET updated_at = ? WHERE id = ?", (now, question_id))
                del answer_id

    # --- отклики
    for vacancy_id, user_id, letter in (
        (
            query("SELECT id FROM vacancies ORDER BY id LIMIT 1", one=True)["id"],
            anna,
            "Здравствуйте! Учусь на третьем курсе Финансового университета, "
            "прошла кейс-чемпионат по кредитному риску. Готова выходить в офис три "
            "дня в неделю и разобраться в ваших моделях.",
        ),
    ):
        insert(
            "applications",
            {
                "vacancy_id": vacancy_id,
                "user_id": user_id,
                "status": "new",
                "cover_letter": letter,
                "resume_snapshot": "{}",
                "quiz_score": 0,
                "quiz_total": 1,
                "created_at": utcnow(),
                "updated_at": utcnow(),
            },
        )

    # --- уведомления, чтобы раздел не был пустым в демо
    from careervibe.services import notifications

    employer_owner = query(
        "SELECT c.owner_id FROM companies c JOIN vacancies v ON v.company_id = c.id ORDER BY v.id LIMIT 1",
        one=True,
    )
    if employer_owner:
        notifications.notify(
            employer_owner["owner_id"],
            "Новый отклик на вакансию",
            body="Анна Ковалёва откликнулась на «Стажёр-аналитик в отдел риск-моделирования».",
            url="/employer/vacancies",
            kind="application",
        )
    notifications.notify(
        anna,
        "Отклик отправлен",
        body="Работодатель увидит резюме и сопроводительное письмо. Статус появится в кабинете.",
        url="/applications",
        kind="application",
    )

    click.echo("Демо-данные: компании, 3 соискателя, 6 вакансий, 5 вопросов, отклик.")
    click.echo("Пароль демо-пользователей: DemoPass123")


@app.cli.command("mail-test")
@click.option("--to", "recipient", required=True, help="Куда отправить проверочное письмо")
def mail_test(recipient: str) -> None:
    """Отправляет проверочное письмо текущей конфигурацией почты."""
    from careervibe.services import mailer

    with app.app_context():
        backend = app.config["MAIL_BACKEND"]
        sent = mailer.send(
            mailer.Mail(
                to=recipient,
                subject="Проверка почты CareerVibe",
                text=(
                    "Это проверочное письмо.\n\n"
                    f"Отправитель: {app.config['MAIL_FROM']}\n"
                    f"Способ отправки: {backend}\n\n"
                    "Если письмо дошло, настройки верны."
                ),
            )
        )
    if sent:
        click.echo(f"Письмо отправлено на {recipient} ({backend}).")
    else:
        raise click.ClickException(f"Письмо не отправлено через {backend}. Проверьте MAIL_* в окружении.")


@app.cli.command("import-v1")
@click.option("--from", "source", required=True, help="Путь к базе первой версии (careervibe.db)")
@click.option("--uploads", default="", help="Каталог с файлами вложений первой версии")
def import_v1_command(source: str, uploads: str) -> None:
    """Переносит сообщество из базы первой версии в схему 2.0."""
    from careervibe.services.legacy import import_v1

    with app.app_context():
        try:
            report = import_v1(source, uploads)
        except (FileNotFoundError, ValueError) as error:
            raise click.ClickException(str(error)) from error
    for line in report.lines():
        click.echo(line)
    for warning in report.warnings:
        click.echo(f"Внимание: {warning}")
    click.echo("Исходная база не изменялась.")
