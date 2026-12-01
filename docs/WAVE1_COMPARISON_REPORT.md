# GGPrint Wave 1 Production-Parity & Performance Comparison Report

**Date:** 2026-12-01  
**Branch / Commits:** `perf/performance-scan` (`d1144b0`, `f84860d`)  
**Host:** Unraid `Tower` (8-core / 23 GB RAM, Tailscale `100.70.125.79`)  
**Comparison Targets:**
- **Live Production (`:8080`)**: `http://100.70.125.79:8080` (`ggprint-frontend-1`, `ggprint-backend-1`, `ggprint-postgres-1` — untouched throughout testing, read-only `GET` checks only)
- **Wave 1 Production Staging (`:8088`)**: `http://100.70.125.79:8088` (`ggprint-perf-frontend-1`, `ggprint-perf-backend-1`, `ggprint-perf-postgres-1`, image tag `wave1-prod`)

---

## Executive Summary

Wave 1 was deployed to an isolated production staging stack (`ggprint-perf` on port `:8088`) with `DEV_SEED=false`, real **OrcaSlicer `2.5.3`**, **PostgreSQL 16**, and **Nginx 1.27**, matching live production (`:8080`) in operational configuration while keeping live `:8080` completely untouched.

All automated API parity checks, real OrcaSlicer slicing workflows, classroom NAT burst tests, head-to-head `:8080` vs `:8088` benchmarks, and live browser UI/WebGL/CSP walkthroughs passed with **0 bugs and 0 regressions**:

- **Initial JS/CSS payload on Login/Setup** dropped from **1,034,790 B raw / 325,690 B wire** (`:8080`) to **353,897 B raw (-65.8%) / 102,789 B wire (-68.4%)** (`:8088`) by lazy-loading `StudentWorkspace` and all 6 Admin tabs and removing `vendor-three` from initial `<link rel="modulepreload">` tags.
- **Entry `index-*.js` bundle** dropped from **398,892 B raw / 138,755 B wire** (`:8080`) to **119,631 B raw (-70.0%) / 37,135 B wire (-73.2%)** (`:8088`).
- **Render-blocking Google Fonts stylesheet `<link>`** on `GET /` was eliminated on `:8088` and replaced with CSP-safe async injection (`200 OK`, `0` CSP violations).
- **Caching & `304 Not Modified`**: `/api/samples/complex-mount.stl` on `:8080` had no `Cache-Control` and returned `200` (`106.63 ms`) on `If-None-Match`; on `:8088` it returns `Cache-Control: public, max-age=86400`, `ETag`, and `304 Not Modified` in `41.15 ms`. `/api/jobs/{id}/gcode` compressed `3,267,672 B -> 708,843 B` (`-78.3%`) with `Cache-Control: private, max-age=3600` and `304 Not Modified` in `61.2 ms`.
- **Classroom NAT burst**: **30/30** concurrent `POST /api/auth/login` requests from a single client IP succeeded (`0` HTTP `429` responses), completing in `2,173.1 ms` wall time (`p50 = 967.7 ms`, `p95 = 1,265.8 ms`, `max = 1,321.1 ms`).
- **Real OrcaSlicer `2.5.3` slicing & high-poly mesh pipeline**: calibration cube test-slice (`277.1 ms`), single-part slice (`982.4 ms`), multi-part slice (`1,600.1 ms`), 81,920-triangle STL upload (`1,398.9 ms`), and 6-part 81,920-tri clone/arrange (`1,226.8 ms`).

---

## 1. Deployment Parity Matrix

| Dimension | Live Prod (`:8080`) | Wave 1 Prod Staging (`:8088`) |
| --- | --- | --- |
| Compose project / dir | Live stack (untouched) | `ggprint-perf` (`/mnt/user/projects/ggprint-perf-test`) |
| Containers | `ggprint-frontend-1`, `ggprint-backend-1`, `ggprint-postgres-1` (`Up 20-27h (healthy)`) | `ggprint-perf-frontend-1`, `ggprint-perf-backend-1`, `ggprint-perf-postgres-1` (`(healthy)`) |
| `DEV_SEED` | `false` | `false` |
| Slicer | Real OrcaSlicer `2.5.3` (`/usr/local/bin/orca-slicer-headless`) | Real OrcaSlicer `2.5.3` (`/usr/local/bin/orca-slicer-headless`) |
| Database | PostgreSQL 16 | PostgreSQL 16 (`shared_buffers=512MB`, `effective_cache_size=1536MB`, `work_mem=8MB`, `random_page_cost=1.1`, `effective_io_concurrency=200`, `max_connections=150`) |
| Reverse proxy | Nginx 1.27 (`nginx:1.27-alpine`) | Nginx 1.27 (`nginx:1.27-alpine`, `keepalive 32`, `text/javascript` + `gzip_proxied any`, `120r/m` + `burst=60` on `/api/auth/`, unbuffered uploads/downloads) |
| Backend runtime | FastAPI / Uvicorn | `init: true` (`docker-init` PID 1), `/dev/shm` `512M`, `/tmp` `1.0G` `tmpfs`, `GZipMiddleware(minimum_size=1024)`, PG pool (`pool_size=20`, `max_overflow=20`, `statement_timeout=30000`) |
| Physical printer link | Live FDM Monster | `fdm_monster_mode="live"`, `fdm_monster_url=""` (manual/standalone printer for safe QA) |

---

## 2. Head-to-Head `:8080` vs `:8088` Performance Comparison

### 2.1 Initial Page Load & Asset Bundle Comparison

| Metric | Live Prod (`:8080`) | Wave 1 Prod (`:8088`) | Delta |
| --- | --- | --- | --- |
| `GET /` (`index.html`) raw / wire bytes | `1,162` B / `609` B (`gzip`) | `973` B / `973` B (`< 1024` B min_length) | `-16.3%` raw HTML |
| `GET /` `Cache-Control` | *(none)* | `no-cache` | Explicit revalidation |
| `GET /` 5-run median latency | `57.44 ms` | `48.79 ms` | `-15.1%` |
| Synchronous Google Fonts `<link>` in HTML | **Yes** (`fonts.googleapis.com/css2`) | **No** (async CSP-safe injection in `main.tsx`) | Eliminated render-blocker |
| `vendor-three` in `<link rel="modulepreload">` | **Yes** (`vendor-three-PqwAfmOV.js`, `536,973` B raw / `163,422` B wire) | **No** (lazy-loaded with `StudentWorkspace`) | Removed from Login/Setup path |
| Entry JS (`index-*.js`) raw / wire bytes | `398,892` B / `138,755` B (`gzip`) | `119,631` B / `37,135` B (`gzip`) | **`-70.0%` raw / `-73.2%` wire** |
| Entry JS 5-run median latency | `234.13 ms` | `126.62 ms` | **`-45.9%`** |
| Entry JS `Cache-Control` / `Vary` | `max-age=2592000, public, immutable` / *(none)* | `max-age=31536000, public, immutable` / `Accept-Encoding` | `1y` immutable + `Vary` |
| Entry CSS (`index-*.css`) raw / wire bytes | `60,901` B / `13,640` B (`gzip`) | `60,301` B / `11,545` B (`gzip`) | `-15.4%` wire |
| Entry CSS 5-run median latency | `63.07 ms` | `45.80 ms` | `-27.4%` |
| `vendor-react` raw / wire bytes (preloaded) | *(bundled in `index-*.js`)* | `142,916` B / `47,733` B (`61.98 ms`) | Dedicated cacheable chunk |
| `vendor-icons` raw / wire bytes (preloaded) | `38,024` B / `9,873` B (`89.57 ms`) | `31,049` B / `6,376` B (`28.69 ms`) | `-35.4%` wire |
| **Total initial preloaded + entry JS/CSS** | **`1,034,790` B raw / `325,690` B wire** | **`353,897` B raw / `102,789` B wire** | **`-65.8%` raw / `-68.4%` wire** |

### 2.2 Public API Endpoints (5-Run Median, Read-Only)

| Endpoint | `:8080` Median | `:8080` Raw / Wire (`Encoding`) | `:8088` Median | `:8088` Raw / Wire (`Encoding`) | Caching / `304` Behavior |
| --- | --- | --- | --- | --- | --- |
| `GET /api/health` | `34.87 ms` | `102` B / `110` B (`gzip`) | `54.30 ms` | `100` B / `100` B (`<1024` B) | `:8088` skips redundant `<1KB` gzip |
| `GET /api/auth/mode` | `88.83 ms` | `120` B / `115` B (`gzip`) | `90.04 ms` | `113` B / `113` B (`<1024` B) | Parity |
| `GET /api/setup/status` | `38.58 ms` | `490` B / `289` B (`gzip`) | `30.98 ms` | `483` B / `483` B (`<1024` B) | `-19.7%` median |
| `GET /api/samples` | `32.97 ms` | `669` B / `418` B (`gzip`) | `35.32 ms` | `669` B / `669` B (`<1024` B) | Parity |
| `GET /api/samples/complex-mount.stl` | `67.95 ms` | `17,084` B / `4,672` B (`gzip`) | `74.87 ms` | `17,084` B / `4,556` B (`gzip`) | `:8080` no `Cache-Control`, `If-None-Match` -> **`200`** (`106.63 ms`) vs `:8088` `public, max-age=86400`, `If-None-Match` -> **`304`** (`41.15 ms`) |

### 2.3 `:8088` Authenticated, Compression, Slicing & Burst Benchmarks

| Benchmark | Measured Result on `:8088` |
| --- | --- |
| **30 concurrent `POST /api/auth/login` (single NAT IP)** | **30/30 HTTP `200`**, **0 HTTP `429`**, wall `2,173.1 ms`, `p50 = 967.7 ms`, `p95 = 1,265.8 ms`, `max = 1,321.1 ms` |
| `GET /api/admin/orca-catalog/vendors` (`Accept-Encoding: gzip`) | `10,648` B raw -> `1,587` B wire (`Content-Encoding: gzip`, **`-85.1%`**) |
| `GET /api/admin/orca-catalog/vendors/Prusa` (`Accept-Encoding: gzip`) | `468,424` B raw -> `23,020` B wire (`Content-Encoding: gzip`, **`-95.1%`**) |
| `GET /api/printers` / `GET /api/admin/students` (1-item QA payload) | `822` B (`69.18 ms`) / `439` B (`144.28 ms`), uncompressed because `< 1024` B threshold *(verified gzip compression on `4,254`-byte `/api/admin/students` payload in Stage 1)* |
| `POST /api/admin/profiles/test-slice` (OrcaSlicer calibration cube) | `277.1 ms` (`4.06 g`, `19 min`, `100` layers) |
| Single STL upload (`complex-mount.stl`, `17,084` B) | `236.6 ms` (`201 Created`) |
| Single-part real OrcaSlicer `2.5.3` slice (`sync=true`) | `982.4 ms` (`SLICED`, `44.83 g`, `90 min`, `250` layers) |
| Multi-part (2× `complex-mount.stl`) real OrcaSlicer `2.5.3` slice | `1,600.1 ms` (`SLICED`, `89.69 g`, `174 min`, `250` layers) |
| `GET /api/jobs/1/gcode` (`Accept-Encoding: gzip`) | `3,267,672` B raw -> `708,843` B wire (`-78.3%`), `Cache-Control: private, max-age=3600`, `If-None-Match` -> `304 Not Modified` in `61.2 ms` |
| High-poly 81,920-tri `icosphere(subdivisions=6)` STL upload (`4,096,084` B) | `1,398.9 ms` (`201 Created`) |
| High-poly 81,920-tri 5× clone/arrange (`6` parts total) | `1,226.8 ms` (`200 OK`) |

### 2.4 Stage 1 Local Laptop Verification & Micro-Benchmarks

- **Backend test suite**: `105/105` pytest passed (`127.16s`).
- **Frontend test suite & build**: `npx.cmd tsc --noEmit` (`0` errors), Vitest `11/11` files / `45/45` tests passed (`6.25s`), Vite production build (`3.94s`; `dist/index.html` `0.97 kB`, all 6 admin tabs split into lazy chunks `11.29–50.56 kB`).
- **Micro-benchmarks**:
  - `auto_orient_stl` on 81,920-tri icosphere (`subdivisions=6`): **`0.492s`** (`min_z=0.0`, down from `2.172s` after NumPy vectorization of `_find_flattest_base_transform` and `39.3s` pre-Wave-1 baseline).
  - `_parse_orca_gcode_metrics` on `38.4 MB` G-code: **`0.41 ms` warm** (`7.75 ms` cold, down from `70 ms` / `80 MB`).
  - `clone_job_part(count=15, auto_arrange=True)`: `_load_mesh` called **`1x`** across 16 parts (down from `32x`).
  - `GET /api/admin/students` (`4,254` B decoded) with `Accept-Encoding: gzip`: verified `Content-Encoding: gzip`.

---

## 3. Full Feature Parity & Bug-Hunt Checklist

| Area | Checks Executed on `:8088` | Result |
| --- | --- | --- |
| **Setup Wizard (`DEV_SEED=false`)** | Pre-setup `GET /api/setup/status` (`setup_completed=false, has_admin=false`), `POST /api/setup/test-orcaslicer` (`2.5.3` OK), `POST /api/setup/complete` (`admin`), post-setup `status` (`true`), re-submission rejected (`403 SETUP_LOCKED`) | **PASS** |
| **Auth, RBAC, Teachers, Classes & Students** | Admin login + `/api/auth/me`, create teacher `prof_qa`, create class `QA-101`, bulk-enroll DA `2600001`, `/api/auth/check-da/2600001`, student self-registration, student RBAC `403` on `/api/admin/students`, teacher scoped `/api/admin/classes` (`200`) & `/api/admin/settings` (`403`), `PATCH /api/admin/students/{id}` quota, `PATCH /api/auth/notifications` toggle | **PASS** |
| **Orca Catalog & Calibration Slice** | `GET /api/admin/orca-catalog/vendors` (`72`), `Prusa` vendor detail, cover PNG (`200`, `Cache-Control: public, max-age=86400`), `import-printer` (`Prusa MK4 0.4 nozzle`, `is_manual=true, is_fdm_linked=false`), `POST /api/admin/profiles/test-slice` | **PASS** |
| **Multi-STL 3D Workspace & Caching** | `GET /api/printers`, `GET /api/samples`, `/api/samples/complex-mount.stl` (`Cache-Control` + `ETag` + `304`), single & multi-STL upload, `POST /parts`, `clone(count=5)`, `POST /arrange`, part & job `reorient`, `DELETE /parts/{pid}`, `/mesh`, `/parts/{pid}/mesh`, `/stl` (`200`, `ETag`, `304`, `private, max-age=3600`), 81,920-tri upload + 5× clone/arrange | **PASS** |
| **Real Slicing & G-code Download** | Single-part and multi-part `POST /api/jobs/{id}/slice?sync=true` (`SLICED`, `grams/mins/layers > 0`), `GET /gcode` (`gzip`, `Cache-Control`, `ETag`, `304`, valid `G1` & `;LAYER_CHANGE`) | **PASS** |
| **Approvals & Draft Deletion** | `POST /request-approval` -> teacher `GET /api/admin/approvals` -> `reject` (`REJECTED`), `GET /api/jobs/mine`, `DELETE /api/jobs/{id}` (`200` on `DRAFT`; expected `400 NOT_A_DRAFT` on `REJECTED` job) | **PASS** |
| **Live Browser UI, WebGL & CSP** | `:8080` vs `:8088` Login (`0` `vendor-three` preload, async Google Fonts `200 OK`, `0` CSP violations, FR/EN & Light/Dark toggles); `:8088` Admin 3D walkthrough (`complex-mount.stl`, Move/Rotate/Scale/Lay-on-Face 66 markers/Arrange/Clone, real slice `44.8 g` / `1h 30m` / `250 layers`, layer `125/250` G-code preview with solid overlays, My Prints + 6 lazy Admin tabs, `Add Printer` & `Orca Filament Catalog` fetch `/vendors` once on open across 3 vendor switches each, `0` console errors) | **PASS** |

**Bugs / Regressions Found:** **0**

---

## 4. Container / Runtime Verification & Staging Access Info

- **Staging URL:** `http://100.70.125.79:8088`
- **Staging Path & Compose Project:** `/mnt/user/projects/ggprint-perf-test` (`docker compose -p ggprint-perf`)
- **Live Production (`:8080`):** Untouched (`ggprint-backend-1` `Up 20h (healthy)`, `ggprint-frontend-1` `Up 27h (healthy)`, `ggprint-postgres-1` `Up 27h (healthy)`)
- **Runtime Checks on `ggprint-perf-*`:**
  - All 3 containers `(healthy)` (`ggprint-perf-frontend-1`, `ggprint-perf-backend-1`, `ggprint-perf-postgres-1`).
  - Backend PID 1 = `docker-init`; `/dev/shm` = `512M`; `/tmp` = `1.0G` `tmpfs`.
  - Postgres `/dev/shm` = `512.0M`; `shared_buffers=512MB`, `effective_cache_size=1536MB`, `work_mem=8MB`, `random_page_cost=1.1`, `effective_io_concurrency=200`, `max_connections=150`.
  - `print-web-cli check-health`: DB OK, OrcaSlicer `2.5.3` OK (`/usr/local/bin/orca-slicer-headless`).
  - `docker compose -p ggprint-perf logs`: `0` Python tracebacks, `0` HTTP 500s, `0` Nginx warnings/errors, `0` Postgres runtime warnings.
- **Data Left on `:8088` for Verification:** Accounts `admin` / `ProdTestPass2026!`, `prof_qa` / `TeacherPass2026!`, and `2600001` / `StudentPass2026!`; manual printer `QA Prusa MK4 0.4 nozzle` (`is_enabled=true`); sliced `complex-mount.stl` job (`job_id=1`, `SLICED`).
