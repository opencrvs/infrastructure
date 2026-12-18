#!/usr/bin/env bash
# Checks the syntax of all alert rules and runs the unit tests. Needs Docker, nothing else.
#   files/monitoring/run-rule-tests.sh
set -euo pipefail
cd "$(dirname "$0")"
PROM_IMAGE="${PROM_IMAGE:-prom/prometheus:v3.17.0}"

docker run --rm --entrypoint sh -v "$PWD:/m:ro" "$PROM_IMAGE" -c '
  set -e
  cd /m
  promtool check rules rules/prometheus/*.yaml
  promtool test rules tests/opencrvs.rules.test.yaml
'
