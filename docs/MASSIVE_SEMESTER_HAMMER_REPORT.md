# Massive College Semester Hammer Benchmark Report (`:8080` `main` vs `:8088` Wave 1)

**Date:** 2026-12-01  
**Target Host:** Unraid Tower (`100.70.125.79`) — 8-core CPU, 23.39 GiB RAM  
**Isolation Protocol:** Each stack was benchmarked completely standalone with the peer stack stopped (`docker compose stop`), then both stacks were restored healthy with identical massive semester datasets.

---

## 1. Environment & Seeded Dataset Parity

| Dimension | `:8080` (`main`) | `:8088` (`Wave 1`) |
| --- | --- | --- |
| **Compose Project / Dir** | `ggprint` (`/mnt/user/projects/ggprint`) | `ggprint-perf` (`/mnt/user/projects/ggprint-perf-test`) |
| **Git Commit** | `origin/main` (`08efa37`) | Wave 1 (`e8ddea2` / code `f84860d`) |
| **Mode / Auth / Slicer** | `DEV_SEED=false`, real OrcaSlicer `2.5.3` | `DEV_SEED=false`, real OrcaSlicer `2.5.3` |
| **Postgres Credentials** | `printweb` / `printweb` | `printweb` / `printweb` |
| **Bench Admin** | `bench_admin` (`id=1`, `hierarchy_rank=100`, `setup_completed=true`) | `bench_admin` (`id=1`, `hierarchy_rank=100`, `setup_completed=true`) |
| **Bench Printer** | `Prusa MK4 0.4 nozzle` (`printer_id=1`, `slot_id=1`, `filament_id=1`, `is_manual=true`, `is_enabled=true`) | `Prusa MK4 0.4 nozzle` (`printer_id=1`, `slot_id=1`, `filament_id=1`, `is_manual=true`, `is_enabled=true`) |
| **Orca Profiles** | `0.20mm Standard @MK4` / `Generic PLA @Prusa MK4` | `0.20mm Standard @MK4` / `Generic PLA @Prusa MK4` |

### Verified PostgreSQL Dataset Counts (`psql -U printweb -d printweb`)

Both databases hold **identical** massive college semester counts after Phase B:

| Table / Metric | `:8080` (`main`) | `:8088` (`Wave 1`) |
| --- | ---: | ---: |
| `users` (total / admin / teacher / student) | **1,516** (1 / 15 / 1,500) | **1,516** (1 / 15 / 1,500) |
| `teacher_classes` | **30** | **30** |
| `class_enrollments` | **1,500** | **1,500** |
| `printers` | **1** | **1** |
| `print_jobs` (total) | **3,000** | **3,000** |
| — `COMPLETED` (`reviewed_at` & `reviewed_by_id` set) | 2,712 | 2,712 |
| — `QUEUED` | 104 | 104 |
| — `PENDING_APPROVAL` | 64 | 64 |
| — `DRAFT` (expired 35 days old) | 60 | 60 |
| — `SLICED` (fresh) | 60 | 60 |
| `print_job_parts` | **4,500** | **4,500** |

---

## 2. Phase B — Hybrid Massive College Semester Import Timings

| Step | Method | `:8080` (`main`) | `:8088` (`Wave 1`) | Delta / Notes |
| --- | --- | ---: | ---: | --- |
| Create 15 teachers (`prof_sem_00`..`14`) | `POST /api/admin/teachers` | **6,174.6 ms** (p50 `346.4 ms`) | **7,202.5 ms** (p50 `378.6 ms`) | Sequential HTTP + bcrypt `rounds=12` |
| Create 30 classes (`SEM-101`..`130`) | `POST /api/admin/classes` | **4,854.5 ms** (p50 `135.3 ms`) | **4,569.2 ms** (p50 `124.9 ms`) | `1.06x` faster wall on Wave 1 |
| Upload 30 CSV rosters × 50 students (`1,500` added, `0` skipped) | `POST /api/admin/classes/{id}/import-csv` | **6,117.0 ms** wall (p50 `172.1 ms`, p95 `431.2 ms`, max `499.9 ms`) | **6,105.6 ms** wall (p50 `121.6 ms`, p95 `516.8 ms`, max `1,247.5 ms`) | Median per-CSV `1.42x` faster on Wave 1 |
| Bulk-seed 1,500 students + `box.stl` + 3,000 jobs + 4,500 parts | `docker exec` Python `pg_insert` | **13,156.0 ms** | **9,329.5 ms** | `1.41x` faster DB bulk insert on tuned Postgres |

---

## 3. Phase C — 6-Suite Head-to-Head Benchmark

### Suite 1 — Frontend Bundle & Static Caching

| Probe | `:8080` (`main`) | `:8088` (`Wave 1`) | Speedup / Savings |
| --- | --- | --- | --- |
| `GET /` (`index.html`) | `1,143 B` raw / `603 B` wire (`gzip`, no `Cache-Control`, `186.7 ms`) | `973 B` raw / `973 B` wire (`no-cache`, `307.4 ms`) | Proper `Cache-Control: no-cache` on SPA shell |
| Modulepreloads on Login | `vendor-icons`, **`vendor-three`** (`536,973 B` raw / `163,422 B` wire) | **`vendor-react`**, `vendor-icons` (**no `vendor-three`!**) | Three.js deferred off critical path |
| Entry `index-*.js` | `398,892 B` raw / `138,755 B` wire (`gzip`, `max-age=2592000`, `1,393.5 ms`) | `119,631 B` raw / `37,135 B` wire (`gzip`, `max-age=31536000`, `51.2 ms`) | **3.74x** smaller wire JS |
| **Total Initial Load (HTML + entry + preloads + CSS)** | **1,035,933 B raw** (**326,293 B wire**) | **354,870 B raw** (**103,762 B wire**) | **2.92x raw (-65.7%) / 3.14x wire (-68.2%)** |
| `/api/samples/complex-mount.stl` (`200`) | `17,084 B` raw / `4,672 B` wire (`385.6 ms`, no `Cache-Control`) | `17,084 B` raw / `4,556 B` wire (`21.5 ms`, `public, max-age=86400`) | **17.97x** faster response |
| `/api/samples/complex-mount.stl` (`If-None-Match`) | **`200 OK`** (`4,672 B` re-sent, `135.8 ms`) | **`304 Not Modified`** (`0 B`, `15.9 ms`) | **8.54x** faster + 100% wire saved |

### Suite 2 — Massive Semester API Endpoints (`Accept-Encoding: gzip`, 3-run median)

| Endpoint | `:8080` (`main`) ms | `:8088` (`Wave 1`) ms | Speedup | `:8080` → `:8088` Wire Bytes |
| --- | ---: | ---: | ---: | --- |
| `GET /api/admin/students` (`1,500` students) | `1,808.3 ms` | `1,632.1 ms` | `1.11x` | `18,474 B` → `14,715 B` (`-20.3%`, `701 KB` raw) |
| `GET /api/admin/classes` (`30` classes × `50`) | `1,830.5 ms` | `1,737.2 ms` | `1.05x` | `29,629 B` → `24,777 B` (`-16.4%`, `560 KB` raw) |
| `GET /api/admin/teachers` (`15` teachers + `1` admin) | `240.0 ms` | **`79.0 ms`** | **`3.04x`** | `802 B` → `740 B` (`-7.7%`, `7.8 KB` raw) |
| `GET /api/admin/approvals` (`64` pending + `30` history) | `346.6 ms` | `298.8 ms` | `1.16x` | `6,545 B` → `4,586 B` (`-29.9%`, `196 KB` raw) |
| `GET /api/admin/orca-catalog/vendors/Prusa` | `559.6 ms` | **`153.0 ms`** | **`3.66x`** | `34,670 B` → `23,020 B` (`-33.6%`, `468 KB` raw) |
| `GET /api/jobs/mine` as `4000001` — **1st call (60-draft purge)** | `18,362.6 ms` | `18,426.0 ms` | `1.00x` | `2,786 B` → `2,236 B` (`-19.7%`, `96.7 KB` raw) |
| `GET /api/jobs/mine` as `4000001` — **Steady-state (3-run)** | `276.0 ms` | **`170.1 ms`** | **`1.62x`** | `2,786 B` → `2,236 B` (`-19.7%`, `96.7 KB` raw) |

### Suite 3 — 30-Student Classroom Login Burst (1 IP, `4000001`..`4000030`)

| Metric | `:8080` (`main`) | `:8088` (`Wave 1`) | Notes |
| --- | ---: | ---: | --- |
| `200 OK` Count | **21 / 30** (70.0%) | **30 / 30** (**100.0%**) | Wave 1 eliminates classroom lockouts |
| `429 Too Many Requests` Count | **9 / 30** (30.0%) | **0 / 30** (**0%**) | Nginx auth limit raised `60r/m burst=20` → `120r/m burst=60 nodelay` |
| Wall Time (30 concurrent) | `1,997.1 ms` | `2,320.9 ms` | All 30 completed bcrypt on `:8088` vs 9 rejected fast on `:8080` |
| Latency (`p50` / `p95` / `max`) | `653.4` / `1,042.8` / `1,045.3 ms` | `1,232.3` / `1,351.6` / `1,352.2 ms` | Pure bcrypt CPU saturation across 30 valid logins |

### Suite 4 — Small-Model Classroom Hammer (`complex-mount.stl`, 17 KB)

| Operation | `:8080` (`main`) | `:8088` (`Wave 1`) | Speedup / Savings |
| --- | --- | --- | --- |
| 10 concurrent student uploads (`4000001`..`4000010`) | `10/10` (`201`), wall `1,220.2 ms` (`p50 694.8 / p95 849.1 / max 873.4 ms`) | `10/10` (`201`), wall **`912.5 ms`** (`p50 417.5 / p95 545.3 / max 561.1 ms`) | **`1.34x`** wall (**`1.66x`** p50) |
| 5 concurrent real OrcaSlicer `2.5.3` slices (`sync=true`) | `5/5` `SLICED`, wall `4,190.1 ms` (`p50 3,011.8 / max 3,966.1 ms`, `44.9g`, `90m`, `250 layers`) | `5/5` `SLICED`, wall `4,105.2 ms` (`p50 3,012.2 / max 3,878.6 ms`, `44.83g`, `90m`, `250 layers`) | `1.02x` (OrcaSlicer CPU-bound) |
| `/gcode` download (`Accept-Encoding: gzip`, `200`) | `3,293,017 B` raw → `937,928 B` wire (`2,877.4 ms`) | `3,267,672 B` raw → **`708,843 B`** wire (`1,009.6 ms`, `private, max-age=3600`) | **`24.4%`** smaller wire + **`2.85x`** faster |
| `/gcode` conditional (`If-None-Match`) | **`200 OK`** (`937,928 B` re-sent, `1,918.2 ms`) | **`304 Not Modified`** (`0 B`, **`189.6 ms`**) | **`10.12x`** faster + 100% wire saved |

### Suite 5 — Big-Model Hammer (`81,920`-tri & `327,680`-tri Icospheres)

| Operation | `:8080` (`main`) | `:8088` (`Wave 1`) | Speedup / Notes |
| --- | --- | --- | --- |
| Upload **81,920-tri** (`4.10 MB`) STL | `201`, wall `9,689.2 ms` | `201`, wall `27,807.5 ms` | Wave 1 `wall_ms` higher due to un-cached orient pass / contention |
| — `/api/health` stall during 82k upload (150ms poll) | max **`5,063.0 ms`** (`p95 2,920.7 ms`, `0` errs, `11` polls) | max **`640.9 ms`** (`p95 525.7 ms`, `0` errs, `76` polls) | **`7.90x`** lower max `/api/health` stall |
| Clone 15× (`count=15, auto_arrange=true` → `16` parts) | `200`, wall `4,580.6 ms` | `200`, wall **`2,924.9 ms`** | **`1.57x`** faster |
| Upload **327,680-tri** (`16.38 MB`) STL | `201`, wall `79,833.3 ms` | `201`, wall **`53,545.0 ms`** | **`1.49x`** faster |
| — `/api/health` stall during 328k upload (150ms poll) | max **`10,005.6 ms`** (`1` timeout error, `161` polls) | max **`3,172.4 ms`** (`0` errors, `156` polls) | **`3.15x`** lower max stall; **0** health timeouts |
| `GET /api/jobs/{id}/mesh` (328k preview) | `3,961,884 B` raw → `1,838,403 B` wire (`4,159.2 ms`) | `3,961,884 B` raw → `1,789,133 B` wire (`4,183.6 ms`) | Equivalent decimated preview size |
| Real OrcaSlicer slice on 81,920-tri job (`supports_enabled=True`) | `200 SLICED`, **`5,032.3 ms`** (`9.54g`, `33m`, `180 layers`); `/gcode` `2.94 MB → 1.08 MB` (`2,257.1 ms`), `If-None-Match` → `200` (`3,015.1 ms`) | `400 SLICER_ERROR` (`4,389.6 ms`): OrcaSlicer `Error: Potentially lost branch!, critical: 1` | Tree-support failure on Wave 1's auto-oriented icosphere angle |

### Suite 6 — Container Resource Snapshot & Log Check

| Stack / Container | CPU % | Memory Usage | PIDs | Log Errors (`--tail=80`) |
| --- | ---: | ---: | ---: | --- |
| `ggprint-frontend-1` (`:8080`) | `0.00%` | `40.85 MiB` | `9` | `0` real errors (1 false-positive grep on HTTP byte count `500`) |
| `ggprint-backend-1` (`:8080`) | `0.06%` | `1.276 GiB` | `33` | `0` |
| `ggprint-postgres-1` (`:8080`) | `0.01%` | `177.7 MiB` | `11` | `0` |
| `ggprint-perf-frontend-1` (`:8088`) | `0.00%` | `12.17 MiB` | `9` | `0` |
| `ggprint-perf-backend-1` (`:8088`) | `0.07%` | `743.3 MiB` | `28` | `0` |
| `ggprint-perf-postgres-1` (`:8088`) | `0.00%` | `100.4 MiB` | `26` | `0` |

*Post-run verification:* Both stacks left running and healthy (`6/6` `(healthy)`), with `http://100.70.125.79:8080/api/health` and `http://100.70.125.79:8088/api/health` both returning `200 OK`.

---

## 4. Analysis: What Wave 1 Fixed vs. Wave 2 Priorities

### What Wave 1 Fixed
1. **Zero Classroom Login Lockouts:** Raising Nginx auth limits eliminated all `429` rejections during a 30-student simultaneous login burst (`21/30` → `30/30`).
2. **Initial Bundle & Static/Artifact Caching:** Removing `vendor-three` from the login preload cut initial JS/CSS wire bytes by **68.2%** (`318.6 KB` → `101.3 KB`), and ETag/`Cache-Control` fixes turned repeat `/api/samples/*` and `/gcode` fetches into `0 B` `304 Not Modified` responses (**8.5x–10.1x** faster).
3. **API & Big-Model Responsiveness:** `/api/admin/teachers` (**3.04x**), `/api/admin/orca-catalog/vendors/Prusa` (**3.66x**), 15× clone/arrange (**1.57x**), and 328k-tri upload (**1.49x**) improved significantly while reducing backend memory (`1.276 GiB` → `743.3 MiB`) and eliminating `/api/health` timeout failures.

### Top Wave 2 Priorities Exposed by 1,500-Student / 3,000-Job Scale
1. **Eliminate Per-Student / Per-Enrollment N+1 Queries on `/api/admin/students` & `/api/admin/classes`:** Both endpoints still take **~1.63s–1.74s** at 1,500 students because `_serialize_admin_student` and class roster serialization execute per-user budget/job queries instead of bulk `GROUP BY` aggregations. Batching those into 2–3 SQL queries should drop both below `100 ms`.
2. **Batch `purge_expired_drafts()` & Move Out of `GET /api/jobs/mine` Hot Path:** Purging 60 expired drafts across 3,000 jobs / 4,500 parts took **18.4 seconds** on the first student `/api/jobs/mine` call on *both* stacks because `delete_job_with_files()` loops one job at a time and re-queries `PrintJob`/`PrintJobPart` paths 60 times. Batching unreferenced-path checks into a single set query and moving TTL cleanup to a background task will drop that 18.4s spike to `<200 ms`.
3. **Process-Pool Offloading for Heavy STL Ingestion/Decimation (`>80k` tris):** Even with `asyncio.to_thread`, 328k-tri upload/decimation still caused a **3.17s** `/api/health` stall (GIL contention during `trimesh`/quadric decimation) and 82k upload took `27.8s`. Moving mesh orientation + decimation into a bounded `ProcessPoolExecutor` will keep `/api/health` sub-50ms under heavy uploads.
4. **Investigate OrcaSlicer Tree-Support Orientation Edge Case:** Inspect why Wave 1's auto-orientation angle on an 81,920-tri sphere triggered OrcaSlicer `Potentially lost branch!, critical: 1` when `supports_enabled=True`.
