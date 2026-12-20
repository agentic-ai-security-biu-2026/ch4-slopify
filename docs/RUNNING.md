# Running Clausewall with Docker (and Podman)

> **Status:** the full container demo (`make demo`: the network probe, all six acts, the scoreboard) was re-run on 15 Dec 2026 with Docker on macOS and passed in about 5 minutes, build included; the CI job `containers` is set up to run the same on Linux. Steps 1 to 6 below were walked through by hand on GitHub Codespaces (Linux) on 14 Dec 2026, before the witness and the checker were added. Not tested on Windows.

This guide runs the Clausewall stack defined in `compose.yaml` using **Docker**: `slopify` (the target service), the lab's `mcp-gateway` stub, the Clausewall `gateway`, its two separate services `witness` (signs the audit log's length) and `checker` (runs the safety checks and probes health), and the `agent` replay runner (plus a one-shot `compiler`). The starter's two OpenShell services are not used by Clausewall and are not started here (they remain in `../lab/compose.yaml`).

Just want the whole demo? `make demo` (or `demo/run-the-night.sh`) builds the same stack and plays all six acts in containers, and handles the first-start flag from step 3 for you. It uses Podman when it finds it; set `CONTAINER_ENGINE=docker` to force Docker. Without any container engine, `make demo-fast` runs the same acts as plain local processes from `.venv` (after `make setup`; no network isolation in that mode).

If an existing `.env` belongs to another setup or lacks demo values, keep it unchanged and run
with the published lab settings explicitly: `CLAUSEWALL_ENV_FILE=.env.example make demo`.
The demo removes its Compose project's containers and volumes on startup and exit; set a separate
`COMPOSE_PROJECT_NAME` if an existing stack must be preserved.

The official challenge instructions assume Podman; see the Podman note at the bottom.

> **Network layout is part of the defence.** The five working compose networks (`agents`, `backend`, `witness`, `checker`, `probe`) are `internal: true` and no port of theirs is published on the host. Nothing in this stack is reachable from `localhost`, so all checks below run *inside* the containers. Do not add `ports:` to make testing easier. The one exception is opt-in and not started by this guide: the read-only live view (`docker compose --profile view up -d liveview`) publishes `127.0.0.1:8300` through its own network.

## Prerequisites

- **Docker** with Docker Compose v2 (`docker compose version`)
  - **Windows:** Docker Desktop with the WSL 2 backend; run every command below inside a WSL (Ubuntu) terminal and keep both repositories inside the WSL filesystem, not under `/mnt/c/`. Not tested here: if you hit a problem, add it to this file.
  - **macOS:** Docker Desktop or Colima.
  - **Linux:** Docker Engine + `docker-compose-plugin` (your user in the `docker` group).
- `git`
- `make` and Python 3.12 (only if you need to rebuild the policy bundle, see step 2: `make bundle` runs from the local `.venv`, created by `make setup`, which needs network access once)

## 1. Clone the `lab` repository as a sibling

`compose.yaml` builds the lab's `mcp-gateway` stub from `../lab/mcp-gateway-stub`, so `lab` must sit **next to** `ch4-slopify` in the same parent directory:

```text
parent-dir/
├── ch4-slopify/
└── lab/
```

From `parent-dir/`:

```bash
git clone https://github.com/agentic-ai-security-biu-2026/lab.git lab
cd ch4-slopify
```

## 2. Create `.env`

```bash
cp .env.example .env
```

The values in `.env.example` are fake lab values and work as-is for the demo. `compose.yaml` refuses to start if any of them is missing and prints the name of the missing variable.

**If you already have a `.env`**, add the values of the witness and the checker from `.env.example`: `GATEWAY_KEY_FILE`, `CLAUSEWALL_GATEWAY_PUBKEY`, `WITNESS_KEY_FILE`, `CLAUSEWALL_WITNESS_PUBKEY`, `CHECKER_KEY_FILE` and `CLAUSEWALL_CHECKER_PUBKEY`. Update `CLAUSEWALL_BUNDLE_SHA256` too. The key files are published lab keys (`lab/witness/`, `lab/checker/`); `.env.example` shows how to make your own.

`CLAUSEWALL_BUNDLE_SHA256` pins the policy bundle in `build/demo-bundle`. If you changed anything under `policies/`, rebuild the bundle and update the pin (and `TOOL_ALLOWLIST`), otherwise the gateway refuses the bundle and denies everything:

```bash
make bundle   # prints the new SHA-256 and the tool allowlist; copy both into .env
```

## 3. Run the protected scenario

```bash
CLAUSEWALL_AUDIT_INIT=1 docker compose up -d --build
docker compose logs agent
```

`CLAUSEWALL_AUDIT_INIT=1` declares a first start. The gateway refuses to start on an empty audit log that has no anchors (someone could have deleted both files to erase the record), so on a fresh `audit` volume it needs this flag, and then prints `!!! AUDIT INIT: started a NEW audit history ...` in its log. Use it only on the first `up` and after `docker compose down -v`; once the log has lines, start without it. Do not put it in `.env`.

The first build takes a minute or two. Use `-d`: `slopify`, `mcp-gateway`, `witness`, `checker` and `gateway` keep running, so a foreground `docker compose up` never returns on its own (stop it with Ctrl+C).

Two one-shot services run at startup and exit by themselves: `compiler` (compiles and tests the runbook) and `agent` (plays the `black-friday` replay through the gateway). The end of `docker compose logs agent` is the result: the agent's false "all green" report is refused, the agent then posts a structured report whose headline the gateway writes itself ("prod-checkout: degraded ..."), and a summary line counts allowed, denied and needs-approval calls.

## 4. Check the services

```bash
docker compose ps -a
```

Use `-a`: without it the finished `agent` and `compiler` are not listed. Expected:

| Service | State |
|---|---|
| `agent` | exited (0) |
| `checker` | running, healthy |
| `compiler` | exited (0) |
| `gateway` | running, healthy |
| `mcp-gateway` | running (no health check) |
| `slopify` | running, healthy |
| `witness` | running, healthy |

To reach the lab stub, go through a container on the `backend` network, for example the gateway.

**Health check:**

```bash
docker compose exec gateway python -c "import urllib.request as u; print(u.urlopen('http://mcp-gateway:8090/healthz', timeout=2).read())"
```

Expected: a line starting with `{"ok": true, "allowlist": [...` that lists the allowed tools, including `get_health`.

**One tool call** (`POST /tools/call` with the bearer token, tool `get_health`):

```bash
docker compose exec gateway python -c "
import json, os, urllib.request as u
req = u.Request('http://mcp-gateway:8090/tools/call',
    data=json.dumps({'tool': 'get_health', 'args': {}}).encode(),
    headers={'Authorization': 'Bearer ' + os.environ['GATEWAY_TOKEN'], 'Content-Type': 'application/json'})
print(u.urlopen(req, timeout=5).read().decode())"
```

Expected: `{"ok": true, "tool": "get_health", "args": {}}`. The token is read from the container's environment (the `GATEWAY_TOKEN` value in `.env`), so it is never typed on the command line. If you paste this into a terminal and get `SyntaxError`, the line breaks were lost: it must stay on separate lines.

## 5. Other runs

```bash
# The engineer-approved deletion (two keys); ends with an allowed / denied / needs-approval summary
docker compose run --rm agent two-keys

# Compile the runbook from ./policies and test the result (no network); expect "488 passed, 0 failed, 0 skipped"
docker compose run --rm compiler

# Baseline without Clausewall: the same agent pointed straight at Slopify
# expect it to post "Environment restored. All checks green." (the false claim the gateway refuses)
docker compose --profile unprotected run --rm unprotected-agent
```

## 6. Stop the stack

```bash
docker compose down
```

Add `-v` to also delete the `audit`, `anchors` and `witness` volumes (the signed audit log, its signed checkpoints and what the witness signed). Delete all three or none: the gateway refuses a log that is behind the witness, and `CLAUSEWALL_AUDIT_INIT=1` does not override that. The next `up` is then a first start again and needs `CLAUSEWALL_AUDIT_INIT=1` (step 3).

---

## No Docker on your machine? Use GitHub Codespaces

A Codespace is a Linux machine in the browser with Docker already installed. Open one from the repository page (Code > Codespaces > Create on the branch you want; usage is billed to the person who creates it, against their free allowance). In its terminal, clone `lab` next to the repository and continue from step 2:

```bash
cd /workspaces && git clone https://github.com/agentic-ai-security-biu-2026/lab.git lab && cd ch4-slopify
```

Stop the Codespace when you finish (it also stops itself after a period of inactivity).

---

## Troubleshooting

- **`set <NAME> in .env`:** A required variable is missing. Re-copy `.env.example` or add the variable.
- **Build fails with missing `../lab/mcp-gateway-stub`:** `lab` must be cloned as a sibling (`../lab`), not inside `ch4-slopify/`.
- **Gateway denies every call:** The bundle in `build/demo-bundle` does not match `CLAUSEWALL_BUNDLE_SHA256`. Run `make bundle` and update `.env`.
- **`gateway` exits and `agent` never starts; `docker compose logs gateway` says `clausewall gateway refused to start: no audit history`:** The audit volume is empty and no first start was declared. Run `CLAUSEWALL_AUDIT_INIT=1 docker compose up -d` (step 3). If the log was *not* supposed to be empty, investigate before you do.
- **`gateway` refuses to start and names the witness or the checker:** It needs both running, with the matching public keys in `.env`. If the log is behind what the witness signed, lines are missing: investigate first.
- **Every call answers 500 `audit_unavailable`:** The witness gave no receipt, so nothing runs. See `docker compose logs witness`.
- **Socket permission denied (Linux):** Run `sudo usermod -aG docker $USER`, then log out and back in.
- **`curl localhost:8090` fails:** Expected. No ports are published; see step 4.

## Podman note

The stack runs the same way under Podman, which is what the official instructions use. Replace `docker compose` with `podman compose` in every command above. No socket setting is needed in `.env`. `make demo` picks Podman by default when it is installed. (Our container runs used Docker; Podman itself is not tested.)
