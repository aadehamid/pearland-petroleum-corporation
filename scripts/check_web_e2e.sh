#!/usr/bin/env bash
# Real-browser Playwright E2E suite for apps/web/ against the live FastAPI workspace backend.
# Starts an ephemeral loopback server with temporary state and per-run random credentials,
# runs headless Chromium across all 7 workspace tabs (login/RBAC, Scenarios A/B/C, OT/SIS,
# PPC-018 Evidence & Reports, @relate/relate-wasm Web Worker, Policy Gate dual-control approvals,
# and Saved Investigations),
# and cleans up all processes and temporary state on exit.
#
# Usage: scripts/check_web_e2e.sh
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
# One release cutoff for every uv run these checks start (scripts/check_env.sh).
. scripts/check_env.sh
export PYTHONDONTWRITEBYTECODE=1

if [ ! -d apps/web/node_modules ]; then
  echo "FAIL: apps/web/node_modules missing; run 'npm ci --prefix apps/web' first." >&2
  exit 1
fi

echo "== Building apps/web production bundle =="
(cd apps/web && npm run typecheck && npm run build)

TMP_STATE="$(mktemp -d "${TMPDIR:-/tmp}/ppc-web-e2e.XXXXXX")"
SERVER_LOG="$TMP_STATE/uvicorn.log"
SERVER_PID=""

cleanup() {
  local rc=$?
  if [ "$rc" -ne 0 ] && [ -f "$SERVER_LOG" ]; then
    echo "--- FastAPI backend log (exit $rc) ---" >&2
    cat "$SERVER_LOG" >&2
  fi
  if [ -n "$SERVER_PID" ]; then
    pkill -TERM -P "$SERVER_PID" 2>/dev/null || true
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    for _ in 1 2 3 4 5; do
      if ! kill -0 "$SERVER_PID" 2>/dev/null && ! pgrep -P "$SERVER_PID" >/dev/null 2>&1; then
        break
      fi
      sleep 0.2
    done
    pkill -KILL -P "$SERVER_PID" 2>/dev/null || true
    kill -KILL "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  rm -rf "$TMP_STATE"
  exit "$rc"
}
trap cleanup EXIT INT TERM

PORT="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()')"
SIGNING_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
FIXTURE_PASSWORD="$(python3 -c 'import secrets; print("ppcE2E-" + secrets.token_urlsafe(18))')"

echo "== Starting ephemeral FastAPI workspace backend on 127.0.0.1:${PORT} =="
PPC_WORKSPACE_STATE_DIR="$TMP_STATE/state" \
PPC_SIGNING_SECRET="$SIGNING_SECRET" \
PPC_FIXTURE_PASSWORD="$FIXTURE_PASSWORD" \
PPC_EXPOSE_FIXTURE_ROSTER="0" \
PPC_POSTGRES_DSN="" \
PPC_ENABLE_LIVE_LLM="0" \
uv run --no-project \
  --with fastapi \
  --with uvicorn \
  --with argon2-cffi \
  --with python-multipart \
  --with pyyaml \
  --with jsonschema \
  --with pyomo \
  --with highspy \
  --with numpy \
  python3 -m uvicorn api.app:create_default_app --factory --host 127.0.0.1 --port "$PORT" \
  >"$SERVER_LOG" 2>&1 &
SERVER_PID="$!"

READY=0
for _ in $(seq 1 90); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "FAIL: FastAPI server exited prematurely:" >&2
    exit 1
  fi
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:${PORT}/api/v1/utils/health-check', timeout=2).read()" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 0.5
done

if [ "$READY" -ne 1 ]; then
  echo "FAIL: FastAPI server did not become healthy within 45s:" >&2
  exit 1
fi

echo "== Running Playwright headless Chromium E2E tests =="
PPC_E2E_BASE_URL="http://127.0.0.1:${PORT}" \
PPC_E2E_PASSWORD="$FIXTURE_PASSWORD" \
PPC_E2E_OUTPUT_DIR="$TMP_STATE/pw-out" \
npm --prefix apps/web run test:e2e
