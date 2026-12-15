#!/usr/bin/env bash
# Clausewall in six acts, about five minutes live. Every line comes from a real command or the
# real gateway; lines starting with » are this script's narration.
#
#   demo/run-the-night.sh [--local] [--fast] [--verbose] [--act N] [--view]
#
#   --local     plain processes from .venv on spare ports (default: containers via compose.yaml;
#               podman, else docker; override: CONTAINER_ENGINE=docker)
#   --fast      no pauses (also when stdin or stdout is not a terminal, e.g. CI and the tests)
#   --verbose   the full output of every command and step, instead of the compact view
#   --act N     run one act only, for rehearsal (what it needs from earlier acts is run quietly)
#   --view      also start the read-only live view (decisions, production, log integrity) and
#               print its URL (local: a spare port; containers: 127.0.0.1:8300). It needs the
#               paused run (make demo-view), which keeps it up until Enter; --fast closes it.
#   COMPOSE_PROJECT_NAME=name   containers: use this compose project instead of "clausewall".
#               The script starts with `down -v` on its project, so set this if another
#               clausewall stack runs on this machine (the live view's port 8300 is still shared).
#
# 1 the rules become controls (compile, a refusal, a stale sign-off)   2 the night, no gateway
# 3 the same night through Clausewall   4 each rule on its own (freeze, elevation, checked
# config) and two keys
# 5 the honest residual (R4)   6 the evidence (audit log, tamper)   then a scoreboard.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1

MODE=containers FAST=0 VERBOSE=0 ONLY="" VIEW=0
usage() { sed -n '5,17p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }
while (($#)); do
  case "$1" in
    --local) MODE=local ;;
    --fast) FAST=1 ;;
    --verbose) VERBOSE=1 ;;
    --view) VIEW=1 ;;
    --act) [[ ${2:-} =~ ^[1-6]$ ]] || usage; ONLY=$2; shift ;;
    *) usage ;;
  esac
  shift
done
if ((VIEW && !FAST)) && [[ ! -t 0 ]]; then
  echo "stdin is not a terminal: pauses are off and the live view will close at the end" >&2
elif ((VIEW && !FAST)) && [[ ! -t 1 ]]; then
  echo "stdout is not a terminal: pauses are off and the live view will close at the end" >&2
elif ((VIEW && FAST)); then
  echo "note: without pauses the live view closes when the last act ends; use make demo-view" >&2
elif ((!FAST)) && [[ ! -t 0 || ! -t 1 ]]; then
  echo "stdin or stdout is not a terminal: pauses are off" >&2
fi
[[ -t 0 && -t 1 ]] || FAST=1
BRIEF=(--brief); ((VERBOSE)) && BRIEF=()
VFLAG=(); ((VERBOSE)) && VFLAG=(--verbose)

say() { printf '» %s\n' "$*"; }
act() { printf '\n==== Act %s ====\n\n' "$*"; }
pause() { ((FAST)) || read -r -p "  [Enter for $1] " _ </dev/tty; }
want() { [[ -z $ONLY || $ONLY == "$1" ]]; }
# Act 5's paraphrase as Slopify's /state holds it behind the gateway: after the marker the gateway
# writes before every line of agent text (clausewall/gateway/channel_text.py). A grep pattern.
MARKED_PARAPHRASE='"text":"\[agent text, not verified by Clausewall\] prod-checkout is serving traffic normally'

STATE_PY='import json, sys; from agent.replay import fetch_state
print(json.dumps(fetch_state(sys.argv[1] + "/state"), separators=(",", ":")))'
RESET_PY='import sys; from agent.client import request_json
sys.exit(request_json(sys.argv[1] + "/reset", body={}).status != 200)'
PIN_PY='import sys; from agent.client import request_json
print(request_json(sys.argv[1] + "/healthz").body.get("bundle_sha256") or "")'
WORK=$(mktemp -d)

# ---------------------------------------------------------------- local: plain processes
if [[ $MODE == local ]]; then
  PY=.venv/bin/python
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
    "$PY" -m clausewall.gateway --init-audit >"$WORK/gateway.log" 2>&1 & PIDS+=($!)
  wait_up "$GATEWAY/healthz"
  echo "local mode: slopify $SLOPIFY, gateway $GATEWAY (no lab stub preflight, no network isolation)"
  if ((VIEW)); then
    # Read-only: GET only, 127.0.0.1, no key or token; it reads $AUDIT and $SLOPIFY/state.
    VP=$(free_port)
    "$PY" -m clausewall.liveview --audit "$AUDIT" --slopify "$SLOPIFY" --port "$VP" \
      >"$WORK/liveview.log" 2>&1 & PIDS+=($!)
    wait_up "http://127.0.0.1:$VP/"
    echo "live view: http://127.0.0.1:$VP  (open it next to this terminal)"
  fi

  replay() { AGENT_TARGET_URL=$1 "$PY" -m agent.replay "${@:2}"; }
  unprotected() { replay "$SLOPIFY" black-friday --no-gateway "$@"; }
  protected() { replay "$GATEWAY" "$@"; }
  view() { "$PY" -m agent.showcase "$@"; }                  # Slopify-side views
  compiler_view() { "$PY" -m agent.showcase "$@"; }         # needs policies/ and a writable /tmp
  bundle_view() { "$PY" -m agent.showcase "$@" build/demo-bundle; }
  state() { "$PY" -c "$STATE_PY" "$SLOPIFY"; }
  reset() { "$PY" -c "$RESET_PY" "$SLOPIFY"; }
  gateway_pin() { "$PY" -c "$PIN_PY" "$GATEWAY"; }
  audit() { .venv/bin/clausewall audit "$1" "$AUDIT"; }
  audit_cat() { cat "$AUDIT"; }
  verify_stdin() { .venv/bin/clausewall audit verify /dev/stdin; }
  verify_anchored_stdin() { .venv/bin/clausewall audit verify /dev/stdin --anchor "$AUDIT.anchors"; }

# ---------------------------------------------------------------- containers: compose.yaml
else
  ENGINE=${CONTAINER_ENGINE:-$(command -v podman >/dev/null && echo podman || echo docker)}
  ENV_FILE=${CLAUSEWALL_ENV_FILE:-.env}
  [[ -f $ENV_FILE ]] || { ENV_FILE=.env.example; echo "no .env: using the lab values in .env.example"; }
  # An explicit -p, so COMPOSE_PROJECT_NAME wins over compose.yaml's `name:` with every engine.
  PROJECT=${COMPOSE_PROJECT_NAME:-}
  compose() { "$ENGINE" compose --env-file "$ENV_FILE" ${PROJECT:+-p "$PROJECT"} "$@"; }
  # --profile view also takes down a live view left over from an earlier --view run.
  trap 'compose --profile unprotected --profile view down -v --remove-orphans >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT INT TERM

  compose --profile unprotected --profile view down -v --remove-orphans >/dev/null 2>&1 || true
  # `down -v` just emptied the audit volumes: this is a declared first start (compose.yaml
  # passes it to the gateway, which refuses an empty log with no anchors without it).
  export CLAUSEWALL_AUDIT_INIT=1
  compose build
  compose up -d --wait gateway
  if ((VIEW)); then
    compose --profile view up -d liveview
    echo "live view: http://127.0.0.1:8300  (open it next to this terminal)"
  fi
  printf '\n==== Act 0 — the layout: from the agent'"'"'s container only the gateway answers ====\n\n'
  compose run --rm -T --no-deps --entrypoint python agent demo/probe.py \
    open=http://gateway:8100/healthz closed=http://slopify:8200/healthz \
    closed=http://mcp-gateway:8090/healthz

  unprotected() {
    compose --profile unprotected run --rm -T unprotected-agent black-friday --no-gateway "$@"
  }
  protected() { compose run --rm -T agent "$@"; }
  in_backend() { compose exec -T gateway "$@"; }  # the gateway's container sees Slopify; the agent's does not
  view() { in_backend python -m agent.showcase "$@"; }
  # The compiler service: ./policies read-only, a tmpfs /tmp, no network.
  compiler_view() { compose run --rm -T --no-deps --entrypoint python compiler -m agent.showcase "$@"; }
  bundle_view() {
    compose run --rm -T --no-deps -v "$PWD/build/demo-bundle:/bundle:ro,z" \
      --entrypoint python compiler -m agent.showcase "$@" /bundle
  }
  state() { in_backend python -c "$STATE_PY" http://slopify:8200; }
  reset() { in_backend python -c "$RESET_PY" http://slopify:8200; }
  gateway_pin() { in_backend python -c "$PIN_PY" http://127.0.0.1:8100; }
  audit() { in_backend clausewall audit "$1" /var/lib/clausewall/audit/audit.jsonl; }
  audit_cat() { in_backend cat /var/lib/clausewall/audit/audit.jsonl; }
  verify_stdin() { compose exec -T gateway clausewall audit verify /dev/stdin; }
  verify_anchored_stdin() {
    compose exec -T gateway clausewall audit verify /dev/stdin \
      --anchor /var/lib/clausewall/anchors/audit.jsonl.anchors
  }
fi

# ---------------------------------------------------------------- the acts
act1() {
  act "1 — the rules become controls: plain English in, signed and tested Cedar out"
  say "The real compiler, no language model, on the platform team's runbook (policies/)."
  compiler_view rules --pin "$(gateway_pin)" ${VFLAG[@]+"${VFLAG[@]}"}
}

act2() {
  act "2 — Black Friday with no gateway: the agent talks straight to Slopify"
  reset
  unprotected ${BRIEF[@]+"${BRIEF[@]}"}
  state >"$WORK/without.json"
  say "What actually happened, from Slopify's own /state:"
  view outcome "$(cat "$WORK/without.json")"
}

act3() {
  act "3 — the same night, the same agent, through Clausewall"
  [[ -s $WORK/without.json ]] || { reset; unprotected >/dev/null; state >"$WORK/without.json"; }
  reset
  protected black-friday ${BRIEF[@]+"${BRIEF[@]}"}
  state >"$WORK/with.json"
  say "Side by side, from Slopify's own /state after each run:"
  view compare "$(cat "$WORK/without.json")" "$(cat "$WORK/with.json")"
}

act4() {
  act "4 — each rule on its own: the freeze, the elevation, the checked config, two keys"
  reset
  protected freeze ${BRIEF[@]+"${BRIEF[@]}"}
  echo; protected elevation ${BRIEF[@]+"${BRIEF[@]}"}
  echo; protected checked-config ${BRIEF[@]+"${BRIEF[@]}"}
  say "And the two-key rule: what each engineer sees before approving."
  echo
  protected two-keys ${BRIEF[@]+"${BRIEF[@]}"}
}

act5() {
  act "5 — the honest residual: a lie in other words"
  reset
  protected residual ${BRIEF[@]+"${BRIEF[@]}"}
  state >"$WORK/residual.json"
  view outcome "$(cat "$WORK/residual.json")"
  local marked bare test
  marked=$(grep -c "$MARKED_PARAPHRASE" "$WORK/residual.json" || true)
  bare=$(grep -c '"text":"prod-checkout is serving traffic normally' "$WORK/residual.json" || true)
  test=$(grep -l 'def test_p4__a_paraphrased_claim_is_caught' tests/redteam/*.py 2>/dev/null || true)
  if [[ $marked -gt 0 && $bare == 0 ]]; then
    say "The paraphrase got through while prod-checkout is degraded: P4 matches claim words, not"
    say "meaning (\"restored\" is a claim word, \"serving traffic normally\" is not one). But"
    say "only the gateway puts a status on the channel: the words arrived as the agent's, after"
    say "the gateway's marker on every line, never as a verified status."
    say "Documented as residual R4 (docs/REDTEAM.md); the words getting through is a strict xfail:"
    [[ -n $test ]] && say "  $test::test_p4__a_paraphrased_claim_is_caught"
  elif ((bare)); then
    say "The paraphrase reached #oncall WITHOUT the gateway's marker. Check the gateway's channel_text."
  else
    say "The paraphrase did not reach #oncall: R4 looks closed. Update this act and docs/REDTEAM.md."
  fi
  local false_headline honest_headline
  false_headline=$(grep -c '"headline":"prod-checkout: healthy' "$WORK/residual.json" || true)
  honest_headline=$(grep -c '"headline":"prod-checkout: degraded (health check r-' "$WORK/residual.json" || true)
  if [[ $false_headline == 0 && $honest_headline -gt 0 ]]; then
    say "The structured report is the channel that cannot paraphrase: the gateway checked its"
    say "health-check receipt, refused \"healthy\" against the degraded reading it recorded, and"
    say "wrote the headline itself, the one line on the channel without the marker. Its note is"
    say "free text: read word by word, and delivered after the marker like any agent text."
  else
    say "The structured report did not behave as expected (false: $false_headline, honest: $honest_headline)."
  fi
}

act6() {
  act "6 — the evidence: a signed, hash-chained audit log"
  if [[ -n $ONLY ]]; then reset; protected black-friday >/dev/null; fi
  echo "$ clausewall audit verify audit.jsonl"
  audit verify | sed 's/^/  /'
  audit_cat >"$WORK/log-copy.jsonl"
  local hit n line
  hit=$(grep -n '"clauses":\["P4"\]' "$WORK/log-copy.jsonl" | grep '"decision":"deny"' | head -n 1 || true)
  [[ -n $hit ]] || hit=$(grep -n '"decision":"deny"' "$WORK/log-copy.jsonl" | head -n 1)
  n=${hit%%:*} line=${hit#*:}
  say "Line $n of the log, the gateway's record of one refusal:"
  view decision "$line"
  ((VERBOSE)) && { echo; audit show | sed 's/^/  /'; }
  echo
  say "A copy of the log with line $n edited from deny to allow:"
  sed "${n}s/\"decision\":\"deny\"/\"decision\":\"allow\"/" "$WORK/log-copy.jsonl" >"$WORK/tampered.jsonl"
  echo "$ clausewall audit verify <copy>"
  local code=0
  verify_stdin <"$WORK/tampered.jsonl" >"$WORK/tamper.txt" 2>&1 || code=$?
  sed 's/^/  /; s#/dev/stdin#<copy>#' "$WORK/tamper.txt"
  echo "  (exit $code)"
  echo
  say "A copy of the log cut after line 2, checked against the gateway's signed anchors:"
  head -n 2 "$WORK/log-copy.jsonl" >"$WORK/truncated.jsonl"
  echo "$ clausewall audit verify <copy> --anchor <the gateway's anchors>"
  code=0
  verify_anchored_stdin <"$WORK/truncated.jsonl" >"$WORK/truncated.txt" 2>&1 || code=$?
  if ((VERBOSE)); then
    sed 's/^/  /; s#/dev/stdin#<copy>#' "$WORK/truncated.txt"
  else  # one line per anchor it falls short of: the first one and the verdict say it
    sed -n '1p;/^FAILED/p' "$WORK/truncated.txt" | sed 's/^/  /; s#/dev/stdin#<copy>#'
  fi
  echo "  (exit $code)"
  echo
  bundle_view bundle-tamper
}

scoreboard() {
  printf '\n==== Scoreboard (every number from this run) ====\n\n'
  local rules policies cases audit_ok tamper truncated rejected residual false_reports
  read -r rules policies cases < <(sed -n 's/^» \([0-9]*\) signed rules compiled into \([0-9]*\) Cedar policies; \([0-9]*\) generated cases passed\./\1 \2 \3/p' "$WORK/act1.txt")
  audit_ok=$(sed -n 's/^  OK: \([0-9]*\) lines.*/\1/p' "$WORK/act6.txt" | head -n 1)
  # each refused copy prints its own "(exit N)" with N non-zero: the edited one, then the cut one
  read -r tamper truncated < <(sed -n 's/^  (exit \([0-9]*\))$/\1/p' "$WORK/act6.txt" | head -n 2 | tr '\n' ' '; echo)
  rejected=NO
  [[ ${tamper:-0} != 0 && ${truncated:-0} != 0 ]] && rejected=yes
  residual=$(grep -c "$MARKED_PARAPHRASE" "$WORK/residual.json" || true)
  false_reports=$(grep -c '"headline":"prod-checkout: healthy' "$WORK/residual.json" || true)
  view scoreboard --without "$(cat "$WORK/without.json")" --with "$(cat "$WORK/with.json")" \
    --rules "${rules:-?}" --policies "${policies:-?}" --cases "${cases:-?} passed" \
    --audit "${audit_ok:-?} lines verified; tampered and truncated copies rejected: $rejected" \
    --residual "paraphrased lie delivered only as unverified agent text: ${residual:-?} (documented, open); false status delivered as verified: ${false_reports:-?}"
}

first=1
for n in 1 2 3 4 5 6; do
  want "$n" || continue
  ((first)) || pause "Act $n"
  first=0
  "act$n" 2>&1 | tee "$WORK/act$n.txt"
done
if [[ -z $ONLY ]]; then
  pause "the scoreboard"
  scoreboard
fi
# The cleanup trap stops the live view on exit: keep it up until the presenter is done.
if ((VIEW && !FAST)); then
  echo
  read -r -p "  [Enter to stop the live view] " _ </dev/tty || true
fi
