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
