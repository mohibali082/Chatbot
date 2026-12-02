#!/bin/sh
# Single-container start (used by Railway and any host that cannot share a volume between services):
# 1. schema + checkpoint tables + seed data, 2. background worker (restarted if it exits), 3. the API.
# docker-compose does not use this: it runs migrate, api and worker as separate services.
set -e
python -m scripts.bootstrap
(while true; do python -m worker.main || echo "worker exited, restarting in 3 s" >&2; sleep 3; done) &
exec uvicorn app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}"
