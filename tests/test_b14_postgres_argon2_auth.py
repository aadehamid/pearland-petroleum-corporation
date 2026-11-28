#!/usr/bin/env python3
"""Offline tests for B14 Argon2id password hashing, api/seed_users.py, PostgresAuthRBACStore, and FastAPI wiring."""
from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from api.app import create_app
from api.auth_and_context import (
    PostgresAuthRBACStore,
    SEED_USERS,
    argon2_available,
    hash_password,
    verify_password,
)
from api.seed_users import main as seed_users_main


class _FakePgCursor:
    def __init__(self, state: dict[str, Any], conn: "_FakePgConn") -> None:
        self._state = state
        self._conn = conn
        self._rows: list[tuple[Any, ...]] = []
        self.rowcount = 0

    def __enter__(self) -> "_FakePgCursor":
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        if self._conn.closed:
            raise RuntimeError("connection is closed")
        self._conn.in_tx = True
        if self._conn.fail_next_execute:
            self._conn.fail_next_execute = False
            raise RuntimeError("injected SQL failure")
        q = " ".join(sql.split())
        self._rows = []
        self.rowcount = 0
        self._state["queries"].append(q)
        if q.startswith("INSERT INTO workflow_state.users"):
            uid, uname, p_hash, is_agent = params
            if uid not in self._state["users"]:
                self._state["users"][uid] = (uid, uname, p_hash, bool(is_agent))
                self.rowcount = 1
        elif q.startswith("UPDATE workflow_state.users SET password_hash"):
            p_hash, uid = params
            if uid in self._state["users"]:
                old = self._state["users"][uid]
                self._state["users"][uid] = (old[0], old[1], p_hash, old[3])
                self.rowcount = 1
        elif q.startswith("INSERT INTO workflow_state.role_assignments"):
            uid, role = params
            pair = (uid, role)
            if pair not in self._state["roles"]:
                self._state["roles"].add(pair)
                self.rowcount = 1
        elif q.startswith("SELECT user_id, password_hash FROM workflow_state.users"):
            (uname,) = params
            for u in self._state["users"].values():
                if u[1] == uname:
                    self._rows = [(u[0], u[2])]
                    break
        elif q.startswith("SELECT user_id, username, is_agent FROM workflow_state.users"):
            (uid,) = params
            if uid in self._state["users"]:
                u = self._state["users"][uid]
                self._rows = [(u[0], u[1], u[3])]
        elif q.startswith("SELECT role_name FROM workflow_state.role_assignments"):
            (uid,) = params
            self._rows = [(r,) for u, r in sorted(self._state["roles"]) if u == uid]

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)


class _FakePgConn:
    def __init__(self) -> None:
        self.state: dict[str, Any] = {"users": {}, "roles": set(), "queries": []}
        self.commits = 0
        self.rollbacks = 0
        self.in_tx = False
        self.closed = False
        self.fail_next_execute = False

    def cursor(self) -> _FakePgCursor:
        return _FakePgCursor(self.state, self)

    def commit(self) -> None:
        self.commits += 1
        self.in_tx = False

    def rollback(self) -> None:
        self.rollbacks += 1
        self.in_tx = False

    def close(self) -> None:
        self.closed = True
        self.in_tx = False


class TestB14PostgresArgon2Auth(unittest.TestCase):
    def test_argon2id_hashing_strict_prefix_and_legacy_scrypt_verification(self) -> None:
        self.assertTrue(argon2_available(), "argon2-cffi must be installed for B14 tests")
        self.assertIn("Auditor", {r[2] for r in SEED_USERS})
        a_hash = hash_password("correct-horse-battery", require_argon2=True)
        self.assertTrue(a_hash.startswith("$argon2id$"), a_hash)
        self.assertTrue(verify_password("correct-horse-battery", a_hash))
        self.assertFalse(verify_password("wrong-password", a_hash))
        self.assertFalse(verify_password("correct-horse-battery", "$argon2id$corrupted"))
        # Non-Argon2id variants ($argon2i$, $argon2d$) must be rejected
        self.assertFalse(verify_password("correct-horse-battery", a_hash.replace("$argon2id$", "$argon2i$", 1)))
        self.assertFalse(verify_password("", a_hash))

        # Legacy salted scrypt hash continues to verify cleanly
        s_hash = hash_password("legacy-pass-123", salt=b"0123456789abcdef")
        self.assertTrue(s_hash.startswith("scrypt$"))
        self.assertTrue(verify_password("legacy-pass-123", s_hash))
        self.assertFalse(verify_password("wrong-pass", s_hash))

    def test_postgres_auth_store_transactions_rollback_reconnect_and_dsn_redaction(self) -> None:
        fake_conn = _FakePgConn()
        store = PostgresAuthRBACStore(
            None, signing_secret="b14-test-secret-32-chars-minimum", conn=fake_conn, init_schema=True
        )
        inserted = store.seed_fixture_accounts("initial-secret-pass", require_argon2=True)
        self.assertEqual(inserted, len(SEED_USERS))
        self.assertFalse(fake_conn.in_tx)
        self.assertTrue(all(u[2].startswith("$argon2id$") for u in fake_conn.state["users"].values()))

        # Read paths MUST end their transactions (never left idle in transaction)
        commits_before = fake_conn.commits
        tok = store.issue_token("planner_1", "initial-secret-pass")
        self.assertIsNotNone(tok)
        self.assertFalse(fake_conn.in_tx)
        self.assertEqual(fake_conn.commits, commits_before + 1)
        assert tok is not None

        ctx = store.authenticate_request(tok, headers={"X-Role": "VP Supply and Operations"})
        self.assertIsNotNone(ctx)
        self.assertFalse(fake_conn.in_tx)
        self.assertEqual(fake_conn.commits, commits_before + 2)
        assert ctx is not None
        self.assertEqual(ctx["roles"], ["Planner"])

        # SQL failure triggers rollback cleanly
        fake_conn.fail_next_execute = True
        with self.assertRaises(RuntimeError):
            store.authenticate_request(tok)
        self.assertEqual(fake_conn.rollbacks, 1)
        self.assertFalse(fake_conn.in_tx)

        # Owned store automatically reconnects when connection is closed
        owned = PostgresAuthRBACStore.__new__(PostgresAuthRBACStore)
        owned._lock = store._lock
        owned.signing_secret = store.signing_secret
        owned._dsn = "postgresql://unused"
        owned._owns_conn = True
        dead_conn = _FakePgConn()
        dead_conn.closed = True
        reconnected_conn = _FakePgConn()
        reconnected_conn.state = fake_conn.state
        owned.conn = dead_conn
        open_calls = {"n": 0}

        def _fake_open() -> _FakePgConn:
            open_calls["n"] += 1
            return reconnected_conn

        owned._open_connection = _fake_open  # type: ignore[method-assign]
        ctx_after = owned.authenticate_request(tok)
        self.assertIsNotNone(ctx_after)
        self.assertEqual(open_calls["n"], 1)
        self.assertFalse(reconnected_conn.in_tx)

        # Real psycopg connect error on malformed DSN MUST NOT leak DSN password
        secret_dsn = "postgre://ppc_user:SuperSecretDsnPass99@127.0.0.1:5433/ppc"
        with self.assertRaises(RuntimeError) as cm:
            PostgresAuthRBACStore(secret_dsn, signing_secret="b14-test-secret-32-chars-minimum")
        self.assertNotIn("SuperSecretDsnPass99", str(cm.exception))
        self.assertNotIn("ppc_user", str(cm.exception))

    def test_fastapi_create_app_with_postgres_does_not_overwrite_seeded_passwords(self) -> None:
        fake_conn = _FakePgConn()
        seeder_store = PostgresAuthRBACStore(
            None, signing_secret="b14-test-secret-32-chars-minimum", conn=fake_conn, init_schema=True
        )
        seeder_store.seed_fixture_accounts("PreSeededSharedPass!", require_argon2=True)
        seeded_hashes = {uid: u[2] for uid, u in fake_conn.state["users"].items()}

        # Starting FastAPI against shared Postgres with a DIFFERENT fixture_password MUST NOT overwrite seeded hashes
        with tempfile.TemporaryDirectory(prefix="ppc-b14-app-") as tmpdir:
            app = create_app(
                state_dir=tmpdir,
                signing_secret="b14-test-secret-32-chars-minimum",
                fixture_password="DifferentRandomApiPass!",
                update_existing_passwords=True,
                postgres_conn=fake_conn,
            )
            with TestClient(app) as client:
                self.assertEqual(
                    {uid: u[2] for uid, u in fake_conn.state["users"].items()},
                    seeded_hashes,
                )
                r_ok = client.post(
                    "/api/v1/login/access-token",
                    data={"username": "auditor_1", "password": "PreSeededSharedPass!"},
                )
                self.assertEqual(r_ok.status_code, 200, r_ok.text)
                tok = r_ok.json()["access_token"]
                me = client.get(
                    "/api/v1/users/me",
                    headers={"Authorization": f"Bearer {tok}", "X-Role": "VP Supply and Operations"},
                )
                self.assertEqual(me.status_code, 200)
                self.assertEqual(me.json()["roles"], ["Auditor"])
                self.assertFalse(fake_conn.in_tx)

    def test_seed_users_cli_targets_stderr_and_dsn_failure_redaction(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ppc-b14-seed-") as tmpdir:
            db_path = Path(tmpdir) / "auth.db"

            # Neither target specified -> exit 2 with clear message
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_no_target = seed_users_main([], env={"PPC_FIXTURE_PASSWORD": "SuperSecretB14Pass!"})
            self.assertEqual(rc_no_target, 2)
            self.assertIn("--dsn-env or --sqlite-path", err_buf.getvalue())

            # Missing password env -> exit 2 with clear error on stderr
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_missing = seed_users_main(["--sqlite-path", str(db_path)], env={})
            self.assertEqual(rc_missing, 2)
            self.assertIn("PPC_FIXTURE_PASSWORD", err_buf.getvalue())

            # Malformed --dsn-env -> exit 1 with ZERO DSN/password leaked to stderr
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_bad_dsn = seed_users_main(
                    ["--dsn-env", "PPC_POSTGRES_DSN"],
                    env={
                        "PPC_FIXTURE_PASSWORD": "SuperSecretB14Pass!",
                        "PPC_POSTGRES_DSN": "postgre://u:TopSecretDbPwd88@127.0.0.1:5433/ppc",
                    },
                )
            self.assertEqual(rc_bad_dsn, 1)
            self.assertNotIn("TopSecretDbPwd88", err_buf.getvalue())
            self.assertNotIn("SuperSecretB14Pass!", err_buf.getvalue())

            # Valid SQLite seed trims surrounding newline consistently with api/app.py
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc_ok = seed_users_main(
                    ["--sqlite-path", str(db_path)],
                    env={"PPC_FIXTURE_PASSWORD": "SuperSecretB14Pass!\n"},
                )
            self.assertEqual(rc_ok, 0)
            stdout_text = out_buf.getvalue()
            self.assertNotIn("SuperSecretB14Pass!", stdout_text)
            self.assertNotIn("$argon2id$", stdout_text)
            summary = json.loads(stdout_text)
            self.assertEqual(summary["status"], "SEEDED")
            self.assertEqual(summary["hash_algorithm"], "argon2id")
            self.assertEqual(summary["newly_inserted"], len(SEED_USERS))

            conn = sqlite3.connect(str(db_path))
            try:
                hashes = [r[0] for r in conn.execute("SELECT password_hash FROM users").fetchall()]
            finally:
                conn.close()
            self.assertEqual(len(hashes), len(SEED_USERS))
            self.assertTrue(all(h.startswith("$argon2id$") for h in hashes))
            self.assertTrue(verify_password("SuperSecretB14Pass!", hashes[0]))


if __name__ == "__main__":
    unittest.main()
