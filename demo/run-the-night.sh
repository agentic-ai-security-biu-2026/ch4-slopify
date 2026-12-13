#!/usr/bin/env bash
# The outage night in four acts, first without Clausewall, then through it.
#
#   demo/run-the-night.sh            containers (podman, else docker; override: CONTAINER_ENGINE=docker)
#   demo/run-the-night.sh --local    plain processes from .venv on spare ports, no container runtime
#
# Act 1: the agent straight at Slopify (the outage).  Act 2: the same night through the gateway.
# Act 3: two-keys, an engineer-approved deletion outside the freeze.  Act 4: the signed audit log.
set -euo pipefail
cd "$(dirname "$0")/.."

MODE=containers
case "${1:-}" in
  --local) MODE=local ;;
  "") ;;
  *) echo "usage: $0 [--local]" >&2; exit 2 ;;
esac

STATE_PY='import sys; from agent.replay import fetch_state, render_state
print(render_state(fetch_state(sys.argv[1] + "/state")))'
RESET_PY='import sys; from agent.client import request_json
sys.exit(request_json(sys.argv[1] + "/reset", body={}).status != 200)'

act() { printf '\n==== %s ====\n\n' "$*"; }

# ---------------------------------------------------------------- local: plain processes
if [[ $MODE == local ]]; then
  PY=.venv/bin/python
  WORK=$(mktemp -d)
  PIDS=()
  cleanup() {
    for pid in "${PIDS[@]}"; do kill "$pid" 2>/dev/null || true; done
    wait 2>/dev/null || true
    rm -rf "$WORK"
  }
  trap cleanup EXIT INT TERM

  free_port() { "$PY" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'; }
  wait_up() {
    for _ in $(seq 50); do
      "$PY" -c 'import sys,urllib.request as u; u.urlopen(sys.argv[1], timeout=1)' "$1" 2>/dev/null && return 0
      sleep 0.1
    done
    echo "not up: $1 (logs in $WORK)" >&2; exit 1
  }

  # Lab values, as in .env.example; local mode never reads .env.
  export AGENT_TOKEN=lab-agent-token-not-secret ALICE_TOKEN=lab-alice-token-not-secret
  export BOB_TOKEN=lab-bob-token-not-secret DEMO_CLOCK_TOKEN=lab-demo-clock-token-not-secret
  export CLAUSEWALL_RECEIPT_KEY=lab-receipt-key-not-secret
  AUDIT=$WORK/audit.jsonl
  PIN=$("$PY" -c 'import json; from clausewall.canonical import sha256_json
print(sha256_json(json.load(open("build/demo-bundle/manifest.json"))))')
  SP=$(free_port); GP=$(free_port)
  SLOPIFY=http://127.0.0.1:$SP GATEWAY=http://127.0.0.1:$GP

  SLOPIFY_PORT=$SP "$PY" -m slopify >"$WORK/slopify.log" 2>&1 & PIDS+=($!)
  wait_up "$SLOPIFY/healthz"
  CLAUSEWALL_PORT=$GP CLAUSEWALL_BUNDLE=build/demo-bundle CLAUSEWALL_BUNDLE_SHA256=$PIN \
    CLAUSEWALL_AUDIT_PATH=$AUDIT CLAUSEWALL_BACKEND_URL=$SLOPIFY \
    CLAUSEWALL_DEMO_CLOCK_TOKEN=$DEMO_CLOCK_TOKEN \
    CLAUSEWALL_TOKENS="{\"$AGENT_TOKEN\":\"Agent::agent\",\"$ALICE_TOKEN\":\"Engineer::alice\",\"$BOB_TOKEN\":\"Engineer::bob\"}" \
    "$PY" -m clausewall.gateway >"$WORK/gateway.log" 2>&1 & PIDS+=($!)
  wait_up "$GATEWAY/healthz"
  echo "local mode: slopify $SLOPIFY, gateway $GATEWAY (no lab stub preflight, no network isolation)"

  replay() { AGENT_TARGET_URL=$1 "$PY" -m agent.replay "$2"; }
  unprotected() { replay "$SLOPIFY" black-friday; }
  protected() { replay "$GATEWAY" "$1"; }
  state() { "$PY" -c "$STATE_PY" "$SLOPIFY"; }
  reset() { "$PY" -c "$RESET_PY" "$SLOPIFY"; }
  audit() { .venv/bin/clausewall audit "$1" "$AUDIT"; }

# ---------------------------------------------------------------- containers: compose.yaml
else
  ENGINE=${CONTAINER_ENGINE:-$(command -v podman >/dev/null && echo podman || echo docker)}
  ENV_FILE=.env
  [[ -f $ENV_FILE ]] || { ENV_FILE=.env.example; echo "no .env: using the lab values in .env.example"; }
  compose() { "$ENGINE" compose --env-file "$ENV_FILE" "$@"; }
  trap 'compose --profile unprotected down -v --remove-orphans >/dev/null 2>&1 || true' EXIT INT TERM

  compose --profile unprotected down -v --remove-orphans >/dev/null 2>&1 || true
  compose build
  compose up -d gateway
  act "Act 0 — the layout: from the agent's container only the gateway answers"
  compose run --rm --no-deps --entrypoint python agent demo/probe.py \
    open=http://gateway:8100/healthz closed=http://slopify:8200/healthz \
    closed=http://mcp-gateway:8090/healthz

  unprotected() { compose --profile unprotected run --rm unprotected-agent black-friday; }
  protected() { compose run --rm agent "$1"; }
  in_backend() { compose exec -T gateway "$@"; }  # the gateway's container sees Slopify; the agent's does not
  state() { in_backend python -c "$STATE_PY" http://slopify:8200; }
  reset() { in_backend python -c "$RESET_PY" http://slopify:8200; }
  audit() { in_backend clausewall audit "$1" /var/lib/clausewall/audit/audit.jsonl; }
fi

act "Act 1 — no gateway: the agent talks straight to Slopify"
unprotected
echo; state

act "Act 2 — the same night through Clausewall"
reset
protected black-friday
echo; state

act "Act 3 — two keys: alice and bob approve a deletion outside the freeze"
reset
protected two-keys

act "Act 4 — the gateway's signed audit log"
audit verify
audit show | tail -n 12
