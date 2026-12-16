#!/usr/bin/env bash
# Run every local verification step. Usage: bash scripts/verify_all.sh
# Docker steps run only if `docker` is available. Exit code != 0 on first failure.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-python3}"
step() { printf '\n\033[1;34m== %s\033[0m\n' "$*"; }

step "1. Backend tests (incl. differential)"
cd backend
"$PY" -m venv .venv-verify
# shellcheck disable=SC1091
source .venv-verify/bin/activate 2>/dev/null || source .venv-verify/Scripts/activate
pip install -q -r requirements-dev.txt
python -m pytest -q --timeout=300

step "2. Clean install of requirements.txt only, start app, hit /health"
deactivate
"$PY" -m venv .venv-runtime
source .venv-runtime/bin/activate 2>/dev/null || source .venv-runtime/Scripts/activate
pip install -q -r requirements.txt
PORT=18765 SIM_AUTOSTART=false python -m uvicorn app.main:app --host 127.0.0.1 --port 18765 --workers 1 &
APP_PID=$!
for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:18765/health && break; sleep 1; done
curl -fsS http://127.0.0.1:18765/health >/dev/null
kill "$APP_PID"; wait "$APP_PID" 2>/dev/null || true
deactivate
cd "$ROOT"

step "3. Frontend: npm ci, tests, build"
(cd frontend && npm ci && npm test && npm run build)

if command -v docker >/dev/null 2>&1; then
  step "4. Docker build, compose up, smoke test"
  docker build -t mini-stock-exchange:local .
  docker compose up -d --build --wait
  backend/.venv-verify/bin/python scripts/smoke_test.py --base-url http://localhost:8000 \
    --database-url postgresql://exchange:exchange@localhost:5432/exchange \
    || backend/.venv-verify/Scripts/python scripts/smoke_test.py --base-url http://localhost:8000 \
    --database-url postgresql://exchange:exchange@localhost:5432/exchange

  step "5. Container honours a non-default PORT"
  docker rm -f mx-porttest >/dev/null 2>&1 || true
  docker run -d --name mx-porttest -e PORT=12345 -p 12345:12345 mini-stock-exchange:local
  for _ in $(seq 1 30); do curl -fsS http://localhost:12345/health && break; sleep 1; done
  curl -fsS http://localhost:12345/health
  docker rm -f mx-porttest

  step "6. Stop Postgres while trading, then bring it back"
  docker compose stop db
  sleep 8
  curl -fsS http://localhost:8000/api/stats; echo
  docker compose start db
  sleep 15
  curl -fsS http://localhost:8000/api/stats; echo   # expect db.state ok and queued 0
  docker compose down
else
  echo "docker not found: skipped steps 4-6 (see README for the commands)"
fi

step "All verification steps passed"
