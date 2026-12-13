#!/usr/bin/env bash
# PPC formal verification (ADR-0050, ADR-0064, ADR-0071 condition 1.5).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
exec python3 -B -m scripts.quint_checks
