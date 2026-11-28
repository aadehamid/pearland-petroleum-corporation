#!/usr/bin/env python3
"""B14 / N10 Fixture Account Seeder for PostgreSQL (`workflow_state`) and SQLite with Argon2id hashing.

Reads the fixture password strictly from an environment variable (never CLI argv), trims
surrounding whitespace consistently with `api/app.py`, and seeds all Slice 1 fixture accounts
(`SEED_USERS`) into `workflow_state.users` and `workflow_state.role_assignments` with Argon2id
hashes (`argon2-cffi`). Never prints passwords, hashes, or database DSNs.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from api.auth_and_context import AuthRBACStore, PostgresAuthRBACStore, SEED_USERS


def seed_accounts(
    *,
    password: str,
    postgres_dsn: str | None = None,
    sqlite_path: str | Path | None = None,
    update_existing_passwords: bool = False,
    pg_conn: Any | None = None,
) -> dict[str, object]:
    """Seed all PPC Slice 1 fixture accounts using Argon2id into PostgreSQL or SQLite."""
    clean_password = password.strip() if isinstance(password, str) else ""
    if len(clean_password) < 8:
        raise ValueError("Fixture password must be at least 8 non-whitespace characters")
    has_pg = bool(postgres_dsn) or pg_conn is not None
    if has_pg == bool(sqlite_path):
        raise ValueError("Specify exactly one target: --dsn-env or --sqlite-path")

    ephemeral_secret = secrets.token_hex(32)
    if has_pg:
        store: AuthRBACStore | PostgresAuthRBACStore = PostgresAuthRBACStore(
            postgres_dsn,
            signing_secret=ephemeral_secret,
            conn=pg_conn,
            init_schema=True,
        )
        backend = "postgres"
    else:
        assert sqlite_path is not None
        store = AuthRBACStore(sqlite_path, signing_secret=ephemeral_secret)
        backend = "sqlite"
    try:
        inserted = store.seed_fixture_accounts(
            clean_password,
            update_existing_passwords=update_existing_passwords,
            require_argon2=True,
        )
    finally:
        store.close()
    return {
        "status": "SEEDED",
        "backend": backend,
        "hash_algorithm": "argon2id",
        "total_fixture_accounts": len(SEED_USERS),
        "newly_inserted": inserted,
        "updated_existing_passwords": update_existing_passwords,
    }


def main(argv: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    src_env = os.environ if env is None else env
    parser = argparse.ArgumentParser(
        description="Seed PPC Slice 1 fixture users with Argon2id hashes into PostgreSQL or SQLite (B14, N10)."
    )
    parser.add_argument(
        "--dsn-env",
        default=None,
        help="Environment variable holding the PostgreSQL DSN (e.g. PPC_POSTGRES_DSN).",
    )
    parser.add_argument(
        "--sqlite-path",
        type=Path,
        default=None,
        help="Target SQLite auth.db path for local/offline seeding.",
    )
    parser.add_argument(
        "--password-env",
        default="PPC_FIXTURE_PASSWORD",
        help="Environment variable holding the fixture password (never passed on CLI argv).",
    )
    parser.add_argument(
        "--update-existing-passwords",
        action="store_true",
        default=False,
        help="Rotate password hashes for existing fixture accounts.",
    )
    args = parser.parse_args(argv)

    if bool(args.dsn_env) == bool(args.sqlite_path):
        print(
            json.dumps(
                {
                    "status": "FAILED",
                    "error": "Specify exactly one target: --dsn-env or --sqlite-path",
                }
            ),
            file=sys.stderr,
        )
        return 2

    password = src_env.get(args.password_env, "").strip()
    if len(password) < 8:
        print(
            json.dumps(
                {
                    "status": "FAILED",
                    "error": f"Environment variable {args.password_env!r} must be set to at least 8 characters",
                }
            ),
            file=sys.stderr,
        )
        return 2

    dsn = src_env.get(args.dsn_env, "").strip() if args.dsn_env else None
    if args.dsn_env and not dsn:
        print(
            json.dumps(
                {
                    "status": "FAILED",
                    "error": f"Environment variable {args.dsn_env!r} is unset or empty",
                }
            ),
            file=sys.stderr,
        )
        return 2

    try:
        summary = seed_accounts(
            password=password,
            postgres_dsn=dsn,
            sqlite_path=args.sqlite_path,
            update_existing_passwords=args.update_existing_passwords,
        )
    except Exception as exc:
        print(json.dumps({"status": "FAILED", "error": type(exc).__name__}), file=sys.stderr)
        return 1

    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
