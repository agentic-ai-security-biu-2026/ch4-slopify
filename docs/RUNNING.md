# Running Clausewall with Docker (and Podman)

This guide covers running the organizers' `lab` environment (`openshell-gateway` and `mcp-gateway`) alongside Clausewall using **Docker**. (The official challenge instructions assume Podman; see the Podman note at the bottom.)

## Prerequisites

- **Docker** with Docker Compose v2 (`docker compose version`)
  - **Windows:** Docker Desktop with WSL 2 backend enabled. Run the commands below inside **WSL** or **Git Bash** (PowerShell `curl` aliases to `Invoke-WebRequest` and behaves differently).
  - **macOS:** Docker Desktop or Colima.
  - **Linux:** Docker Engine + `docker-compose-plugin` (ensure your user is in the `docker` group).
- `git` and `curl`

## 1. Clone the `lab` repository as a sibling

`compose.yaml` builds the lab's `mcp-gateway` stub from `../lab/mcp-gateway-stub`, so `lab` must sit **next to** `ch4-slopify` in the same parent directory:

```text
parent-dir/
├── ch4-slopify/
└── lab/
```

From `parent-dir/`:

```bash
git clone <LAB_REPO_URL> lab
cd ch4-slopify
```

## 2. Create `.env` for Docker

Copy the example environment file:

```bash
cp .env.example .env
```

Open `.env` and set `DOCKER_SOCKET` to the Docker socket path (replacing the Podman socket):

```env
DOCKER_SOCKET=/var/run/docker.sock
```

> **Note:** `compose.yaml` will refuse to start if any required variable in `.env` is missing. Keep the rest of the placeholder values from `.env.example`.

## 3. Start the containers

Build and start the stack in the background:

```bash
docker compose up -d --build
```

Verify the containers are running:

```bash
docker compose ps
```

## 4. Verify `mcp-gateway` is healthy

Check the `/healthz` endpoint on `127.0.0.1:8090`:

```bash
curl -sf [http://127.0.0.1:8090/healthz](http://127.0.0.1:8090/healthz)
```

Expected output: `ok` (or a 200 OK health payload).

## 5. Test a tool call against the stub

Send a test `POST /tools/call` request using the lab bearer token:

```bash
curl -s -X POST [http://127.0.0.1:8090/tools/call](http://127.0.0.1:8090/tools/call) \
  -H "Authorization: Bearer lab-gateway-token" \
  -H "Content-Type: application/json" \
  -d '{"tool":"get_health","args":{}}'
```

## 6. Stopping the stack

```bash
docker compose down
```

---

## Platform notes & troubleshooting

- **Windows (PowerShell):** If you use PowerShell instead of WSL/Git Bash, replace `curl` with `curl.exe` and escape double quotes in the JSON body (or use `--%`). Using Git Bash or WSL avoids quoting issues completely.
- **Port `8090` already in use:** Stop any local process listening on `127.0.0.1:8090` before running `docker compose up`.
- **Socket permission denied (Linux):** Run `sudo usermod -aG docker $USER` and restart your shell, or prefix with `sudo`. - **Build fails with missing `../lab/mcp-gateway-stub`:** Double-check that `lab` is cloned as a sibling directory (`../lab`), not inside `ch4-slopify/`.  ## Podman note  If you use **Podman** instead of Docker:  1. Keep the Podman socket path in `.env` (for example, `DOCKER_SOCKET=/run/user/$(id -u)/podman/podman.sock` on rootless Linux, and make sure `systemctl --user enable --now podman.socket` is active).
2. Replace `docker compose` with `podman compose` in the commands above.
