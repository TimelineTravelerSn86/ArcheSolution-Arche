"""The sqlite adapter of ``AccountStore``, built on ``DatabaseProtocol``.

It only knows tables and SQL. Every method is atomic by itself (it opens a transaction, which
becomes a savepoint when the service already holds one), so the service can combine several
into one all-or-nothing operation.
"""

from __future__ import annotations

import sqlite3

from arche.ext.database import DatabaseProtocol
from nixstudio.auth.models import (
    AuthStats,
    LoginFlow,
    SessionRecord,
    TokenRecord,
    User,
    UserKind,
)

_USER = (
    "u.id AS u_id, u.kind, u.provider, u.subject, u.name, u.email, u.avatar_url, "
    "u.created_at AS u_created, u.last_login_at, u.expires_at AS u_expires"
)
_SESSION = (
    "s.id AS s_id, s.user_id, s.agent, s.created_at AS s_created, s.last_seen_at, "
    "s.expires_at AS s_expires"
)


def _user(row: sqlite3.Row) -> User:
    return User(
        id=row["u_id"],
        kind=UserKind(row["kind"]),
        provider=row["provider"],
        subject=row["subject"],
        name=row["name"],
        email=row["email"],
        avatar_url=row["avatar_url"],
        created_at=row["u_created"],
        last_login_at=row["last_login_at"],
        expires_at=row["u_expires"],
    )


_PAT_COLS = (
    "t.id AS t_id, t.user_id, t.name AS t_name, t.scopes, t.hint, t.created_at AS t_created, "
    "t.last_used_at, t.expires_at AS t_expires"
)


def _token(row: sqlite3.Row) -> TokenRecord:
    return TokenRecord(
        id=row["t_id"],
        user_id=row["user_id"],
        name=row["t_name"],
        scopes=tuple(row["scopes"].split()),
        hint=row["hint"],
        created_at=row["t_created"],
        last_used_at=row["last_used_at"],
        expires_at=row["t_expires"],
    )


def _session(row: sqlite3.Row) -> SessionRecord:
    return SessionRecord(
        id=row["s_id"],
        user_id=row["user_id"],
        agent=row["agent"],
        created_at=row["s_created"],
        last_seen_at=row["last_seen_at"],
        expires_at=row["s_expires"],
    )


class SqliteAccountStore:
    def __init__(self, database: DatabaseProtocol) -> None:
        self._db = database

    # -- accounts -------------------------------------------------------------------
    def find_user(self, user_id: str) -> User | None:
        with self._db.read() as conn:
            row = conn.execute(
                f"SELECT {_USER} FROM auth_users u WHERE u.id = ?",  # noqa: S608
                (user_id,),
            ).fetchone()
        return None if row is None else _user(row)

    def find_identity(self, provider: str, subject: str) -> User | None:
        with self._db.read() as conn:
            row = conn.execute(
                f"SELECT {_USER} FROM auth_users u "  # noqa: S608
                "WHERE u.provider = ? AND u.subject = ?",
                (provider, subject),
            ).fetchone()
        return None if row is None else _user(row)

    def create_user(self, user: User) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO auth_users (id, kind, provider, subject, name, email, avatar_url, "
                "created_at, last_login_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    user.id,
                    str(user.kind),
                    user.provider,
                    user.subject,
                    user.name,
                    user.email,
                    user.avatar_url,
                    user.created_at,
                    user.last_login_at,
                    user.expires_at,
                ),
            )

    def update_user(self, user: User) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE auth_users SET name = ?, email = ?, avatar_url = ?, last_login_at = ?, "
                "expires_at = ? WHERE id = ?",
                (
                    user.name,
                    user.email,
                    user.avatar_url,
                    user.last_login_at,
                    user.expires_at,
                    user.id,
                ),
            )

    def delete_user(self, user_id: str) -> bool:
        with self._db.transaction() as conn:
            # explicit, so nothing is orphaned even when foreign keys are switched off
            conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM auth_tokens WHERE user_id = ?", (user_id,))
            cursor = conn.execute("DELETE FROM auth_users WHERE id = ?", (user_id,))
        return cursor.rowcount > 0

    def count_users(self, kind: UserKind | None = None) -> int:
        with self._db.read() as conn:
            if kind is None:
                row = conn.execute("SELECT COUNT(*) FROM auth_users").fetchone()
            else:
                row = conn.execute(
                    "SELECT COUNT(*) FROM auth_users WHERE kind = ?", (str(kind),)
                ).fetchone()
        return int(row[0])

    def expired_users(self, now: float, limit: int) -> tuple[str, ...]:
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT id FROM auth_users WHERE expires_at IS NOT NULL AND expires_at <= ? "
                "ORDER BY expires_at LIMIT ?",
                (now, limit),
            ).fetchall()
        return tuple(row["id"] for row in rows)

    # -- sessions -------------------------------------------------------------------
    def add_session(self, record: SessionRecord, token_hash: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO auth_sessions (id, user_id, token_hash, agent, created_at, "
                "last_seen_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    record.id,
                    record.user_id,
                    token_hash,
                    record.agent,
                    record.created_at,
                    record.last_seen_at,
                    record.expires_at,
                ),
            )

    def lookup(self, token_hash: str) -> tuple[SessionRecord, User] | None:
        with self._db.read() as conn:
            row = conn.execute(
                f"SELECT {_SESSION}, {_USER} FROM auth_sessions s "  # noqa: S608
                "JOIN auth_users u ON u.id = s.user_id WHERE s.token_hash = ?",
                (token_hash,),
            ).fetchone()
        return None if row is None else (_session(row), _user(row))

    def touch_session(self, session_id: str, last_seen_at: float, expires_at: float) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE auth_sessions SET last_seen_at = ?, expires_at = ? WHERE id = ?",
                (last_seen_at, expires_at, session_id),
            )

    def sessions_of(self, user_id: str) -> tuple[SessionRecord, ...]:
        with self._db.read() as conn:
            rows = conn.execute(
                f"SELECT {_SESSION} FROM auth_sessions s WHERE s.user_id = ? "  # noqa: S608
                "ORDER BY s.created_at DESC, s.id DESC",
                (user_id,),
            ).fetchall()
        return tuple(_session(row) for row in rows)

    def delete_session(self, user_id: str, session_id: str) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM auth_sessions WHERE id = ? AND user_id = ?", (session_id, user_id)
            )
        return cursor.rowcount > 0

    def trim_sessions(self, user_id: str, keep: int) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM auth_sessions WHERE user_id = ? AND id NOT IN ("
                "SELECT id FROM auth_sessions WHERE user_id = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?)",
                (user_id, user_id, keep),
            )
        return int(cursor.rowcount)

    def delete_expired_sessions(self, now: float) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM auth_sessions WHERE expires_at <= ?", (now,))
        return int(cursor.rowcount)

    # -- API tokens -----------------------------------------------------------------
    def add_token(self, record: TokenRecord, token_hash: str) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO auth_tokens (id, user_id, token_hash, name, scopes, hint, "
                "created_at, last_used_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.id,
                    record.user_id,
                    token_hash,
                    record.name,
                    " ".join(record.scopes),
                    record.hint,
                    record.created_at,
                    record.last_used_at,
                    record.expires_at,
                ),
            )

    def lookup_token(self, token_hash: str) -> tuple[TokenRecord, User] | None:
        with self._db.read() as conn:
            row = conn.execute(
                f"SELECT {_PAT_COLS}, {_USER} FROM auth_tokens t "  # noqa: S608
                "JOIN auth_users u ON u.id = t.user_id WHERE t.token_hash = ?",
                (token_hash,),
            ).fetchone()
        return None if row is None else (_token(row), _user(row))

    def touch_token(self, token_id: str, last_used_at: float) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "UPDATE auth_tokens SET last_used_at = ? WHERE id = ?", (last_used_at, token_id)
            )

    def tokens_of(self, user_id: str) -> tuple[TokenRecord, ...]:
        with self._db.read() as conn:
            rows = conn.execute(
                f"SELECT {_PAT_COLS} FROM auth_tokens t WHERE t.user_id = ? "  # noqa: S608
                "ORDER BY t.created_at DESC, t.id DESC",
                (user_id,),
            ).fetchall()
        return tuple(_token(row) for row in rows)

    def count_tokens(self, user_id: str) -> int:
        with self._db.read() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM auth_tokens WHERE user_id = ?", (user_id,)
            ).fetchone()
        return int(row[0])

    def delete_token(self, user_id: str, token_id: str) -> bool:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM auth_tokens WHERE id = ? AND user_id = ?", (token_id, user_id)
            )
        return cursor.rowcount > 0

    def delete_expired_tokens(self, now: float) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM auth_tokens WHERE expires_at <= ?", (now,))
        return int(cursor.rowcount)

    # -- started sign-ins -----------------------------------------------------------
    def add_flow(self, flow: LoginFlow) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO auth_logins (state_hash, provider, verifier, binding_hash, "
                "redirect, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    flow.state_hash,
                    flow.provider,
                    flow.verifier,
                    flow.binding_hash,
                    flow.redirect,
                    flow.created_at,
                    flow.expires_at,
                ),
            )

    def take_flow(self, state_hash: str) -> LoginFlow | None:
        with self._db.transaction() as conn:
            row = conn.execute(
                "SELECT state_hash, provider, verifier, binding_hash, redirect, created_at, "
                "expires_at FROM auth_logins WHERE state_hash = ?",
                (state_hash,),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM auth_logins WHERE state_hash = ?", (state_hash,))
        return LoginFlow(
            row["state_hash"],
            row["provider"],
            row["verifier"],
            row["binding_hash"],
            row["redirect"],
            row["created_at"],
            row["expires_at"],
        )

    def count_flows(self) -> int:
        with self._db.read() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM auth_logins").fetchone()[0])

    def delete_expired_flows(self, now: float) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute("DELETE FROM auth_logins WHERE expires_at <= ?", (now,))
        return int(cursor.rowcount)

    # -- overview -------------------------------------------------------------------
    def stats(self) -> AuthStats:
        with self._db.read() as conn:
            users = conn.execute("SELECT COUNT(*) FROM auth_users").fetchone()[0]
            demos = conn.execute("SELECT COUNT(*) FROM auth_users WHERE kind = 'demo'").fetchone()[
                0
            ]
            sessions = conn.execute("SELECT COUNT(*) FROM auth_sessions").fetchone()[0]
            logins = conn.execute("SELECT COUNT(*) FROM auth_logins").fetchone()[0]
            tokens = conn.execute("SELECT COUNT(*) FROM auth_tokens").fetchone()[0]
        return AuthStats(int(users), int(demos), int(sessions), int(logins), int(tokens))
