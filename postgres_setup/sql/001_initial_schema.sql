-- 001_initial_schema.sql
-- Creates the application `users` table required by the Node.js auth backend.
-- The `session` table is managed by `connect-pg-simple` in Node.js and is
-- intentionally omitted here.

CREATE TABLE IF NOT EXISTS users (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name VARCHAR NOT NULL,
    email VARCHAR NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
