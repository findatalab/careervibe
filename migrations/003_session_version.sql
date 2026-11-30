-- if-column-missing: users.session_version
ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 0;
