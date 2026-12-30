"""Lightweight SQLite persistence for user bindings, preferences, and session context."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class UserBinding:
    user_key: str
    server: str
    osu_id: int
    osu_name: str
    default_mode: str = "osu"


@dataclass
class UserPrefs:
    user_key: str
    default_server: str = "bancho"
    default_mode: str = "osu"
    theme: str = "auto"  # "auto" | "light" | "dark"


@dataclass
class SessionContext:
    session_id: str
    last_bid: int | None = None
    last_mp_kind: str | None = None
    last_mp_id: int | None = None


class OsuStorage:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS user_bindings (
                    user_key     TEXT NOT NULL,
                    server       TEXT NOT NULL,
                    osu_id       INTEGER NOT NULL,
                    osu_name     TEXT NOT NULL,
                    default_mode TEXT NOT NULL DEFAULT 'osu',
                    updated_at   INTEGER NOT NULL,
                    PRIMARY KEY (user_key, server)
                );

                CREATE TABLE IF NOT EXISTS user_prefs (
                    user_key       TEXT PRIMARY KEY,
                    default_server TEXT NOT NULL DEFAULT 'bancho',
                    default_mode   TEXT NOT NULL DEFAULT 'osu',
                    theme          TEXT NOT NULL DEFAULT 'auto',
                    updated_at     INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS session_context (
                    session_id   TEXT PRIMARY KEY,
                    last_bid     INTEGER,
                    last_mp_kind TEXT,
                    last_mp_id   INTEGER,
                    updated_at   INTEGER NOT NULL
                );
                """
            )

    # ------------------------------------------------------------------ #
    # User bindings
    # ------------------------------------------------------------------ #
    def set_binding(
        self,
        user_key: str,
        server: str,
        osu_id: int,
        osu_name: str,
        default_mode: str = "osu",
    ) -> None:
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_bindings (user_key, server, osu_id, osu_name, default_mode, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_key, server) DO UPDATE SET
                    osu_id = excluded.osu_id,
                    osu_name = excluded.osu_name,
                    default_mode = excluded.default_mode,
                    updated_at = excluded.updated_at
                """,
                (user_key, server, int(osu_id), osu_name, default_mode, now),
            )

    def get_binding(self, user_key: str, server: str = "bancho") -> UserBinding | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM user_bindings WHERE user_key = ? AND server = ?",
                (user_key, server),
            ).fetchone()
        if not row:
            return None
        return UserBinding(
            user_key=row["user_key"],
            server=row["server"],
            osu_id=int(row["osu_id"]),
            osu_name=row["osu_name"],
            default_mode=row["default_mode"],
        )

    def delete_binding(self, user_key: str, server: str | None = None) -> int:
        with self._connect() as conn:
            if server:
                cur = conn.execute(
                    "DELETE FROM user_bindings WHERE user_key = ? AND server = ?",
                    (user_key, server),
                )
            else:
                cur = conn.execute(
                    "DELETE FROM user_bindings WHERE user_key = ?",
                    (user_key,),
                )
            return cur.rowcount

    # ------------------------------------------------------------------ #
    # User preferences
    # ------------------------------------------------------------------ #
    def get_prefs(self, user_key: str) -> UserPrefs:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM user_prefs WHERE user_key = ?",
                (user_key,),
            ).fetchone()
        if not row:
            return UserPrefs(user_key=user_key)
        return UserPrefs(
            user_key=row["user_key"],
            default_server=row["default_server"],
            default_mode=row["default_mode"],
            theme=row["theme"],
        )

    def update_prefs(
        self,
        user_key: str,
        *,
        default_server: str | None = None,
        default_mode: str | None = None,
        theme: str | None = None,
    ) -> UserPrefs:
        cur = self.get_prefs(user_key)
        new_srv = default_server or cur.default_server
        new_mode = default_mode or cur.default_mode
        new_theme = theme or cur.theme
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_prefs (user_key, default_server, default_mode, theme, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_key) DO UPDATE SET
                    default_server = excluded.default_server,
                    default_mode = excluded.default_mode,
                    theme = excluded.theme,
                    updated_at = excluded.updated_at
                """,
                (user_key, new_srv, new_mode, new_theme, now),
            )
        return UserPrefs(user_key, new_srv, new_mode, new_theme)

    def set_default_mode(self, user_key: str, mode: str, server: str | None = None) -> None:
        """Update default mode in both user_prefs and existing user_bindings so it takes effect immediately."""
        self.update_prefs(user_key, default_mode=mode)
        now = int(time.time())
        with self._connect() as conn:
            if server:
                conn.execute(
                    "UPDATE user_bindings SET default_mode = ?, updated_at = ? WHERE user_key = ? AND server = ?",
                    (mode, now, user_key, server),
                )
            else:
                conn.execute(
                    "UPDATE user_bindings SET default_mode = ?, updated_at = ? WHERE user_key = ?",
                    (mode, now, user_key),
                )

    # ------------------------------------------------------------------ #
    # Per-session last beatmap / MP room memory
    # ------------------------------------------------------------------ #
    def get_session(self, session_id: str) -> SessionContext:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM session_context WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if not row:
            return SessionContext(session_id=session_id)
        return SessionContext(
            session_id=row["session_id"],
            last_bid=row["last_bid"],
            last_mp_kind=row["last_mp_kind"],
            last_mp_id=row["last_mp_id"],
        )

    def set_last_bid(self, session_id: str, bid: int) -> None:
        now = int(time.time())
        cur = self.get_session(session_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO session_context (session_id, last_bid, last_mp_kind, last_mp_id, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    last_bid = excluded.last_bid,
                    updated_at = excluded.updated_at
                """,
                (session_id, int(bid), cur.last_mp_kind, cur.last_mp_id, now),
            )

    def set_last_mp(self, session_id: str, mp_kind: str, mp_id: int) -> None:
        now = int(time.time())
        cur = self.get_session(session_id)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO session_context (session_id, last_bid, last_mp_kind, last_mp_id, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    last_mp_kind = excluded.last_mp_kind,
                    last_mp_id = excluded.last_mp_id,
                    updated_at = excluded.updated_at
                """,
                (session_id, cur.last_bid, mp_kind, int(mp_id), now),
            )
