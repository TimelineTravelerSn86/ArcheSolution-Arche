"""The auth schema, as migrations registered with the database extension.

Never edit one that has shipped: add the next version instead (the runner refuses edits).
Only hashes of secrets are stored: a copy of the database cannot be used to sign in.
"""

from __future__ import annotations

from arche.ext.database import Migration

MODULE = "nixstudio.auth"

MIGRATIONS = (
    Migration(
        1,
        "accounts, sessions and started sign-ins",
        """
        CREATE TABLE auth_users (
            id            TEXT PRIMARY KEY,
            kind          TEXT NOT NULL CHECK (kind IN ('member', 'demo')),
            provider      TEXT NOT NULL,
            subject       TEXT NOT NULL,
            name          TEXT NOT NULL,
            email         TEXT,
            avatar_url    TEXT,
            created_at    REAL NOT NULL,
            last_login_at REAL NOT NULL,
            expires_at    REAL
        );
        CREATE UNIQUE INDEX auth_users_identity ON auth_users (provider, subject);
        CREATE INDEX auth_users_expiry ON auth_users (expires_at)
            WHERE expires_at IS NOT NULL;

        CREATE TABLE auth_sessions (
            id           TEXT PRIMARY KEY,
            user_id      TEXT NOT NULL REFERENCES auth_users (id) ON DELETE CASCADE,
            token_hash   TEXT NOT NULL UNIQUE,
            agent        TEXT NOT NULL DEFAULT '',
            created_at   REAL NOT NULL,
            last_seen_at REAL NOT NULL,
            expires_at   REAL NOT NULL
        );
        CREATE INDEX auth_sessions_by_user ON auth_sessions (user_id, created_at);
        CREATE INDEX auth_sessions_expiry ON auth_sessions (expires_at);

        CREATE TABLE auth_logins (
            state_hash   TEXT PRIMARY KEY,
            provider     TEXT NOT NULL,
            verifier     TEXT NOT NULL,
            binding_hash TEXT NOT NULL,
            redirect     TEXT NOT NULL,
            created_at   REAL NOT NULL,
            expires_at   REAL NOT NULL
        );
        CREATE INDEX auth_logins_expiry ON auth_logins (expires_at);
        """,
    ),
    Migration(
        2,
        "API tokens",
        """
        CREATE TABLE auth_tokens (
            id           TEXT PRIMARY KEY,
            user_id      TEXT NOT NULL REFERENCES auth_users (id) ON DELETE CASCADE,
            token_hash   TEXT NOT NULL UNIQUE,
            name         TEXT NOT NULL,
            scopes       TEXT NOT NULL,
            hint         TEXT NOT NULL,
            created_at   REAL NOT NULL,
            last_used_at REAL,
            expires_at   REAL NOT NULL
        );
        CREATE INDEX auth_tokens_by_user ON auth_tokens (user_id, created_at);
        CREATE INDEX auth_tokens_expiry ON auth_tokens (expires_at);
        """,
    ),
)
