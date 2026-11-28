-- PPC PostgreSQL Slice 1 Initialization (ADR-0046, ADR-0047, ADR-0055 G2-c)
-- Consolidates CTRM, TimescaleDB historian, pgvector evidence, Dagster metadata,
-- atomic Silver staging + InboxReceipt, and workflow/approval/RBAC/LangGraph state
-- into one PostgreSQL instance (Cloudflare D1 is not used in v1).

CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS vector;

CREATE SCHEMA IF NOT EXISTS ctrm;
CREATE SCHEMA IF NOT EXISTS historian;
CREATE SCHEMA IF NOT EXISTS evidence;
CREATE SCHEMA IF NOT EXISTS dagster;
CREATE SCHEMA IF NOT EXISTS silver_staging;
CREATE SCHEMA IF NOT EXISTS workflow_state;

CREATE TABLE IF NOT EXISTS workflow_state.users (
    user_id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_agent BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS workflow_state.role_assignments (
    user_id TEXT NOT NULL REFERENCES workflow_state.users(user_id) ON DELETE CASCADE,
    role_name TEXT NOT NULL,
    PRIMARY KEY (user_id, role_name)
);
