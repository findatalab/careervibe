CREATE TABLE IF NOT EXISTS saved_vacancies (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    vacancy_id INTEGER NOT NULL REFERENCES vacancies(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, vacancy_id)
);
CREATE INDEX IF NOT EXISTS idx_saved_vacancies_user ON saved_vacancies(user_id, created_at);
