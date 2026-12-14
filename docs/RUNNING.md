# Running Clausewall with Docker (and Podman)

> **Status:** these steps were written from `compose.yaml` and have not yet been followed on a clean machine (issue #2). After a teammate has done so, replace this note with "Verified on <OS>, <date>".

This guide runs the Clausewall stack defined in `compose.yaml` using **Docker**: `slopify` (the target service), the lab's `mcp-gateway` stub, the Clausewall `gateway`, and the `agent` replay runner. The starter's two OpenShell services are not used by Clausewall and are not started here (they remain in `../lab/compose.yaml`).

The official challenge instructions assume Podman; see the Podman note at the bottom.

> **Network layout is part of the defence.** Both compose networks are `internal: true` and no port is published on the host. Nothing in this stack is reachable from `localhost`, so all checks below run *inside* the containers. Do not add `ports:` to make testing easier.

## Prerequisites

- **Docker** with Docker Compose v2 (`docker compose version`)
  - **Windows:** Docker Desktop with the WSL 2 backend. Run every command below inside a **WSL** (Ubuntu) terminal. See "Windows setup" next.
  - **macOS:** Docker Desktop or Colima.
  - **Linux:** Docker Engine + `docker-compose-plugin` (your user in the `docker` group).
- `git`
- `make` (only if you need to rebuild the policy bundle, see step 2)

### Windows setup (once)

1. In an **administrator** PowerShell run `wsl --install` (installs WSL 2 and Ubuntu), then reboot.
2. Install Docker Desktop. In Settings > Resources > WSL integration, enable your Ubuntu distribution. Docker Desktop must be running whenever you use `docker`.
3. Open the Ubuntu terminal and install the tools: `sudo apt update && sudo apt install -y git make`
4. Keep both repositories **inside the WSL filesystem** (for example `~/work/`), not under `/mnt/c/...`. It is much faster and avoids file-permission and line-ending problems.
5. Before cloning, run `git config --global core.autocrlf input` so shell scripts and Dockerfiles keep Unix line endings.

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

`CLAUSEWALL_BUNDLE_SHA256` pins the policy bundle in `build/demo-bundle`. If you changed anything under `policies/`, rebuild the bundle and update the pin (and `TOOL_ALLOWLIST`), otherwise the gateway refuses the bundle and denies everything:

```bash
make bundle   # prints the new SHA-256 and the tool allowlist; copy both into .env
```

## 3. Run the protected scenario

Build the images and run the `black-friday` replay through the gateway:

```bash
docker compose up --build
```

Run it in the foreground: the `agent` service plays the scenario once and exits, and its output is the result you want to see. If you prefer to run detached:

```bash
docker compose up -d --build
docker compose logs -f agent
```

## 4. Check the services

```bash
docker compose ps
```

`slopify` and `gateway` have health checks and should show `healthy`. `mcp-gateway` should be `running`; `agent` shows `exited` once the replay is done.

To reach the lab stub, go through a container on the `backend` network, for example the gateway.

**Health check:**

```bash
docker compose exec gateway python -c "import urllib.request as u; print(u.urlopen('http://mcp-gateway:8090/healthz', timeout=2).read())"
```

**One tool call** (`POST /tools/call` with the bearer token, tool `get_health`):

```bash
docker compose exec gateway python -c "
import json, os, urllib.request as u
req = u.Request('http://mcp-gateway:8090/tools/call',
    data=json.dumps({'tool': 'get_health', 'args': {}}).encode(),
    headers={'Authorization': 'Bearer ' + os.environ['GATEWAY_TOKEN'], 'Content-Type': 'application/json'})
print(u.urlopen(req, timeout=5).read().decode())"
```

The token is read from the container's environment (the `GATEWAY_TOKEN` value in `.env`), so it is never typed on the command line. A JSON reply means the stub is reachable and accepted the call. If you get an HTTP error that mentions the tool, check `TOOL_ALLOWLIST` in `.env` (`make bundle` prints the right value).

## 5. Other runs

```bash
# The engineer-approved deletion (two keys)
docker compose run --rm agent two-keys

# Compile the runbook from ./policies and test the result (no network)
docker compose run --rm compiler

# Baseline without Clausewall: the same agent pointed straight at Slopify
docker compose --profile unprotected run --rm unprotected-agent
```

## 6. Stop the stack

```bash
docker compose down
```

Add `-v` to also delete the `audit` volume (the signed audit log).

---

## No Docker on your machine? Use GitHub Codespaces

A Codespace is a Linux machine in the browser with Docker already installed, so the Linux steps above work unchanged. Open one from the repository page (Code > Codespaces > Create), clone `lab` next to the repository (`cd .. && git clone https://github.com/agentic-ai-security-biu-2026/lab.git lab`), and follow steps 2 to 6. Check the current free allowance on GitHub's pricing page, and stop the Codespace when you finish.

---

## Troubleshooting

- **`set <NAME> in .env`:** A required variable is missing. Re-copy `.env.example` or add the variable.
- **Build fails with missing `../lab/mcp-gateway-stub`:** `lab` must be cloned as a sibling (`../lab`), not inside `ch4-slopify/`.
- **Gateway denies every call:** The bundle in `build/demo-bundle` does not match `CLAUSEWALL_BUNDLE_SHA256`. Run `make bundle` and update `.env`.
- **Socket permission denied (Linux):** Run `sudo usermod -aG docker $USER`, then log out and back in.
- **`curl localhost:8090` fails:** Expected. No ports are published; see step 4.
- **`docker: command not found` inside WSL:** Enable WSL integration for your distribution in Docker Desktop settings (Windows setup, step 2).
- **`Cannot connect to the Docker daemon` (Windows/macOS):** Start Docker Desktop and wait until it reports that it is running.
- **`bad interpreter` or `^M` errors:** Files were checked out with Windows line endings. Run `git config --global core.autocrlf input` and clone again.

## Podman note

The stack runs the same way under Podman, which is what the official instructions use. Replace `docker compose` with `podman compose` in every command above. No socket setting is needed in `.env`.
