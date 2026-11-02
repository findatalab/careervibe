-- if-column-missing: users.email_verified_at
-- Отметка подтверждения почты. Пользователи, созданные до появления проверки,
-- считаются подтверждёнными, чтобы не блокировать вход.
ALTER TABLE users ADD COLUMN email_verified_at TEXT;

UPDATE users SET email_verified_at = created_at WHERE email_verified_at IS NULL;
