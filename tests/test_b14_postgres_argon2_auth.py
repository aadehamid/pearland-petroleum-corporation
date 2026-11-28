#!/usr/bin/env python3
"""Offline tests for B14 Argon2id password hashing, api/seed_users.py, and PostgresAuthRBACStore."""
from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

from api.auth_and_context import (
    PostgresAuthRBACStore,
    SEED_USERS,
    argon2_available,
    hash_password,
    verify_password,
)
from api.seed_users import main as seed_users_main


class _FakePgCursor:
    def __init__(self, state: dict[str, Any]) -> None:
        self._state = state
        self._rows: list[tuple[Any, ...]] = []
        self.rowcount = 0

    def __enter__(self) -> "_FakePgCursor":
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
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
        self.closed = False

    def cursor(self) -> _FakePgCursor:
        return _FakePgCursor(self.state)

    def commit(self) -> None:
        self.commits += 1

    def close(self) -> None:
        self.closed = True


class TestB14PostgresArgon2Auth(unittest.TestCase):
    def test_argon2id_hashing_and_legacy_scrypt_verification(self) -> None:
        self.assertTrue(argon2_available(), "argon2-cffi must be installed for B14 tests")
        a_hash = hash_password("correct-horse-battery", require_argon2=True)
        self.assertTrue(a_hash.startswith("$argon2id$"), a_hash)
        self.assertTrue(verify_password("correct-horse-battery", a_hash))
        self.assertFalse(verify_password("wrong-password", a_hash))
        self.assertFalse(verify_password("correct-horse-battery", "$argon2id$corrupted"))
        self.assertFalse(verify_password("", a_hash))

        # Legacy salted scrypt hash continues to verify cleanly
        s_hash = hash_password("legacy-pass-123", salt=b"0123456789abcdef")
        self.assertTrue(s_hash.startswith("scrypt$"))
        self.assertTrue(verify_password("legacy-pass-123", s_hash))
        self.assertFalse(verify_password("wrong-pass", s_hash))

    def test_postgres_auth_store_seeds_argon2id_and_ignores_forged_headers(self) -> None:
        fake_conn = _FakePgConn()
        store = PostgresAuthRBACStore(None, signing_secret="b14-test-secret-32-chars-minimum", conn=fake_conn)
        inserted = store.seed_fixture_accounts("initial-secret-pass", require_argon2=True)
        self.assertEqual(inserted, len(SEED_USERS))
        self.assertEqual(len(fake_conn.state["users"]), len(SEED_USERS))
        self.assertTrue(all(u[2].startswith("$argon2id$") for u in fake_conn.state["users"].values()))

        # Token issuance, role lookup, and forged X-Role header rejection
        tok = store.issue_token("planner_1", "initial-secret-pass")
        self.assertIsNotNone(tok)
        assert tok is not None
        self.assertIsNone(store.issue_token("planner_1", "wrong-pass"))
        ctx = store.authenticate_request(tok, headers={"X-Role": "VP Supply and Operations"})
        self.assertIsNotNone(ctx)
        assert ctx is not None
        self.assertEqual(ctx["roles"], ["Planner"])
        self.assertFalse(ctx["is_agent"])

        # Expired or tampered token is rejected
        expired_tok = store.issue_token("planner_1", "initial-secret-pass", ttl_minutes=-5)
        assert expired_tok is not None
        self.assertIsNone(store.authenticate_request(expired_tok))
        self.assertIsNone(store.authenticate_request(tok[:-1] + ("0" if tok[-1] != "0" else "1")))

        # Password rotation works cleanly
        inserted_again = store.seed_fixture_accounts(
            "rotated-secret-pass", update_existing_passwords=True, require_argon2=True
        )
        self.assertEqual(inserted_again, 0)
        self.assertIsNone(store.issue_token("planner_1", "initial-secret-pass"))
        self.assertIsNotNone(store.issue_token("planner_1", "rotated-secret-pass"))

    def test_seed_users_cli_seeds_argon2id_and_never_leaks_secrets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ppc-b14-seed-") as tmpdir:
            db_path = Path(tmpdir) / "auth.db"
            # Missing password env fails closed with exit 2
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                rc_missing = seed_users_main(["--sqlite-path", str(db_path)], env={})
            self.assertEqual(rc_missing, 2)

            # Valid env seeds all 7 accounts with Argon2id hashes and prints zero passwords/hashes
            out_buf = io.StringIO()
            with redirect_stdout(out_buf):
                rc_ok = seed_users_main(
                    ["--sqlite-path", str(db_path)],
                    env={"PPC_FIXTURE_PASSWORD": "SuperSecretB14Pass!"},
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


if __name__ == "__main__":
    unittest.main()
