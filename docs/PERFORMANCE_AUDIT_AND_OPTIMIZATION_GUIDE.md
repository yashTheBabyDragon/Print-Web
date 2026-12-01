# GGPrint Performance Audit & Optimization Guide

- **Branch**: `perf/performance-scan`
- **Target Hosting**: Proxmox VM / LXC or Unraid x86_64 Docker Compose (`postgres:16-alpine` + FastAPI/Uvicorn + Nginx) + OrcaSlicer CLI (plus optional `k3s` Kubernetes scaling)
- **Target Workload**: 20–40 concurrent students (laptops, 4 GB Chromebooks, mobile phones), 5–20 printers, 500–2,000 students/semester (10k–60k `print_jobs`, 20k–120k `print_job_parts`)

---

## 1. Executive Summary & Multi-Core Utilization Analysis

Under a 20–40 student classroom burst and semester-scale database, GGPrint currently exhibits **7 cascading failure modes**:

1. **PostgreSQL Pool Starvation (HTTP 500s)**: Default SQLAlchemy pool (`pool_size=5, max_overflow=10` = 15 max connections) is held checked out across 180 s `sync=true` slices, 4× 180 s background slice workers, 60 s FDM Monster uploads, 30–50 parallel catalog cover-image requests, and 15 s background pollers.
2. **Single-Worker Event-Loop Freezes (3–11+ s)**: Single-worker Uvicorn runs `run_auto_orient` (`compute_stable_poses`: **39.3 s** for 82k tris; **11.3 s** event-loop freeze on upload), `_apply_arrange_to_job` (**32× redundant STL loads** on 16 clones), CSV/ZIP imports, `_draft_purge_loop`, blocking DNS (`socket.getaddrinfo`), and post-commit lazy-loads (`admin_decide_approval`) directly on the `asyncio` event loop.
3. **30-Student `bcrypt` Login Herd + School NAT Lockout**: 30 concurrent `bcrypt(rounds=12)` logins saturate vCPUs and AnyIO's 40-thread pool, pushing concurrent `/api/auth/me` from ~2 ms to **464.2 ms** even on a 16-core host (2–4+ s on 2–4 vCPU VMs). Simultaneously, Nginx's `30r/m burst=20` limit on `$binary_remote_addr` returns **HTTP 429** to students #21–40 behind shared campus NAT.
4. **3,000+ Query N+1 Amplification & `ACCESS EXCLUSIVE` Locks**: At semester scale (1,500 students / 3,000 jobs), `GET /api/admin/students` runs **3,067 SQL queries**, `GET /api/admin/classes` runs **3,073 SQL queries**, `GET /api/admin/approvals` runs **384 queries**, `GET /api/jobs/mine` runs **217 queries** (**419** when purging expired drafts), and even **`304 Not Modified` mesh responses run 14 SQL queries**. Worse, `cli.py check-health` invokes `init_db()`, taking **`ACCESS EXCLUSIVE` Postgres locks** on 5 core tables.
5. **Zero JS & API Compression in Production**: `nginx:1.27-alpine` maps `.js` to `text/javascript` (not `application/javascript`), which is omitted from `gzip_types` in `frontend/Dockerfile`, AND `gzip_proxied any;` is omitted—so **neither the Three.js/React JS bundles nor any `/api/*` JSON (which gzips 21.8×–38.3×), STL, or 30 MB G-code responses are compressed**.
6. **Chromebook & Phone 3D GPU/Memory Collapse**: G-code preview draws **20 triangles/bead** (**10M–20M triangles/frame**, 40% buried end caps, Early-Z defeated, 7 `backdrop-blur-md` overlays), spikes **300–400 MB peak / 130–140 MB steady RAM** in `parseGcode()`, lacks `webglcontextlost` recovery, keeps hidden `StudentWorkspace` WebGL buffers permanently resident in RAM, and brute-force raycasts unindexed STLs on every `pointermove` across the whole `window` (**9.45 ms/move** = **567 ms/s** at 60 Hz for 328k tris).
7. **Admin UI Keystroke & Reload Storms**: `AdminDashboard.reloadAll()` fires 11 endpoints on every minor mutation (and on mobile where the dashboard is hidden), `AdminPrintersTab` reconciles **32k–64k `<option>` DOM nodes per keystroke**, `AdminStudentsTab` reconciles **2,000 rows (~60k DOM nodes) per keystroke**, and `AddPrinterModal` / `OrcaFilamentCatalogModal` double-fetch vendor lists on every click.

### Multi-Core vs. Single-Thread Utilization

| Component | Current Utilization | Root Cause |
|---|---|---|
| **Frontend (Browser)** | **100% 1 thread** | Zero Web Workers; `STLLoader.parse`, `extractFastBoundsVertices`, `parseGcode`, `LayOnFaceOverlay` `ConvexHull`, `pointermove` raycasting, and 2,000-row React renders all run on the single UI thread. |
| **Backend API (`uvicorn`)** | **1 process / GIL-bound** | `backend/Dockerfile:113` launches 1 Uvicorn worker. All pure-Python JSON/Pydantic/ORM/XML/G-code/AST work is serialized on 1 CPU core. Multi-worker `--workers > 1` is blocked by in-process `slice_queue`, `_fdm_poller_loop`, `_draft_purge_loop`, `_CATALOG_CACHE`, and `_MOCK_JOBS`. |
| **Async Routes (`async def`)** | **1 event-loop thread (stalls all users)** | Sync `trimesh`, `auto_orient`, disk writes, CSV/ZIP imports, DNS lookups, and post-commit ORM lazy-loads execute on the `asyncio` event loop without `asyncio.to_thread()`. |
| **Sync Routes (`bcrypt`, `arrange`, `clone`)** | **40-thread pool, GIL-limited** | `bcrypt` releases the GIL across threads, but 30+ concurrent logins saturate vCPUs and AnyIO's 40-thread pool, starving all other sync routes (`get_current_user`, `get_my_jobs`, `get_me`). |
| **OrcaSlicer CLI (`slice_queue`)** | **Uncapped multi-core (oversubscribed)** | `1..4` concurrent OrcaSlicer subprocesses each spawn TBB threads for all host cores (`2N–4N` threads fighting over L3 cache and starving Uvicorn/Postgres). |
| **PostgreSQL & Nginx** | **Multi-process, underutilized** | Postgres scales per connection and Nginx uses `worker_processes auto`, but Postgres spends its time handling serial N+1 round-trips while constrained to a 15-connection client pool. |

---

## 2. Empirical Benchmark Baseline (Measured on `perf/performance-scan`)

All backend benchmarks ran against an isolated SQLite test DB (`DEV_SEED=true`, `slicer_mode_override="mock"`) with SQLAlchemy `before_cursor_execute` counters, `EXPLAIN QUERY PLAN`, `tracemalloc`, and an `asyncio.sleep(0.01)` loop-lag probe. All frontend benchmarks ran against production `vite build` output and real TypeScript modules bundled via `esbuild` in Node 26 (`--expose-gc`).

### 2.1 Backend Semester-Scale SQL & Payload (`1,500 students, 30 classes, 15 teachers, 3,000 jobs, 4,500 parts`)

| Endpoint | HTTP | SQL Queries | Wall (ms) | Raw (KB) | Gzip L5 (KB) | Gzip Ratio |
|---|---:|---:|---:|---:|---:|---:|
| `GET /api/admin/students` | 200 | **3,067** | 551.20 | 686.3 | 17.9 | **38.3×** |
| `GET /api/admin/classes` | 200 | **3,073** | 487.62 | 537.2 | 24.6 | **21.8×** |
| `GET /api/admin/approvals` | 200 | **384** | 95.03 | 208.6 | 7.1 | **29.4×** |
| `GET /api/jobs/mine` *(50 jobs, steady-state)* | 200 | **217** | 47.44 | 115.8 | 4.1 | **28.2×** |
| `GET /api/jobs/mine` *(300-stu DB, 1st call w/ 60 expired drafts)* | 200 | **419** | 269.04 | 93.3 | — | — |
| `GET /api/admin/teachers` *(15 teachers)* | 200 | **74** | 21.24 | 8.6 | 0.7 | 12.3× |
| `GET /api/jobs/1/parts/1/mesh` *(200 OK)* | 200 | **14** | 18.17 | 0.7 | — | — |
| `GET /api/jobs/1/parts/1/mesh` *(304 Not Modified)* | 304 | **14** | 8.63 | 0.0 | — | — |
| `GET /api/setup/status` | 200 | 2 | 3.99 | 0.5 | — | — |

`EXPLAIN QUERY PLAN` results:
- `unlink_unreferenced_job_files`: `SCAN print_jobs` + `SCAN print_job_parts` (full table scans across 7 unindexed path columns).
- `admin_approvals_history`: `SCAN print_jobs` + `USE TEMP B-TREE FOR ORDER BY` (no index on `reviewed_at`).
- `get_active_grams_used`: `SEARCH print_jobs USING INDEX ix_print_jobs_user_id` (lacks composite `(user_id, status, created_at)`).

### 2.2 Classroom Login Herd, Event-Loop Freeze, STL/3MF/G-code CPU & Memory

| Benchmark | Measured Result | Root Cause |
|---|---|---|
| **30-Student `bcrypt` Login Herd** *(16-core host)* | Single login: **200.51 ms**; 30-burst wall: **546.13 ms**; p95: **531.18 ms**; concurrent `/api/auth/me`: **464.22 ms** | `bcrypt(rounds=12)` saturates CPU + AnyIO 40-thread pool |
| **`POST /api/jobs/upload` Event-Loop Freeze** *(20k / 82k tris)* | **2,997.11 ms** (max stall **2,954.60 ms**) / **11,421.33 ms** (max stall **11,296.71 ms**) | Sync `trimesh` + `compute_stable_poses` inside `async def` |
| **`POST /api/jobs/{id}/parts` + `auto_arrange`** *(4 / 9 parts, 20k tris)* | **12,644.11 ms** (stall **4,117.94 ms**) / **13,663.01 ms** (stall **5,027.42 ms**) | Sync STL ingestion + 2× reload per part on event loop |
| **`POST /api/jobs/{id}/parts/{pid}/clone`** *(count=15 → 16 parts, 20k tris)* | **`_load_mesh` called 32×**, **3,528.52 ms**, **318.22 MB** peak RAM | `_apply_arrange_to_job` reloads identical STL 2× per part |
| **`run_auto_orient`** *(20k / 82k tris)* | **10,219.46 ms** (82.22 MB) / **39,285.80 ms** (**328.79 MB** peak RAM) | `trimesh.poses.compute_stable_poses()` on high-poly hull |
| **`_load_mesh` `process=True` vs `process=False`** *(20k / 82k tris)* | **133.87 vs 39.44 ms** (3.39×) / **426.34 vs 161.88 ms** (2.63×) | Vertex welding repeated across orient, preview, arrange, slice |
| **`generate_preview_stl`** *(82k tris, `max_faces=60000`)* | **480.03 ms**, **176.27 MB** peak RAM | Reloads `oriented.stl` from disk immediately after `run_auto_orient` |
| **`_package_plate_3mf`** *(20k / 82k tris)* | **1,082.06 ms** (32.95 MB) / **4,423.83 ms** (**133.27 MB** peak RAM) | Pure-Python XML f-string loop builds **27.39 MB** (`28,722,516 B`) XML for 82k tris |
| **`_parse_orca_gcode_metrics`** *(39.8 MB G-code)* | Full read: **70.11 ms / 79.66 MB** vs 64 KB tail seek: **0.35 ms / 0.13 MB** | **200× slower, 612× more RAM** (`gcode_path.read_text()`) |
| **`read_upload_bounded`** *(30 MB upload)* | **131.56 ms**, **61.94 MB** peak RAM (**2.06×** input size) | `bytearray` → `bytes(buf)` double-copy in RAM |
| **`slice_queue._execute_task`** *(3-part job)* | 13 eager-load queries → `db.commit()` → **9 post-commit lazy-load `SELECT`s** | `expire_on_commit=True` invalidates all `selectinload`s |
| **FDM Monster `list_printers()`** *(8 printers, 40 ms RTT)* | **17 sequential HTTP requests**, **1,108.59 ms** | Unpooled sequential `1 + 2P` loop (`fdm_monster.py:299-357`) |

### 2.3 Frontend Production Bundle (`frontend/dist/`)

| Chunk / Asset | Raw Bytes | Gzip L6 Bytes | Loaded On |
|---|---:|---:|---|
| `assets/index-B4Kq2b_8.js` | 398,892 (389.5 KB) | 117,440 (114.7 KB) | **Initial (Login / Setup)** — includes `StudentWorkspace`, `BuildPlate3D`, `gcodePreview`, `layOnFaceOverlay`, `en.ts` + `fr.ts` |
| `assets/vendor-three-PqwAfmOV.js` | 536,973 (524.4 KB) | 136,364 (133.2 KB) | **Initial via `<link rel="modulepreload">`** |
| `assets/vendor-icons-B_Pzda1V.js` | 38,024 (37.1 KB) | 8,863 (8.7 KB) | Initial |
| `assets/index-1_RV4wJJ.css` | 60,901 (59.5 KB) | 10,949 (10.7 KB) | Initial |
| **Initial Critical Path Total** | **1,034,790 (1,010.5 KiB)** | **273,616 (267.2 KiB)** | **Every unauthenticated visit** (+ blocking Google Fonts) |
| `assets/AdminDashboard-D07ru23R.js` | 213,068 (208.1 KB) | 40,701 (39.7 KB) | On-demand (all 6 admin tabs + 5 heavy modals bundled together) |
| `assets/SetupWizardPage-Dv_fG0S0.js` | 18,912 (18.5 KB) | 4,137 (4.0 KB) | On-demand |
| `assets/MyPrintsPage-DBmg8uyH.js` | 8,968 (8.8 KB) | 2,604 (2.5 KB) | On-demand |

### 2.4 Frontend 3D / STL / Raycast / G-code / `LayOnFaceOverlay` Microbenchmarks

| Operation | Measured Result | Impact |
|---|---|---|
| **`parseGcode()`** *(50k / 200k / 500k segs)* | **99.65 ms (+26.30 MB)** / **273.22 ms (+84.69 MB)** / **591.71 ms (+168.65 MB)** | 7.1×–11.0× transient heap bloat vs 23.84 MB final typed arrays |
| **G-code Bead GPU Cost** *(24 verts, 20 tris/seg)* | 200k: **4.0M tris (4.8M VS)** / 500k: **10.0M tris (12.0M VS)** / 1M: **20.0M tris (24.0M VS)** per frame | 40% buried end caps + Early-Z defeat |
| **`STLLoader` + Normals + `extractFastBoundsVertices`** *(20k / 82k / 328k tris)* | 20k: **16.81 ms** / 82k: **42.05 ms** / 328k: **125.46 ms** (**15.20 + 28.20 + 82.06 ms**, 12,163 `Vector3`s) | Main-thread synchronous blocking per STL |
| **Single `pointermove` Brute-Force Raycast** *(20k / 82k / 328k tris)* | **0.87 ms** / **2.45 ms** / **9.45 ms per move** (**567.2 ms/s** at 60 Hz!) | Runs on every `window` mouse move, even when hidden |
| **`LayOnFaceOverlay`** *(720 / 20k / 82k tris)* | **29.30 ms (254 facets = 508 drawables)** / **131.16 ms** / **167.82 ms**; `rebuildForScale`: **15.39–48.96 ms** | Up to 508 unshared materials + runs while tool is inactive |

---

## 3. Exhaustive Issue & Fix Catalog (All 6 Layers)

### 3.1 Infrastructure, Nginx, Docker, PostgreSQL, Uvicorn & Deploy Scripts

| # | Sev | Location | Issue | Concrete Fix / Optimization |
|---|---|---|---|---|
| 1 | **Critical** | `frontend/Dockerfile:13,32-33` | `nginx:1.27-alpine` maps `.js` to `text/javascript` (not `application/javascript`), leaving Vite JS bundles uncompressed. Also omits `gzip_proxied any;` (default `off`), so all `/api/*` JSON, STL, and G-code responses travel uncompressed. | Add `text/javascript` to `gzip_types`; add `gzip_proxied any;`, `gzip_comp_level 4;`, `gzip_vary on;`, `gzip_min_length 1024;`. Exclude `application/octet-stream` / `model/stl` or cap gzip level if CPU-bound on large binary STLs; pre-compress static assets with `gzip_static on;`. |
| 2 | **Critical** | `backend/app/database.py:123-186`, `backend/app/cli.py:126` | `init_db()` runs 9× `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` (acquiring `ACCESS EXCLUSIVE` locks on 5 core tables in Postgres even when columns exist) + 2× full-table `UPDATE users` on every boot. `print-web-cli check-health` calls `init_db()`. | Remove `init_db()` from `cli.py check-health` (use a read-only `SELECT 1`). Move schema migrations to **Alembic** run once as an explicit pre-start command/Job, or guard DDL behind `information_schema` checks before issuing `ALTER TABLE`. |
| 3 | **Critical** | `backend/Dockerfile:113`, `main.py:34-61`, `slice_queue.py:388` | Single-worker Uvicorn required because `slice_queue`, `_fdm_poller_loop`, `_draft_purge_loop`, `_CATALOG_CACHE`, and `_MOCK_JOBS` live in-process. | Move `slice_queue` to DB-backed claiming (`SELECT ... FOR UPDATE SKIP LOCKED`), isolate pollers into a dedicated singleton service/leader lock, then run `uvicorn --workers 4`. |
| 4 | **High** | `frontend/Dockerfile:16,35-37` | `limit_req_zone $binary_remote_addr zone=printweb_auth:10m rate=30r/m;` (`burst=20`) locks out students #21–40 logging in simultaneously behind a shared school NAT IP. | Configure `set_real_ip_from` + `real_ip_header X-Forwarded-For;` if behind a campus reverse proxy, raise auth burst/rate for classroom NAT (e.g. `rate=120r/m burst=60`), and rate-limit failed logins per-DA in FastAPI instead of blocking shared IPs. |
| 5 | **High** | `frontend/Dockerfile:21,38-57,59-71` | No `upstream keepalive` to `backend:8000` (`TIME_WAIT` socket churn); default 16 KB `client_body_buffer_size` & `proxy_buffering on` write every 50–100 MB upload/download to Nginx temp disk; `index.html` lacks `Cache-Control: no-cache`; `/assets/` uses `30d`. | Add `upstream backend_api { server backend:8000; keepalive 32; }` with `proxy_set_header Connection "";`. Set `proxy_request_buffering off;` on `/api/jobs/upload` & `/parts`, `proxy_buffering off;` on `/gcode` & `/mesh`, `Cache-Control "no-cache"` on `location /`, `expires 1y; add_header Cache-Control "public, immutable";` on `/assets/`, `tcp_nopush on;`, `open_file_cache max=1000 inactive=60s;`. |
| 6 | **High** | `docker-compose.yml:2-59`, `backend/Dockerfile:71-77,113` | Stock Postgres defaults (`shared_buffers=128MB`, `work_mem=4MB`, `random_page_cost=4.0`, 64 MB `/dev/shm`); `backend` lacks `shm_size` (4× Xvfb/WebKitGTK share 64 MB), lacks `init: true` (zombies), writes 120–300 MB/slice to overlay2 `/tmp`, spawns `xvfb-run` per slice, lacks `stop_grace_period` (>20 s shutdown) and Docker log rotation. | Add `shm_size: 1gb` on `postgres` and `backend`; add Postgres SSD flags (`shared_buffers=2GB`, `effective_cache_size=6GB`, `work_mem=16MB`, `random_page_cost=1.1`, `effective_io_concurrency=200`, `statement_timeout=30000`); add `init: true`, `tmpfs: ["/tmp:size=2G,mode=1777"]`, `stop_grace_period: 240s` (slicer) / `30s` (api), and `logging` rotation (`max-size: 20m`, `max-file: 5`). Start 1 persistent `Xvfb :99 -screen 0 640x480x16 -nolisten tcp &` at container boot instead of per-slice `xvfb-run`. |
| 7 | **Med** | `deploy/update-from-release.sh:352,383-499`, `print-web-update.service:8-12`, `install-debian.sh:124` | Never prunes superseded ~2 GB GHCR backend images; restarts backend mid-slice; `pg_dump \| gzip -9` throttled by `IOSchedulingClass=idle` without `TimeoutStartSec`; full `git clone`. | Run `docker image prune -f` (keep current + 1 rollback image); switch backup to `pg_dump -Fc -Z 4` (or `gzip -1`/`zstd`); add `TimeoutStartSec=900` to systemd unit; drain active slices before restart; use `git clone --depth 1`. |

#### Target Nginx & FastAPI Compression Snippet (`Wave 1`)

```nginx
upstream backend_api {
    server backend:8000;
    keepalive 32;
}

# Inside server {}:
gzip on;
gzip_proxied any;
gzip_vary on;
gzip_comp_level 4;
gzip_min_length 1024;
gzip_types
    text/plain
    text/css
    text/javascript
    application/javascript
    application/json
    image/svg+xml;

location /api/ {
    proxy_pass http://backend_api;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_request_buffering off;
    proxy_buffering off;
    # ... existing Host / X-Forwarded-* headers and 300s timeouts
}
```

---

### 3.2 Backend Database Pool, Schema Indexes, Auth & Permissions

| # | Sev | Location | Issue | Concrete Fix / Optimization |
|---|---|---|---|---|
| 1 | **Critical** | `backend/app/database.py:17-39` | Default `pool_size=5, max_overflow=10` (15 max connections), no `pool_recycle`, no timeouts; `pool_pre_ping=True` adds `SELECT 1` on every checkout; `expire_on_commit=True` forces double-loading & post-commit lazy-load storms. | Set `pool_size=20, max_overflow=20, pool_recycle=1800, pool_timeout=10, pool_pre_ping=False` (for Postgres), set `connect_args={"connect_timeout": 5, "options": "-c statement_timeout=30000"}`, and set `expire_on_commit=False` on `SessionLocal` (auditing any callers expecting post-commit server defaults). |
| 2 | **Critical** | `backend/app/auth.py:21-33,65-136` | Unthrottled `bcrypt(rounds=12)` saturates vCPUs + AnyIO 40-thread pool on 30-student login bursts. `get_current_user` fetches all 16 `users` columns on every request (even mesh 304s) and as a sync `def` dependency pins DB connections across slow `async def` routes. | 1) Run multi-worker `api` (`--workers 4`) + cap concurrent `bcrypt` checks with an `asyncio.Semaphore` / dedicated auth executor (and consider `rounds=10` or `11` for student accounts if acceptable). 2) Query only the lightweight auth columns needed by `get_current_user` (defer `password_hash` and cache parsed permissions), and release DB sessions before async network/wait operations. |
| 3 | **Critical** | `backend/app/models.py:110-420` | Missing FK, composite, partial & functional indexes across hot paths; 3 redundant single-column indexes. Pre-existing Postgres DBs never receive new indexes. | Add all indexes in the Index Matrix below via Alembic / idempotent `CREATE INDEX CONCURRENTLY IF NOT EXISTS`. |
| 4 | **High** | `backend/app/permissions.py:302-450` | `get_user_permissions` & `expand_implied_permissions` run `json.loads` + `sorted` + `while changed` fixed-point loops on every `has_permission` call (up to 4–8× per `require_any_permission`, N× in `admin_list_teachers`). | Cache static role defaults as `frozenset`s at import time; cache `(raw_permissions_json, role) -> frozenset[str]` via `@lru_cache(maxsize=512)` (since permissions JSON strings repeat heavily across staff); check `has_any_permission` with a single `not resolved.isdisjoint(required)`. |
| 5 | **High** | `backend/app/routers/auth.py:250-259` | `logout` calls `delete_user_drafts` (2 unindexed table scans per draft + sync disk deletes) + redundant 2nd `db.commit()`. | Remove redundant `db.commit()`, batch file unlinking (scoped to `job_id`), and offload disk deletes or mark expired for async purge. |
| 6 | **Med** | `backend/app/routers/auth.py:39-97,295-303`, `services/budget.py:29-183` | Uncached `/api/auth/mode`; `list_public_teachers` selects all 16 `users` cols; `check_da` loads full `ClassEnrollment` rows + `DAWhitelist`; `build_user_summary` omits `budget_reset_at` (forcing extra `SELECT users`); `budget_reset_at` filters in Python; uncached `get_system_settings`. | Short-TTL (5–10 s) cache for `SystemSettings` & `has_any_admin` (invalidated on settings/admin writes); select `(User.id, User.name)` in `list_public_teachers`; use `SELECT 1 ... LIMIT 1` in `check_da`; pass `budget_reset_at=user.budget_reset_at` everywhere and push `PrintJob.created_at >= cutoff` into SQL `SUM`/`COUNT`. |

#### Complete Index Matrix (`backend/app/models.py`)

| Table | Add Index | Drop Redundant Index |
|---|---|---|
| `users` | `(role, is_active)`, `(role, approval_status, requested_teacher_id)`, `requested_teacher_id` | — |
| `print_jobs` | `(user_id, status, created_at)`, `(teacher_id, status, submitted_at)`, `(printer_id, status)`, partial `(reviewed_at DESC, id DESC) WHERE reviewed_at IS NOT NULL`, partial `(status, updated_at) WHERE status IN ('DRAFT','SLICED')`, FKs `slot_id`, `filament_id`, `reviewed_by_id` | — |
| `print_job_parts` | `(job_id, sort_order, id)`, FKs `slot_id`, `filament_id` | — |
| `orca_profiles` | Functional `(kind, LOWER(name))` | — |
| `filaments` | Functional `LOWER(name)`, FKs `filament_profile_id`, `process_override_profile_id` | — |
| `printers` | `is_enabled`, FKs `machine_profile_id`, `process_profile_id` | — |
| `printer_slots` | FK `filament_id` | `printer_id` (prefix of `uq_printer_slot_index`) |
| `teacher_classes` | — | `teacher_id` (prefix of `uq_teacher_class_name`) |
| `class_enrollments` | Covering `(da, class_id)` | `class_id` (prefix of `uq_class_enrollment_da`) |

---

### 3.3 Backend Routers (`jobs.py`, `admin.py`, `printers.py`, `auth.py`, `setup.py`, `samples.py`)

| # | Sev | Location | Issue | Concrete Fix / Optimization |
|---|---|---|---|---|
| 1 | **Critical** | `jobs.py:84-104,448-478,655-686,970-1030,1400-1409` | `_fetch_job_by_id` runs dead `Printer.machine_profile`/`process_profile` loads + 12–14 query `selectinload` graph on `/mesh`, `/stl`, and `/gcode` routes—even on `304 Not Modified` (14 queries/req). Mutations run `commit` + `refresh` + full reload (~25+ queries). | 1) Remove unused `machine_profile`/`process_profile` loads from `_fetch_job_by_id`. 2) Add a lightweight `_load_job_file_ref()` selecting only `(id, user_id, teacher_id, path_cols)` for `/mesh`, `/stl`, `/gcode` (check `If-None-Match` before reading files; 1–2 queries max). 3) Skip `db.refresh` + redundant `_load_job_for_owner` after mutations when `expire_on_commit=False` and relations are already loaded. |
| 2 | **Critical** | `jobs.py:265-325,689-755,787-797,912-923,1064-1098` | `_apply_arrange_to_job` loads & transforms every STL twice (`count=50` clones → 102× STL parses; `count=15` measured 32 loads / 3.53 s / 318 MB). `reorient` discards `BoundsResult` from `run_auto_orient()`. `slice_job` reloads every part's STL synchronously on the event loop. | 1) Cache loaded meshes by `oriented_stl_path` within `_apply_arrange_to_job` / `slice_job`, and for pure XY translation + 90° Z-rotation compute new bounds analytically from existing bounds (`O(1)` vs `O(V)`). 2) Use the `BoundsResult` already returned by `run_auto_orient()`. 3) Move bounds recomputation to `asyncio.to_thread`. |
| 3 | **Critical** | `jobs.py:361-427,481-653,1112-1279,1451-1486` | Sync `write_bytes`, `run_auto_orient`, `generate_preview_stl`, and `_apply_arrange_to_job` freeze the event loop (up to 11.3 s). `slice_job?sync=true` holds DB pool up to 180 s; inline `sync_printer_filament` fires redundant HTTP calls; `submit_job`/`cancel_job` hold DB sessions over HTTP and lack `SELECT ... FOR UPDATE`. | 1) Stream upload chunks directly to disk in a worker thread, then run orient/preview/arrange in `asyncio.to_thread()` (or `ProcessPoolExecutor`) *without* holding a DB transaction. 2) Release `db` session before `wait_for_job` in `sync=true` (re-open briefly after). 3) Drop inline FilamentAPI HTTP call in `slice_job` (rely on 15 s poller or 10 s TTL cache). 4) Use `SELECT ... FOR UPDATE` on `PrintJob` in `submit_job` / `cancel_job` and release DB session across FDM Monster HTTP calls. |
| 4 | **Critical** | `admin.py:187-196,861-944,1250-1883,2648-3020` | `async def` CSV, Orca filament, and PrusaSlicer import/preview routes block the event loop with ZIP decompression, `resolve_and_flatten_profile`, double JSON parse/serialize, `func.lower()` seq scans, and 500–2,000 individual `SELECT`s (`_reactivate_enrolled_student`). `delete_profile_file` runs before `db.commit()`. | Make import routes `def` (or offload parsing/DB to `asyncio.to_thread`); pre-fetch existing `User` / `Filament` / `OrcaProfile` rows in 1 batch `IN (...)` query before loops; eliminate duplicate JSON parse/flatten/dump cycles; defer `delete_profile_file` until after `db.commit()`. |
| 5 | **Critical** | `admin.py:988-1005` | `GET /api/admin/orca-catalog/cover/{vendor}/{filename}` injects `Depends(get_db)` + queries `SystemSettings`, checking out 30–50 concurrent DB connections when opening a vendor catalog. | Remove `Depends(get_db)` from the static cover-image endpoint; read cached `orca_cli_path` / profile roots from memory. |
| 6 | **Critical** | `admin.py:171-184,274-385,1992-2005,2300-2346,2400-2413,3058-3203,3402-3537` | `/students` (**3,067 queries** + full `print_jobs` `GROUP BY`), `/classes` (**3,073 queries** + redundant `get_system_settings`), `/teachers` (4N `COUNT`s + N `users` scans), `/approvals` (**384 queries** + unindexed `reviewed_at`). `async def admin_decide_approval` fires 10+ post-commit lazy-loads on event loop + lacks `FOR UPDATE`. Row-by-row `UPDATE` loops in `admin_refresh_student_budgets`, `admin_patch_class`, `admin_delete_teacher`. | 1) Replace per-student/per-class/per-teacher loops with single SQL `GROUP BY` aggregate queries (`active_grams_by_user`, `counts_by_teacher`, etc.). 2) Add pagination (`limit`/`offset`) + server-side search to `/students`, `/classes`, `/approvals`, `/whitelist`. 3) Compute `budget_check` only on `DRAFT`/`SLICED`/`PENDING_APPROVAL` jobs (never on historical `COMPLETED`/`REJECTED` rows). 4) Use `expire_on_commit=False` or re-fetch with `selectinload` after `admin_decide_approval` commit, add `FOR UPDATE`, and release DB session during FDM Monster upload. 5) Replace row-by-row `UPDATE`s with single bulk SQL `UPDATE` statements. |
| 7 | **Critical** | `printers.py:21-50`, `admin.py:482-506,739,3670-3711` | `GET /api/printers` & `GET /api/admin/printers` execute live `1 + 2P` sequential FDM Monster HTTP calls while holding DB sessions open. `admin_sync_printers` does N+1 `SELECT Printer`; `admin_patch_printer` does 2 full-table unindexed `slot_id` scans per removed slot. | Serve `GET /api/printers` and `GET /api/admin/printers` directly from the 15 s poller-synced DB rows (with optional `?refresh=true` triggering a pooled concurrent refresh without holding a DB session); lookup printers via dict in `admin_sync_printers`; index `slot_id`. |
| 8 | **High** | `jobs.py:351-358,530-546,801,837,926,955,1122`, `admin.py:549,636` | Re-slice, reorient, edit, printer delete/sync, and post-ingest exceptions permanently leak 10–50 MB `.gcode` and STL files; `unlink_unreferenced_job_files` deletes files *before* `db.commit()`. | Track replaced STL/G-code paths, commit DB transaction first, then unlink unreferenced files (scoped by `job_id`), and delete stale job directories in `admin_sync_printers` / `admin_delete_printer`. |
| 9 | **High** | `setup.py:63-239`, `admin.py:1885-1914,3652-3663` | `/api/setup/status` executes ~15 filesystem `is_file()`/`which()` syscalls per boot; `probe_orca_cli` (30 s) & `admin_test_slice_profile` (180 s) bypass `slice_queue` and pin DB connections. | Cache `detect_orca_cli_path` & `/api/setup/status` with TTL/invalidation; route `admin_test_slice_profile` through `slice_queue` (or semaphore) without pinning a DB connection; cache `probe_orcaslicer`. |
| 10 | **Med** | `jobs.py:448-478,989-1030`, `samples.py:29-61` | Missing `Cache-Control` on `/gcode`, `/stl`, `/samples/*`; `list_samples` globs disk per request; `_serve_mesh_with_etag` does 3 `stat()` calls. | Add `Cache-Control: private, max-age=3600` + `ETag` on `/gcode` and `/stl`; `public, max-age=86400` on `/samples/*`; pass `stat_result` to `FileResponse`; cache sample listing. |

---

### 3.4 Backend Services

| # | Sev | Location | Issue | Concrete Fix / Optimization |
|---|---|---|---|---|
| 1 | **Critical** | `slice_queue.py:109-388` | Holds DB session 10–180 s during slicing; `db.commit()` at L287 expires `selectinload`s causing **9 post-commit lazy-load `SELECT`s**; no cancellation of superseded in-flight slices; no per-user fairness; 20 s join stall vs 10 s Docker `SIGKILL`; `_cond.notify_all()` herd; `_done_seq` leak; duplicate startup recovery (`main.py:91`). | Extract slice inputs into plain dataclasses, mark `SLICING`, **close DB session**, run OrcaSlicer, then open a brief second session (checking `task_seq`/job existence before writing results). Track active `Popen` to terminate superseded/cancelled jobs; cap queued jobs per user; bound `_done_seq` size; move to DB `FOR UPDATE SKIP LOCKED` for multi-worker/K8s support. |
| 2 | **Critical** | `slicer.py:1213-1264,1519,1606-1629,2123,2288` | `_index_vendor_presets` unconditionally walks/parses all `.json`/`.zip` files on disk on every call; `subprocess.run(timeout=...)` kills only `xvfb-run` wrapper (orphaning `orca-slicer` & `Xvfb`); uncapped OrcaSlicer TBB threads (`2N–4N` oversubscription); unbounded `capture_output=True` RAM buffering. | Memoize `_index_vendor_presets` & `detect_orca_resources_profiles_dirs` with mtime/path key; spawn subprocesses with `start_new_session=True` and call `os.killpg` on timeout/shutdown; pass `--threads` / TBB/OMP thread cap (`max(1, cores // max_workers)`); redirect stdout to `DEVNULL` and tail stderr via temp file. |
| 3 | **Critical** | `slicer.py:168-266,740-798,1861-2135,2296-2300` | `compute_stable_poses` (**39.3 s / 328.8 MB** on 82k tris); triple `.copy()` + 4 separate vertex passes in `apply_transform`; `slice_mesh` exports STL then immediately reloads it with `process=True`; pure-Python `.3mf` XML f-string loop (**27.4 MB** string, **4.42 s**, zlib L6 on throwaway temp file); `_extract_gcode` + `_parse_orca_gcode_metrics` read 30–150 MB G-code twice in RAM; `_cluster_mesh_grid` uses slow `np.add.at`. | Skip `compute_stable_poses` on meshes >10k faces (use fast convex-hull facet solver); mutate mesh in-place via single composed 4×4 matrix; pass in-memory `transformed` mesh directly to `_package_plate_3mf` (and reuse `work` mesh in `generate_preview_stl`); vectorize/chunk `.3mf` XML writing with `ZIP_STORED` (or `compresslevel=1`); move/stream G-code atomically (`os.replace`/`copyfileobj`); read only 64 KB head+tail in `_parse_orca_gcode_metrics` (**200× faster, 612× less RAM**); replace `np.add.at` with 3× `np.bincount`. |
| 4 | **Critical** | `fdm_monster.py:299-558`, `filament_api.py:50-332`, `notifications.py:56,196`, `main.py:34-60` | Poller holds 1 DB session across all FDM Monster + FilamentAPI HTTP calls + webhooks; unpooled `httpx.AsyncClient` inside per-job/printer loops; no `asyncio.gather` or circuit breaker (up to 300–400 s stall when offline); `fdm_monster.py:553` commits before `notify_job_completed` (lazy-load storm on event loop); blocking `socket.getaddrinfo` in `async def post_webhook`; sync G-code file read in `queue_job`; `match_filament_in_catalog` runs 60 queries/15 s (with 2 unused profile `selectinload`s). | Use a shared app-lifespan `httpx.AsyncClient` with connection pooling; parallelize per-printer/per-job fetches with `asyncio.gather(..., return_exceptions=True)` + bounded semaphore + circuit breaker; fetch snapshot -> close DB -> run HTTP calls -> short DB write; extract webhook payload dicts *before* `db.commit()`; use `asyncio.get_running_loop().getaddrinfo()` in `notifications.py`; load active `Filament` catalog once per sync tick without profile `selectinload`s. |
| 5 | **Critical** | `serializers.py:92-108`, `budget.py:40-108,186-220`, `drafts.py:35-180` | `serialize_job` runs 4 SQL queries (`compute_budget_check`) on every job incl. `COMPLETED`/`REJECTED`; `purge_expired_drafts` runs on every `GET /api/jobs/mine` AND synchronously on event loop in `_draft_purge_loop`, loading all drafts without SQL date filter and doing 2 full-table path scans per deleted draft. | Skip `compute_budget_check` on terminal/queued jobs (pass precomputed `BudgetSnapshot` once per user in `get_my_jobs`); push `updated_at < cutoff` to SQL in `purge_expired_drafts` and run only in background worker via `asyncio.to_thread`; scope `unlink_unreferenced_job_files` to `WHERE job_id = ?` (clones only share paths within one job). |
| 6 | **High** | `profiles.py:34-51,175,228,247-276`, `orca_catalog.py:480-558,820-1216`, `prusaslicer.py:456` | `read_upload_bounded` allocates 2× RAM (`bytearray` → `bytes`); `_CATALOG_CACHE` duplicates 100+ MB copies due to tuple key ordering; `_CATALOG_LOCK` stalls all threads during cold `.opc` parse; `get_vendor_detail` is uncached with $O(P \times M)$ AST `ValueError` exceptions on string `==` + redundant `_find_cover_file` stats; double `resolve_and_flatten_profile` on filament upload. | Stream `UploadFile` chunks directly to a `Path` on disk; canonicalize `_CATALOG_CACHE` root key and pre-warm outside request locks; cache `get_vendor_detail(vendor)` + memoize `flatten_preset`; check numeric syntax before `float()` in `_eval_condition_ast` and reuse `entry.cover_files`; flatten once per filament upload; memoize PrusaSlicer parent sections. |
| 7 | **Med** | `updater.py:226-338`, `arrange.py:69-107` | `updater` lacks `asyncio.Lock`, `ETag`/`If-None-Match` (burns 60 req/hr limit), caches 403/429 errors for 10 min, and runs sync file I/O on event loop. `arrange.py` $O(N \cdot R^2)$ rect pruning. | Add `asyncio.Lock` + `If-None-Match` `ETag` + short error TTL (30–60 s) + `to_thread` in `updater.py`. |

---

### 3.5 Frontend 3D / WebGL (`BuildPlate3D.tsx`, `gcodePreview.ts`, `layOnFaceOverlay.ts`, `uniformScaleGizmo.ts`)

| # | Sev | Location | Issue | Concrete Fix / Optimization |
|---|---|---|---|---|
| 1 | **Critical** | `gcodePreview.ts:1104-1283,1455,1477` | 24 verts / 20 tris per bead = **10M–20M tris/frame** (40% buried end caps); bottom-to-top packing defeats Early-Z (100% overdraw); `frustumCulled = false`; zero LOD; 6 disjoint VBOs; unconditional `uFilamentColors[extIdx]` lookup + `pow(2.2)` branches in VS; 3 constant `normalize()` + ACES tonemapping per fragment. | Drop start/end caps (**-40% tris, -50% VS invocations**); use 4-sided diamond/ribbon cross-section or `LineSegments` LOD on low-tier GPUs/orbit; pack layers top-to-bottom to restore Early-Z; pack instance data into 2–3 `vec4` attributes; pre-linearize uniforms & branch on `uColorMode` / replace `pow(2.2)` with fast approximation or 1D LUT; compute bounding spheres so `frustumCulled = true` works. |
| 2 | **Critical** | `BuildPlate3D.tsx:972,1084-1189,1235` | Global `window` `pointermove` calls `getBoundingClientRect()` (forced reflow) + brute-force unindexed triangle raycasting (**9.45 ms/move** = **567 ms/s** at 60 Hz for 328k tris) across the entire window—even while `StudentWorkspace` is `hidden` on My Prints / Admin. | Early-return immediately when `!isVisible` or pointer is outside cached canvas rect; coalesce hover raycasts to `requestAnimationFrame`; test coarse bounding-box / `three-mesh-bvh` instead of raw triangle soup. |
| 3 | **Critical** | `gcodePreview.ts:342-1095,1317-1417`, `BuildPlate3D.tsx:1704-1799` | `parseGcode()` runs synchronously on UI thread (**591.7 ms / +168.7 MB** for 500k segs) allocating 14-field `RawSegment` objects, 6 full `.includes()` scans, 2 regexes/line, and dense arcs; runs eagerly in Prepare mode on `SLICED` drafts; retains CPU `Float32Array`s in both React state and `InstancedBufferAttribute` alongside VRAM & STL VBOs (**300–400 MB peak / 130–140 MB steady**). | Stream-parse G-code in a **Web Worker** directly into growable typed arrays (eliminating `RawSegment[]` and regexes), transfer buffers zero-copy, release CPU arrays after WebGL upload (`extrusionSegmentsByFeature`/`Props`/`Extruders`), and fetch/parse G-code **lazily only when Preview mode is opened**. |
| 4 | **Critical** | `BuildPlate3D.tsx:742-806,1323-1331,2305-3215` | No `webglcontextlost`/`webglcontextrestored` handlers (permanent dead canvas on Chromebook/iOS GPU reclaim); 4× MSAA + DPR 2 + `2048²` `PCFSoftShadowMap` (active even in Preview mode) + 4 PBR lights + **7 `backdrop-blur-md` overlays** (4 simultaneously over WebGL canvas). | Register `webglcontextlost` (`e.preventDefault()`) + `webglcontextrestored` recovery; clamp DPR (`1.0–1.5` on mobile/integrated GPUs), lower shadow map to `1024²` (and disable shadows in Preview mode); replace `backdrop-blur-md` overlays over WebGL with solid/high-opacity surfaces. |
| 5 | **High** | `BuildPlate3D.tsx:213-272,604-654,852-956,1657-1659` | `renderFrame()` recomputes `getExactPartBox()` (25k vertex transforms) at 60 FPS while orbiting in Scale mode; drag recomputes `getExactPartBox()` twice after pure translation, rebuilds `2048²` shadow map on every move, and triggers `syncAllPartTransforms()` across **all** parts (`isDraggingMesh` never sets `isDraggingGizmoRef`); `extractFastBoundsVertices()` runs `26 × vertexCount` synchronously. | Read `selInst.latestBox` in `renderFrame()`; replace 2nd `getExactPartBox()` after pure translation with `box.translate(delta)`; throttle drag updates to rAF, update only the dirty part, defer shadow map rebuild to drag end, and set `isDraggingGizmoRef` for mesh drag; move STL parsing + bounds extraction into Web Worker. |
| 6 | **High** | `layOnFaceOverlay.ts:33-203,367-750`, `BuildPlate3D.tsx:1642-1655` | Up to 254 unshared `MeshBasicMaterial` + 254 `LineBasicMaterial` + unused normals; `CORNER_ROUND_ITERATIONS=10` multiplies vertices 20×; main-thread 10k-pt `ConvexHull`; `rebuildForScale()` runs on every scale tick even when `activeTool !== 'snap'`. | Share 4 materials (idle/hover fill + outline), skip `computeVertexNormals()`, lower `CORNER_ROUND_ITERATIONS` to `3–4`, merge/batch pad geometries, run `ConvexHull` in Web Worker, and skip `rebuildForScale()` unless `activeTool === 'snap'`. |
| 7 | **High** | `BuildPlate3D.tsx:771,869,1349,1360,1472-1506,1824-1964`, `gcodePreview.ts:1516-1525` | Playback calls `setCurrentMove()` 60×/s on 3,258-line `BuildPlate3D` + re-binds `window` `keydown` 60×/s + O(M²) `setRange()` scan + double rAF; `OrbitControls` damping spins 166 frames (2.8 s); `renderFrame()` lacks `isVisible` check; undisposed `BoxGeometry`s and uncapped/racy `geometryCacheRef` leaks. | Drive playback scrubber DOM/Three.js directly via refs (throttling React readout to ~10 Hz or drag end); use O(1) incremental cursor in `setRange()`; stop damping when delta < threshold or use `dampingFactor = 0.14`; guard `renderFrame()` with `isVisible`; dispose temp `BoxGeometry`s and abort/LRU-bound `geometryCacheRef`. |
| 8 | **Med** | `BuildPlate3D.tsx:1240-1251,1666-1683`, `uniformScaleGizmo.ts:115-139,205-208,284` | Uncoalesced `ResizeObserver` + double `setSize`; `UniformScaleGizmo` draws 2 invisible hit meshes every frame, allocates array in `isHit()`, and leaves `setTouchMode()` uncalled. | Debounce/equality-check `ResizeObserver`; reuse static array in `isHit()`, toggle hit mesh `visible` only during raycast, and wire `setTouchMode()` for touch devices. |

---

### 3.6 Frontend Bundle, React Pages, Admin Tabs/Modals, CSS & Network

| # | Sev | Location | Issue | Concrete Fix / Optimization |
|---|---|---|---|---|
| 1 | **Critical** | `App.tsx:10,132-141`, `index.html:10-13` | Static `StudentWorkspace` preloads `vendor-three` (**1.03 MB raw** on Login/Setup); hidden `StudentWorkspace` stays permanently mounted in RAM alongside 2,000-row admin DOM; render-blocking Google Fonts stall FCP on restricted school LANs. | `React.lazy()` `StudentWorkspace`, `AuthPage`, admin tabs, and `en`/`fr` dictionaries; split `vendor-react` in `vite.config.ts`; unmount or dispose WebGL resources when switching away from `StudentWorkspace` on low-RAM clients; self-host/async-load fonts (`media="print" onload="this.media='all'"` or system font stack). |
| 2 | **Critical** | `AdminDashboard.tsx:32-37,114-176,252-277` | `reloadAll()` fires 11 endpoints (incl. external FDM Monster & FilamentAPI) on mount, on mobile (`hidden md:block`), and after every minor mutation; all 6 tabs bundled into one 208 KB chunk. | Gate desktop mount & fetches behind `matchMedia('(min-width: 768px)')`; lazy-load each admin tab chunk; split `reloadAll()` into domain-scoped fetchers so editing 1 slot/student/filament only updates affected state. |
| 3 | **Critical** | `AdminPrintersTab.tsx:93-94,242-259,489-946,1032-1073` | 20 printers × 8–16 slots × 200 filaments + profiles render **32k–64k `<option>` DOM nodes** simultaneously; typing 1 char updates root `drafts` and reconciles all cards; slot update triggers full 11-endpoint `onReload()`; always-mounted `AddPrinterModal`. | Extract `React.memo` `PrinterCard` with local draft state; replace duplicated 200-item `<select>` lists with a single shared searchable picker/combobox on click; update single printer in state from `PUT` response; conditionally mount `AddPrinterModal`. |
| 4 | **Critical** | `AdminStudentsTab.tsx:195-251,538-810,1142-1474`, `ClassModals.tsx:26-50` | Unvirtualized 2,000-row tables (~60k DOM nodes) + un-debounced search + root `studentDrafts` + O(N) checkbox array + 5 always-mounted `<dialog>` modals (`makeBackdropHandlers` recreated in render body). | Extract `React.memo` `StudentRow` with local input draft; debounce/defer search; paginate or virtualize tables (`content-visibility: auto`); use `Set<number>` for selection; conditionally mount `ClassModals` and use `useRef` + `ev.target === dialogRef.current`. |
| 5 | **Critical** | `AddPrinterModal.tsx:248-278,398-410`, `OrcaFilamentCatalogModal.tsx:57-97` | `selectedVendor` in vendor-list `useEffect` deps double-fetches `/vendors` on open and re-fetches on every vendor click; `AddPrinterModal` resets form on `machineProfiles` refresh; `OrcaFilamentCatalogModal` re-fetches on `t` change; O(F log F × P) `.includes()` inside `.sort()`. | Remove `selectedVendor` and `t` from fetch `useEffect` deps; stabilize `targetPrinter` reset effect; replace `.includes()` sort comparator with O(F) single-pass partition; cache vendor detail responses + pass `AbortSignal`; use `Set<string>` for selected presets. |
| 6 | **High** | `index.css:63`, `Header.tsx:95,268,398` | Global `html { text-rendering: optimizeLegibility }` disables Chromium fast text shaping across 2,000-row tables; sticky `backdrop-blur-md` header blurs scrolling tables & WebGL at 60 FPS; always-mounted `NotificationSettingsModal`. | Remove global `optimizeLegibility`; replace sticky `backdrop-blur-md` with `bg-white/95 dark:bg-[#0D0E11]/95`; conditionally mount `NotificationSettingsModal` when open; add `.cv-auto` (`content-visibility: auto`) utility for long lists. |
| 7 | **High** | `AuthContext.tsx:48-105`, `usePrintNotifications.ts:106-134`, `StudentWorkspace.tsx:314-348,757-805,1521-1554`, `PrinterSelector.tsx:14-143`, `permissions.ts:137-228` | Serial `getAuthMode` → `getMe` boot; unmemoized contexts + unconditional 15 s `setUser()`; 15 s & 600 ms pollers lack `document.hidden` pause, overlap guards, and state diffing; drag frames recompute `extruderColors`, re-render unmemoized `PrinterSelector`, and pass `teachers ?? []` to always-mounted `ApprovalModal`; uncached `expandImpliedPermissions` (26+×/render in `AdminDashboard`). | Parallelize `getAuthMode` + `getMe` with `Promise.all`; memoize Context values & callbacks; diff `user` before calling `setUser`; add `visibilityState` pause + in-flight guards + status diffing to pollers (and skip notification polling with 0 active jobs / denied permission); memoize `extruderColors`, callbacks, `BuildPlate3D`, and `PrinterSelector`; conditionally mount `ApprovalModal`; memoize `utils/permissions.ts` via `WeakMap<UserSummary, Set<string>>`. |
| 8 | **High** | `AdminApprovalsTab.tsx:111-146,417-467`, `AdminFilamentsProfilesTab.tsx:525-799,991-1195`, `SetupWizardPage.tsx:76-137` | Per-row `Intl.DateTimeFormat` (`toLocaleString`) + O(R×C) `classes.filter` + unpaginated history in Approvals; 60 Hz color-picker cascade across unvirtualized filaments + PrusaSlicer items; `SetupWizardPage` re-runs Orca test & wipes form on FR/EN toggle. | Hoist `Intl.DateTimeFormat` and `classesByTeacherId` map via `useMemo`; paginate approval history; throttle/localize `<input type="color">` state and memoize `FilamentRow` / paginate PrusaSlicer items; remove `t` from `SetupWizardPage` init `useEffect`. |
| 9 | **Med** | `client.ts:74-153`, `AuthPage.tsx:31-42`, `MyPrintsPage.tsx:44-60` | Sync `localStorage.getItem` per API call; no `AbortSignal`, timeout, or GET cache; G-code download uses `res.text()` + `new Blob([text])` (2× RAM); `AuthPage` fetches teachers on Login tab; `MyPrintsPage` refetches on `t` change. | Cache token in module variable; support `AbortSignal` + request timeouts + `res.blob()` for G-code downloads (removing `cache: 'no-store'` on immutable slices); lazy-fetch teachers only on Register tab; remove `t` from data-fetch `useEffect`s. |

---

## 4. Proxmox Multi-Core & Kubernetes (`k3s`) Production Architecture

Do **not** scale the current monolithic `backend` container to `replicas >= 2`—in-process `slice_queue`, pollers, and local `/data` paths will break queue positions, duplicate pollers, and OOM nodes. Instead, split the same backend image into **3 decoupled roles**:

```mermaid
flowchart LR
    Clients["Students / Teachers<br/>(Chromebooks, Laptops, Phones)<br/>Web Workers for STL & G-code"] --> Nginx["Nginx Edge / Ingress<br/>(gzip text/javascript + proxied API,<br/>keepalive upstream, unbuffered uploads)"]

    Nginx -->|"/assets/* (1y immutable)"| Static["Pre-compressed Static Bundle<br/>(.gz / .br)"]
    Nginx -->|"/api/*"| API["Backend API (Stateless)<br/>Uvicorn --workers 4..8<br/>(Auth, CRUD, Upload Streaming)"]

    API --> PG["PostgreSQL 16 (NVMe)<br/>Tuned buffers + Indexes<br/>+ Optional PgBouncer"]
    API --> Storage["Shared Storage<br/>Local NVMe (1 VM) or<br/>MinIO/S3 or NFSv4 (K8s)"]

    Worker1["Slicer Worker 1..N<br/>Persistent Xvfb + Capped TBB<br/>/tmp on RAM tmpfs"] -->|"FOR UPDATE SKIP LOCKED"| PG
    Worker1 <--> Storage

    Poller["Poller Singleton (replicas=1)<br/>Postgres Advisory Lock<br/>Pooled Async HTTP + Circuit Breaker"] --> PG
    Poller <--> External["FDM Monster & FilamentAPI"]
```

### 4.1 Proxmox Hypervisor Tuning (Single VM or Cluster Nodes)

- **VM over LXC**: Use a **QEMU/KVM VM** for Docker/k3s + OrcaSlicer (clean overlay2, FUSE, AppArmor, and Xvfb behavior).
- **CPU Type = `host`**: Critical—`kvm64` hides AVX2/AES-NI; `host` yields **30–60% faster** `numpy`/`trimesh`, OrcaSlicer, gzip, and `bcrypt`/TLS.
- **NUMA = 1** for ≥8–16 vCPUs on multi-socket hosts; **Ballooning = OFF** so Proxmox never steals Postgres OS page cache or triggers slicer OOMs.
- **Storage**: `VirtIO SCSI single`, **IO Thread = ON**, **Discard = ON**, **SSD Emulation = ON** on NVMe/SSD.

### 4.2 Sizing & OrcaSlicer Thread Budgeting

| Tier | Topology | vCPU (`host`) | RAM | Storage | Capacity |
|---|---|---:|---:|---|---|
| **Tier 1: Standard Lab** *(Recommended start)* | 1 Proxmox VM (Docker Compose, split roles) | **8 vCPU** | **16 GB** | 100 GB NVMe | 20–40 concurrent students, 20 printers, 2 simultaneous OrcaSlicers (× 3 threads each) |
| **Tier 2: Heavy Lab / Multi-Class** | 1 Proxmox VM (Docker Compose, split roles) | **16 vCPU** | **32 GB** | 200 GB NVMe | 40–100 concurrent students, 3–4 simultaneous OrcaSlicers (× 3–4 threads each) |
| **Tier 3: Proxmox `k3s` Cluster** | 1× `web-db` VM + 2–3× `slicer` VMs | `web-db`: 6–8 vCPU<br/>`slicer`: 8–16 vCPU ea | `web-db`: 16 GB<br/>`slicer`: 16–32 GB ea | NVMe + MinIO or NFSv4 | 100+ students, horizontal slicer burst scaling, zero-downtime deploys |

**Thread rule**: Reserve 2–4 vCPUs for `api` (`--workers 4`) + `postgres` + `nginx` + `poller`, and cap OrcaSlicer threads per worker to `(total_vcpus - reserved) / max_concurrent_slices` (never uncapped `4N`).

### 4.3 Moving to Kubernetes (`k3s` on Proxmox) — 5 Prerequisites

1. **DB-backed `slice_queue`**: Replace in-memory `deque` with `SELECT ... FROM print_jobs WHERE status='SLICING_QUEUED' ORDER BY updated_at FOR UPDATE SKIP LOCKED LIMIT 1` and indexed SQL queue-position counts.
2. **Externalized `/data/jobs` & `/profiles`**: Use **MinIO (S3)** on Proxmox (best: pods stay 100% stateless, Nginx/MinIO can serve G-code/STLs directly) or **NFSv4.2 / CephFS `ReadWriteMany` PVC**.
3. **Alembic Pre-Upgrade `Job`**: Move schema migrations out of `init_db()` / `cli.py check-health` so concurrent `api` pod startups never collide on `ACCESS EXCLUSIVE` locks.
4. **Separate Probes**: `/api/health/live` (zero DB query) for `livenessProbe`, `/api/health/ready` (lightweight DB check) for `readinessProbe`.
5. **PgBouncer + KEDA**: Put PgBouncer (transaction mode) in front of Postgres, run `poller` with `strategy: Recreate` + `pg_try_advisory_lock`, and use **KEDA PostgreSQL scaler** on `slicer-worker` (`emptyDir: { medium: Memory, sizeLimit: 2Gi }` for `/tmp`, `1Gi` for `/dev/shm`, `terminationGracePeriodSeconds: 240`).

---

## 5. Prioritized Implementation Waves & Expected Impact

| Wave | Scope | Expected Measurable Improvement |
|---|---|---|
| **Wave 1 — Quick Wins** *(Nginx/FastAPI gzip & caching, stop `cli.py` locks, pool tuning, Docker `shm_size`/`tmpfs`/`init`, 64 KB G-code tail-seek, fast `auto_orient`, STL path dedup, `React.lazy`, non-blocking fonts, remove `optimizeLegibility` & sticky blurs, `isVisible` 3D guards, `webglcontextlost`, fix modal `useEffect` double-fetches)* | Config + isolated low-risk code fixes | - **20×–38×** smaller API/JS wire transfers<br/>- **>65%** smaller login JS bundle<br/>- **39.3 s → <0.3 s** high-poly `auto_orient`<br/>- **200× faster / 612× less RAM** G-code metric parsing<br/>- Zero hidden-tab raycasting or `check-health` DB locks |
| **Wave 2 — Backend Throughput & DB** *(Eliminate all N+1 loops, add index matrix, remove `purge_expired_drafts` from `/jobs/mine`, scope file unlinking to `job_id`, offload async CPU/CSV/ZIP routes, DTO session split in `slice_queue` & `sync=true`, shared `httpx.AsyncClient` + `gather` + circuit breaker, `killpg` + TBB thread cap, cache `orca_catalog` & `/setup/status`)* | Backend routers, services, models, migrations | - **3,067 → <10** SQL queries on `/admin/students` & `/classes`<br/>- **217 → <5** SQL queries on `/jobs/mine`; **14 → 1–2** on mesh/304<br/>- Zero event-loop freezes or DB pool exhaustion under 40-student bursts |
| **Wave 3 — Chromebook 3D & Admin UI** *(Drop G-code bead end caps & restore Early-Z, Web Worker `STLLoader` + `parseGcode`, release CPU typed arrays, lazy G-code fetch, 4 shared `LayOnFaceOverlay` materials + Worker `ConvexHull`, ref-driven playback, split `AdminDashboard.reloadAll()`, memoized `PrinterCard` + shared picker, paginated/memoized `AdminStudentsTab`/`ApprovalsTab`, `WeakMap` permissions cache, `visibilityState` pollers)* | Frontend 3D engine & React admin UI | - **-40% tris / -50% VS** in G-code Preview + Early-Z restored<br/>- **~240 MB** transient peak heap eliminated<br/>- **32k–64k → ~200** DOM `<option>` nodes in Printers tab<br/>- Smooth 60 FPS drag/playback on 4 GB Chromebooks & phones |
| **Wave 4 — Multi-Core & K8s Split** *(Split `api` [`--workers 4`], `slicer-worker` [`FOR UPDATE SKIP LOCKED` + persistent `Xvfb :99`], and `poller` [advisory lock]; optional `k3s` + MinIO + PgBouncer + KEDA)* | Architecture & deployment manifests | - True multi-core scaling for `bcrypt` & API traffic<br/>- Zero duplicate pollers or OrcaSlicer oversubscription<br/>- Drop-in Kubernetes burst scaling across Proxmox nodes |
