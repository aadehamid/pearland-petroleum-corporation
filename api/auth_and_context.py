#!/usr/bin/env python3
"""Slice 1 fixture user/role seeder and signed session RBAC stores (WP-3B, B14, N10).

Enforces server-side authentication and RBAC backed by either:
- PostgreSQL (`workflow_state.users` and `workflow_state.role_assignments`, B14 deployment parity)
- SQLite (`users` and `role_assignments`, offline CI and local zero-infra fallback)

Security invariants:
- Argon2id (`$argon2id$`) password hashing via `argon2-cffi` when available (required for B14 /
  `api/seed_users.py`), with salted scrypt verification preserved for stdlib-only offline runs
- HMAC-SHA256 signed bearer tokens bound to server-side `user_id` with UTC expiration
- Forged client role headers (e.g. `X-Role`) are strictly ignored in favor of DB `role_assignments`
- PostgreSQL read paths always end their transaction cleanly (never left idle in transaction),
  reconnect on closed connections, roll back on errors, and never leak raw DSNs in exceptions
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

try:
    from argon2 import PasswordHasher as _Argon2PasswordHasher
    from argon2.exceptions import Argon2Error as _Argon2Error

    _ARGON2_HASHER: Any = _Argon2PasswordHasher()
except ImportError:  # pragma: no cover - stdlib fallback when argon2-cffi is not installed
    _ARGON2_HASHER = None
    _Argon2Error = ValueError


SEED_USERS: tuple[tuple[str, str, str, bool], ...] = (
    ("usr-shift-sup", "shift_supervisor", "Shift Supervisor", False),
    ("usr-ref-ops", "refinery_ops_mgr", "Refinery Operations Manager", False),
    ("usr-comm-mgr", "commercial_mgr", "Commercial Manager", False),
    ("usr-vp-ops", "vp_supply_ops", "VP Supply and Operations", False),
    ("usr-planner", "planner_1", "Planner", False),
    ("usr-auditor", "auditor_1", "Auditor", False),
    ("usr-steward", "identity_steward", "IDENTITY_STEWARD", False),
    ("usr-agent-1", "ppc_agent_1", "Agent", True),
)


def argon2_available() -> bool:
    return _ARGON2_HASHER is not None


def hash_password(
    password: str,
    salt: bytes | None = None,
    *,
    require_argon2: bool = False,
) -> str:
    """Hash a password with Argon2id when available (B14), or salted scrypt in stdlib-only runs."""
    if not isinstance(password, str) or not password:
        raise ValueError("password must be a non-empty string")
    if salt is None and _ARGON2_HASHER is not None:
        return str(_ARGON2_HASHER.hash(password))
    if require_argon2:
        raise RuntimeError("argon2-cffi is required for B14 Argon2id password hashing")
    salt_b = salt or os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt_b, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt_b).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against either an Argon2id ($argon2id$...) or legacy scrypt$ hash."""
    if not isinstance(password, str) or not isinstance(stored_hash, str) or not stored_hash:
        return False
    if stored_hash.startswith("$argon2id$"):
        if _ARGON2_HASHER is None:
            return False
        try:
            return bool(_ARGON2_HASHER.verify(stored_hash, password))
        except (_Argon2Error, ValueError):
            return False
    if stored_hash.startswith("scrypt$"):
        parts = stored_hash.split("$", 2)
        if len(parts) != 3:
            return False
        _, salt_b64, dk_b64 = parts
        try:
            salt_b = base64.b64decode(salt_b64)
            expected = base64.b64decode(dk_b64)
        except ValueError:
            return False
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt_b, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    return False


def _sign_token(signing_secret: bytes, user_id: str, ttl_minutes: int) -> str:
    exp = int((datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).timestamp())
    payload = {"sub": user_id, "exp": exp}
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii")
    sig = hmac.new(signing_secret, body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def _verify_signed_token(signing_secret: bytes, token: str) -> str | None:
    if not isinstance(token, str) or "." not in token or not token.isascii():
        return None
    body, sig = token.rsplit(".", 1)
    body_bytes = body.encode("ascii")
    expected_sig = hmac.new(signing_secret, body_bytes, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(body_bytes).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or "exp" not in payload or "sub" not in payload:
        return None
    try:
        exp = int(payload["exp"])
    except (TypeError, ValueError):
        return None
    if exp <= int(datetime.now(timezone.utc).timestamp()):
        return None
    return str(payload["sub"])


class AuthRBACStore:
    """SQLite local-fixture users + role_assignments store with HMAC-SHA256 signed session tokens."""

    def __init__(self, db_path: str | Path, signing_secret: str, *, check_same_thread: bool = True):
        if len(signing_secret) < 16:
            raise ValueError("signing_secret must be at least 16 characters")
        self._lock = threading.RLock()
        self.db_path = Path(db_path)
        self.signing_secret = signing_secret.encode("utf-8")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=check_same_thread)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    is_agent INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS role_assignments (
                    user_id TEXT NOT NULL,
                    role_name TEXT NOT NULL,
                    PRIMARY KEY (user_id, role_name)
                );
                """
            )
            self.conn.commit()

    def seed_fixture_accounts(
        self,
        fixture_password: str = "ppc-fixture-dev-only",
        *,
        update_existing_passwords: bool = False,
        require_argon2: bool = False,
    ) -> int:
        inserted = 0
        with self._lock:
            for uid, uname, role, is_agent in SEED_USERS:
                p_hash = hash_password(fixture_password, require_argon2=require_argon2)
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO users (user_id, username, password_hash, is_agent) VALUES (?, ?, ?, ?)",
                    (uid, uname, p_hash, 1 if is_agent else 0),
                )
                if cur.rowcount == 0 and update_existing_passwords:
                    self.conn.execute(
                        "UPDATE users SET password_hash = ? WHERE user_id = ?",
                        (p_hash, uid),
                    )
                self.conn.execute(
                    "INSERT OR IGNORE INTO role_assignments (user_id, role_name) VALUES (?, ?)",
                    (uid, role),
                )
                if cur.rowcount > 0:
                    inserted += 1
            self.conn.commit()
        return inserted

    def issue_token(self, username: str, password: str, ttl_minutes: int = 60) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT user_id, password_hash FROM users WHERE username = ?", (username,)).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            return None
        return _sign_token(self.signing_secret, str(row["user_id"]), ttl_minutes)

    def authenticate_request(self, token: str, headers: Mapping[str, str] | None = None) -> dict[str, Any] | None:
        """Verify signed token and load authoritative roles from DB (strictly ignoring X-Role headers)."""
        _ = headers  # Forged client role headers are NEVER trusted (B14)
        uid = _verify_signed_token(self.signing_secret, token)
        if uid is None:
            return None
        with self._lock:
            user = self.conn.execute("SELECT user_id, username, is_agent FROM users WHERE user_id = ?", (uid,)).fetchone()
            if user is None:
                return None
            roles = [
                r["role_name"]
                for r in self.conn.execute(
                    "SELECT role_name FROM role_assignments WHERE user_id = ? ORDER BY role_name", (uid,)
                ).fetchall()
            ]
        return {
            "user_id": user["user_id"],
            "username": user["username"],
            "is_agent": bool(user["is_agent"]),
            "roles": roles,
        }

    def close(self) -> None:
        with self._lock:
            self.conn.close()


class PostgresAuthRBACStore:
    """PostgreSQL B14 users + role_assignments store under `workflow_state` with Argon2id + signed tokens."""

    def __init__(
        self,
        dsn: str | None,
        signing_secret: str,
        *,
        conn: Any | None = None,
        init_schema: bool = False,
    ):
        if len(signing_secret) < 16:
            raise ValueError("signing_secret must be at least 16 characters")
        if conn is None and (not isinstance(dsn, str) or not dsn.strip()):
            raise ValueError("Either a PostgreSQL DSN or an open DB connection must be supplied")
        self._lock = threading.RLock()
        self.signing_secret = signing_secret.encode("utf-8")
        self._dsn = dsn.strip() if isinstance(dsn, str) else None
        self._owns_conn = conn is None
        self.conn: Any = conn if conn is not None else self._open_connection()
        if init_schema:
            self._init_schema()

    def _open_connection(self) -> Any:
        assert self._dsn is not None
        try:
            import psycopg

            return psycopg.connect(self._dsn)
        except Exception as exc:
            # Suppress raw libpq error message (`from None`) so malformed DSN passwords never reach stderr/logs
            raise RuntimeError(f"PostgreSQL connection failed ({type(exc).__name__})") from None

    def _ensure_connection(self) -> Any:
        if self._owns_conn and (self.conn is None or bool(getattr(self.conn, "closed", False))):
            self.conn = self._open_connection()
        return self.conn

    def _rollback_or_reset(self) -> None:
        if self.conn is None:
            return
        try:
            self.conn.rollback()
        except Exception:
            if self._owns_conn:
                try:
                    self.conn.close()
                except Exception:
                    pass
                self.conn = None

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._ensure_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute("CREATE SCHEMA IF NOT EXISTS workflow_state")
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS workflow_state.users (
                            user_id TEXT PRIMARY KEY,
                            username TEXT NOT NULL UNIQUE,
                            password_hash TEXT NOT NULL,
                            is_agent BOOLEAN NOT NULL DEFAULT FALSE
                        )
                        """
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS workflow_state.role_assignments (
                            user_id TEXT NOT NULL REFERENCES workflow_state.users(user_id) ON DELETE CASCADE,
                            role_name TEXT NOT NULL,
                            PRIMARY KEY (user_id, role_name)
                        )
                        """
                    )
                conn.commit()
            except Exception:
                self._rollback_or_reset()
                raise

    def seed_fixture_accounts(
        self,
        fixture_password: str,
        *,
        update_existing_passwords: bool = False,
        require_argon2: bool = True,
    ) -> int:
        inserted = 0
        with self._lock:
            conn = self._ensure_connection()
            try:
                with conn.cursor() as cur:
                    for uid, uname, role, is_agent in SEED_USERS:
                        p_hash = hash_password(fixture_password, require_argon2=require_argon2)
                        cur.execute(
                            """
                            INSERT INTO workflow_state.users (user_id, username, password_hash, is_agent)
                            VALUES (%s, %s, %s, %s)
                            ON CONFLICT (user_id) DO NOTHING
                            """,
                            (uid, uname, p_hash, bool(is_agent)),
                        )
                        was_inserted = cur.rowcount > 0
                        if not was_inserted and update_existing_passwords:
                            cur.execute(
                                "UPDATE workflow_state.users SET password_hash = %s WHERE user_id = %s",
                                (p_hash, uid),
                            )
                        cur.execute(
                            """
                            INSERT INTO workflow_state.role_assignments (user_id, role_name)
                            VALUES (%s, %s)
                            ON CONFLICT (user_id, role_name) DO NOTHING
                            """,
                            (uid, role),
                        )
                        if was_inserted:
                            inserted += 1
                conn.commit()
            except Exception:
                self._rollback_or_reset()
                raise
        return inserted

    def _run_read_with_retry(self, fn: Any) -> Any:
        last_exc: Exception | None = None
        attempts = 2 if self._owns_conn else 1
        for attempt in range(attempts):
            with self._lock:
                conn = self._ensure_connection()
                try:
                    result = fn(conn)
                    # Always close the read transaction so PostgreSQL never holds idle-in-transaction locks
                    conn.commit()
                    return result
                except Exception as exc:
                    self._rollback_or_reset()
                    last_exc = exc
                    if not self._owns_conn or attempt + 1 >= attempts:
                        raise
                    if self.conn is not None:
                        try:
                            self.conn.close()
                        except Exception:
                            pass
                        self.conn = None
        assert last_exc is not None
        raise last_exc

    def issue_token(self, username: str, password: str, ttl_minutes: int = 60) -> str | None:
        def _fetch(conn: Any) -> tuple[Any, ...] | None:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id, password_hash FROM workflow_state.users WHERE username = %s",
                    (username,),
                )
                return cur.fetchone()

        row = self._run_read_with_retry(_fetch)
        if row is None or not verify_password(password, str(row[1])):
            return None
        return _sign_token(self.signing_secret, str(row[0]), ttl_minutes)

    def authenticate_request(self, token: str, headers: Mapping[str, str] | None = None) -> dict[str, Any] | None:
        """Verify signed token and load authoritative roles from PostgreSQL (strictly ignoring X-Role)."""
        _ = headers  # Forged client role headers are NEVER trusted (B14)
        uid = _verify_signed_token(self.signing_secret, token)
        if uid is None:
            return None

        def _fetch(conn: Any) -> tuple[tuple[Any, ...] | None, list[str]]:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT user_id, username, is_agent FROM workflow_state.users WHERE user_id = %s",
                    (uid,),
                )
                user_row = cur.fetchone()
                if user_row is None:
                    return None, []
                cur.execute(
                    "SELECT role_name FROM workflow_state.role_assignments WHERE user_id = %s ORDER BY role_name",
                    (uid,),
                )
                role_rows = [str(r[0]) for r in cur.fetchall()]
                return user_row, role_rows

        user, roles = self._run_read_with_retry(_fetch)
        if user is None:
            return None
        return {
            "user_id": str(user[0]),
            "username": str(user[1]),
            "is_agent": bool(user[2]),
            "roles": roles,
        }

    def close(self) -> None:
        if self._owns_conn and self.conn is not None:
            with self._lock:
                try:
                    self.conn.close()
                finally:
                    self.conn = None
