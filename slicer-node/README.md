# Print-Web Remote OrcaSlicer Node

Standalone HTTP service wrapping headless **OrcaSlicer** so **Print-Web** can offload CPU-intensive 3D slicing across dedicated Docker hosts, VMs, or Kubernetes pods.

---

## Features

- **Isolated Slicing API** (`POST /api/v1/slice`): accepts a `.3mf` or `.stl` model plus optional machine, process, and ordered filament JSON profiles and streams back raw G-code bytes.
- **Fail-Closed Bearer Authentication**: refuses to start unless `SLICER_NODE_API_TOKEN` is set, self-registration enrollment is configured, or `SLICER_NODE_ALLOW_UNAUTHENTICATED=true` is explicitly provided. Uses constant-time `hmac.compare_digest` verification.
- **Auto-Registration & Heartbeat**: optionally registers with a Print-Web coordinator using a one-time or shared enrollment token, auto-generates and persists a `pwsn_...` node token, and sends periodic health/load heartbeats.
- **mDNS (`.local`) Support**: ships with `libnss-mdns` wired to `/run/avahi-daemon` so `.local` hostnames (such as `http://print-web.local` and `http://pi-slice.local:8090`) resolve live inside containers without static IPs.
- **Concurrency & Upload Guards**: enforces `SLICER_NODE_MAX_CONCURRENCY` (`503 NODE_BUSY`), bounded streaming upload size (`413 FILE_TOO_LARGE`), and per-job subprocess timeouts (`504 SLICE_TIMEOUT`).
- **Mock Mode**: set `SLICER_NODE_MODE=mock` for integration testing and CI without an OrcaSlicer binary.

---

## Quick Start (Automated Installer)

Run the interactive installer on Debian, Ubuntu, Raspberry Pi OS, or Fedora/RHEL to auto-detect host RAM/CPU, review recommended container sizing (or configure total RAM, container count, and RAM per container manually), and set up enrollment or static token authentication:

```bash
curl -fsSL https://raw.githubusercontent.com/yashTheBabyDragon/Print-Web/main/slicer-node/install.sh | sudo bash
```

Useful flags:
- `--yes` (`-y`): Accept recommended sizing non-interactively
- `--dir <path>`: Custom install directory (default `/opt/print-web-slicer`)
- `--dry-run`: Generate `.env` and `docker-compose.yml` without requiring root or Docker

---

## Quick Start (Manual Docker Compose)

### Option A: Static Bearer Token

```bash
cd slicer-node
SLICER_NODE_API_TOKEN="$(openssl rand -hex 32)" \
SLICER_NODE_NAME="slice-worker-01" \
docker compose up -d
```

Then add `http://<host-ip>:8090` and the same token in the Print-Web Admin **Slicer Nodes** panel.

### Option B: Self-Registration Enrollment

Generate an enrollment token in Print-Web Admin, then start the worker:

```bash
cd slicer-node
SLICER_NODE_NAME="slice-worker-01" \
PRINT_WEB_SERVER_URL="https://printweb.example.com" \
SLICER_NODE_ENROLLMENT_TOKEN="<enrollment-token>" \
SLICER_NODE_ADVERTISE_URL="http://10.0.1.50:8090" \
docker compose up -d
```

The node auto-generates a `pwsn_...` API token (persisted at `/var/lib/slicer-node/api_token`), registers via `POST /api/slicer-nodes/register`, and sends periodic heartbeats to `POST /api/slicer-nodes/{node_id}/heartbeat`.

---

## Building the Container Image

Build from the **repository root** (required so `backend/scripts/install_orcaslicer.py` and license files are in the Docker build context):

```bash
docker build -f slicer-node/Dockerfile -t print-web-slicer-node:latest .
```

To skip downloading OrcaSlicer (e.g. for mock-mode testing):

```bash
docker build --build-arg INSTALL_ORCASLICER=false -f slicer-node/Dockerfile -t print-web-slicer-node:mock .
```

---

## Kubernetes Deployment

Update the Secret values in [`k8s/deployment.yaml`](k8s/deployment.yaml) and apply:

```bash
kubectl apply -f slicer-node/k8s/deployment.yaml
```

The manifest deploys 2 non-root replicas with `/tmp` backed by `emptyDir` (`1Gi`), liveness/readiness probes on `/health`, `ALL` Linux capabilities dropped, and a `ClusterIP` Service on port `8090`.

---

## Local Development & Testing

```bash
cd slicer-node
pip install -e ".[dev]"
SLICER_NODE_MODE=mock SLICER_NODE_ALLOW_UNAUTHENTICATED=true uvicorn app.main:app --port 8090
```

Run the unit test suite:

```bash
cd slicer-node
pytest -v
```

---

## Configuration Reference

| Variable | Default | Description |
| --- | --- | --- |
| `SLICER_NODE_NAME` | Hostname | Human-readable node identifier returned in headers and status |
| `SLICER_NODE_API_TOKEN` | `""` | Static Bearer token protecting `/api/v1/*` |
| `SLICER_NODE_ALLOW_UNAUTHENTICATED` | `false` | Allow unauthenticated startup when no token or enrollment is set (dev only) |
| `SLICER_NODE_MODE` | `orcaslicer` | `orcaslicer` or `mock` |
| `SLICER_NODE_REQUIRE_ORCA` | `true` (in `orcaslicer` mode) | Return `503` on `/health` when OrcaSlicer probe fails |
| `ORCA_CLI_PATH` | `/usr/local/bin/orca-slicer-headless` | Path to OrcaSlicer CLI binary (auto-detected if default path is absent) |
| `SLICER_NODE_MAX_CONCURRENCY` | `2` | Max parallel slice jobs (`1..16`) |
| `SLICER_NODE_DEFAULT_TIMEOUT` | `180` | Default slice subprocess timeout in seconds (`10..600`) |
| `SLICER_NODE_MAX_UPLOAD_MB` | `200` | Max request upload size in MiB (`1..1024`) |
| `SLICER_NODE_PORT` | `8090` | Listening HTTP port |
| `PRINT_WEB_SERVER_URL` | `""` | Print-Web server base URL for self-registration |
| `SLICER_NODE_ENROLLMENT_TOKEN` | `""` | Enrollment token for `POST /api/slicer-nodes/register` |
| `SLICER_NODE_ADVERTISE_URL` | `""` | Reachable URL of this node advertised to Print-Web |
| `SLICER_NODE_PRIORITY` | `100` | Scheduling priority (`1..10000`) |
| `SLICER_NODE_HEARTBEAT_SECONDS` | `30` | Heartbeat interval in seconds (`5..300`) |
| `SLICER_NODE_TOKEN_FILE` | `None` | Optional writable path to persist auto-generated `pwsn_...` token |

---

## API Contract

- `GET /health` (unauthenticated): returns `200` (or `503` when `require_orca=true` and `orca_ready=false`) with node readiness, mode, concurrency, and uptime.
- `GET /api/v1/status` (Bearer token): returns detailed node metrics (`total_slices_completed`, `total_slices_failed`, `cpu_count`, `platform`, `orca_cli_path`).
- `POST /api/v1/slice` (Bearer token, `multipart/form-data`):
  - Form parts: `model` (required `.3mf`/`.stl`), `machine_profile` (optional `.json`), `process_profile` (optional `.json`), `filament_profiles` (optional repeated `.json`), `timeout_seconds` (optional int `10..600`).
  - Response `200`: raw G-code bytes (`application/octet-stream`) with headers `X-Slice-Duration-Ms`, `X-Slicer-Node-Name`, `X-Orca-Version`, `X-Gcode-Filename`.
  - Structured errors: `{"detail": {"code": "<CODE>", "message": "..."}}` (`401 UNAUTHORIZED`, `413 FILE_TOO_LARGE`, `422 INVALID_INPUT`, `500 SLICE_FAILED`, `503 NODE_BUSY` / `ORCA_UNAVAILABLE`, `504 SLICE_TIMEOUT`).
