#!/bin/bash
set -euo pipefail
# Run only on an operator-managed host after reviewing the deployment plan.
image=${1:?Immutable container image digest required}
release=${2:?Exact release directory required}
[[ "$image" =~ ^[^[:space:]@]+@sha256:[a-f0-9]{64}$ ]]
[[ "$release" == /opt/chart/releases/* && -d "$release" ]]
test -f "$release/deploy/chart/runtime.json"
test -d "$release/data"
test -n "${AWS_DEFAULT_REGION:-}"
test -n "${LOG_GROUP:-}"
docker run --rm --network host --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  -v "$release/data:/data:ro" -v "$release/deploy/chart:/config:ro" \
  "$image" python -m deploy.chart.deployment_preflight --config /config/runtime.json
if docker inspect chart-app >/dev/null 2>&1; then
  docker exec chart-app python -c 'import sqlite3; c=sqlite3.connect("/data/identity.sqlite3"); assert c.execute("SELECT count(*) FROM studies WHERE kind=\"research\" AND state=\"open\"").fetchone()[0] == 0, "Close real collection before deployment"'
  docker stop --time 30 chart-app
  docker rename chart-app "chart-previous-$(date +%Y%m%d%H%M%S)"
fi
docker run -d --name chart-app --restart unless-stopped --network host \
  --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  --memory 1400m --memory-swap 1400m --cpus 2 --pids-limit 160 \
  --log-driver awslogs --log-opt "awslogs-region=$AWS_DEFAULT_REGION" --log-opt "awslogs-group=$LOG_GROUP" --log-opt awslogs-stream=application \
  -v "$release/data:/data" -v "$release/deploy/chart:/config:ro" -v /opt/chart/baseline:/baseline:ro \
  "$image"
