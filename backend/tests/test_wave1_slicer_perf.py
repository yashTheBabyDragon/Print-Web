"""Wave 1 slicer performance, caching, and HTTP ETag regression tests."""

from __future__ import annotations

import io
import math
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from app import database, main
from app.config import settings
from app.services import fdm_monster, slicer
from app.services.slicer import MockTrimeshSlicer, OrcaSlicerCliAdapter, _cluster_mesh_grid


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated TestClient backed by a fresh temp SQLite DB and data dir."""
    test_data_dir = tmp_path / "data"
    test_db_path = test_data_dir / "test_wave1_slicer_perf.db"

    monkeypatch.setattr(settings, "data_dir", test_data_dir)
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{test_db_path.as_posix()}")
    monkeypatch.setattr(settings, "dev_seed", True)
    monkeypatch.setattr(settings, "slicer_mode_override", "mock")

    test_engine = database._build_engine(settings.effective_database_url)
    test_session_local = database.sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    monkeypatch.setattr(database, "engine", test_engine)
    monkeypatch.setattr(database, "SessionLocal", test_session_local)
    monkeypatch.setattr(main, "SessionLocal", test_session_local)

    fdm_monster._MOCK_JOBS.clear()

    with TestClient(main.app) as tc:
        yield tc

    test_engine.dispose()


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(client: TestClient, identifier: str, password: str) -> dict:
    resp = client.post("/api/auth/login", json={"identifier": identifier, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _make_stl_bytes(extents=(25.0, 20.0, 15.0)) -> bytes:
    mesh = trimesh.creation.box(extents=list(extents))
    buf = io.BytesIO()
    mesh.export(buf, file_type="stl")
    return buf.getvalue()


def test_parse_orca_gcode_metrics_head_tail_and_middle_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    adapter = OrcaSlicerCliAdapter(cli_path="orca-slicer")
    filler_line = "G1 X10.000 Y10.000 E0.12345\n"
    pad_block = filler_line * 10000  # ~290 KB per block (>256 KB)

    # Case 1: metrics in header and footer -> fast head+tail read only (no full read_text)
    fast_gcode = tmp_path / "fast.gcode"
    fast_gcode.write_text(
        "; total layer number: 142\n"
        + pad_block
        + "; total filament used [g] = 42.37\n"
        + "; estimated printing time (normal mode) = 1h 23m 45s\n",
        encoding="utf-8",
    )
    assert fast_gcode.stat().st_size > 256 * 1024

    orig_read_text = Path.read_text
    read_text_calls: list[Path] = []

    def spy_read_text(self: Path, *args, **kwargs):
        read_text_calls.append(self)
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy_read_text)

    grams, minutes, layers = adapter._parse_orca_gcode_metrics(fast_gcode)
    assert grams == 42.37
    assert minutes == 84  # 1h 23m 45s rounds >=30s up by +1m
    assert layers == 142
    assert read_text_calls == []

    # Case 2: metric present only in the middle (>64 KB from start and end) -> falls back to full read
    middle_gcode = tmp_path / "middle.gcode"
    middle_gcode.write_text(
        "; total filament used [g] = 18.50\n"
        + pad_block
        + "; total layer number: 77\n"
        + pad_block
        + "; estimated printing time (normal mode) = 45m 10s\n",
        encoding="utf-8",
    )
    assert middle_gcode.stat().st_size > 256 * 1024

    grams2, minutes2, layers2 = adapter._parse_orca_gcode_metrics(middle_gcode)
    assert grams2 == 18.50
    assert minutes2 == 45
    assert layers2 == 77
    assert read_text_calls == [middle_gcode]


def test_auto_orient_high_poly_icosphere_fast_and_tilted_box_flat(tmp_path: Path):
    geom = MockTrimeshSlicer()

    # >80k faces icosphere skips compute_stable_poses and finishes well under 1s
    sphere = trimesh.creation.icosphere(subdivisions=6, radius=15.0)
    assert len(sphere.faces) == 81920
    sphere_in = tmp_path / "icosphere.stl"
    sphere_out = tmp_path / "icosphere_oriented.stl"
    sphere.export(str(sphere_in), file_type="stl")

    t0 = time.perf_counter()
    bounds = geom.auto_orient_stl(sphere_in, sphere_out)
    elapsed = time.perf_counter() - t0

    assert elapsed < 1.0
    assert bounds.min_z == pytest.approx(0.0, abs=1e-3)
    assert (bounds.min_x + bounds.max_x) * 0.5 == pytest.approx(0.0, abs=1e-2)
    assert (bounds.min_y + bounds.max_y) * 0.5 == pytest.approx(0.0, abs=1e-2)

    # Low-poly tilted flat box still orients flat onto its largest face
    box = trimesh.creation.box(extents=[40.0, 20.0, 5.0])
    box.apply_transform(trimesh.transformations.rotation_matrix(math.radians(37.0), [1.0, 0.0, 0.0]))
    box_in = tmp_path / "tilted_box.stl"
    box_out = tmp_path / "tilted_box_oriented.stl"
    box.export(str(box_in), file_type="stl")

    box_bounds = geom.auto_orient_stl(box_in, box_out)
    assert box_bounds.min_z == pytest.approx(0.0, abs=1e-3)
    assert box_bounds.size_z_mm == pytest.approx(5.0, abs=0.1)


def test_cluster_mesh_grid_vectorized_preserves_bounds():
    sphere = trimesh.creation.icosphere(subdivisions=3, radius=12.0)
    verts = np.asarray(sphere.vertices, dtype=np.float64)
    faces = np.asarray(sphere.faces, dtype=np.int64)
    b_min = verts.min(axis=0)
    b_max = verts.max(axis=0)

    out_verts, out_faces = _cluster_mesh_grid(verts, faces, b_min, b_max, grid_res=24)
    assert len(out_faces) > 0
    assert np.allclose(out_verts.min(axis=0), b_min, atol=1e-6)
    assert np.allclose(out_verts.max(axis=0), b_max, atol=1e-6)


def test_write_gcode_from_output_dir_streams_atomically_without_tmp_leftovers(tmp_path: Path):
    adapter = OrcaSlicerCliAdapter(cli_path="orca-slicer")

    # Plain .gcode output
    out_dir_1 = tmp_path / "out1"
    out_dir_1.mkdir()
    src_gcode = out_dir_1 / "plate_1.gcode"
    src_gcode.write_text("; header\nG28\n; total layer number: 12\n", encoding="utf-8")
    dest_1 = tmp_path / "dest" / "job1.gcode"
    adapter._write_gcode_from_output_dir(out_dir_1, dest_1)
    assert dest_1.read_text(encoding="utf-8") == src_gcode.read_text(encoding="utf-8")
    assert [p.name for p in dest_1.parent.iterdir()] == ["job1.gcode"]

    # .gcode.3mf output
    out_dir_2 = tmp_path / "out2"
    out_dir_2.mkdir()
    archive = out_dir_2 / "plate.gcode.3mf"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Metadata/plate_1.gcode", "; 3mf gcode\nG1 X5 Y5\n")
    dest_2 = tmp_path / "dest2" / "job2.gcode"
    adapter._write_gcode_from_output_dir(out_dir_2, dest_2)
    assert dest_2.read_text(encoding="utf-8") == "; 3mf gcode\nG1 X5 Y5\n"
    assert [p.name for p in dest_2.parent.iterdir()] == ["job2.gcode"]


def test_clone_job_part_loads_mesh_once_and_produces_non_overlapping_bounds(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    token = _login(client, "2345678", "student123")["access_token"]
    printers = client.get("/api/printers", headers=_auth_header(token)).json()
    printer = printers[0]
    slot = printer["slots"][0]

    r_up = client.post(
        "/api/jobs/upload",
        headers=_auth_header(token),
        files={"file": ("box.stl", _make_stl_bytes((24.0, 18.0, 12.0)), "model/stl")},
        data={"printer_id": str(printer["id"]), "slot_id": str(slot["id"])},
    )
    assert r_up.status_code == 201, r_up.text
    job = r_up.json()
    part_id = job["parts"][0]["id"]

    orig_load_mesh = slicer._load_mesh
    load_calls: list[Path] = []

    def spy_load_mesh(stl_path: Path, *, process: bool = True):
        load_calls.append(stl_path)
        return orig_load_mesh(stl_path, process=process)

    monkeypatch.setattr(slicer, "_load_mesh", spy_load_mesh)

    spacing = 6.0
    r_clone = client.post(
        f"/api/jobs/{job['id']}/parts/{part_id}/clone",
        headers=_auth_header(token),
        json={"count": 5, "auto_arrange": True, "spacing_mm": spacing},
    )
    assert r_clone.status_code == 200, r_clone.text
    cloned_job = r_clone.json()
    parts = cloned_job["parts"]
    assert len(parts) == 6
    assert len(load_calls) == 1

    boxes = []
    for p in parts:
        b = p["bbox"]
        assert b["min_z"] == pytest.approx(0.0, abs=0.05)
        assert b["max_x"] > b["min_x"]
        assert b["max_y"] > b["min_y"]
        boxes.append((b["min_x"], b["min_y"], b["max_x"], b["max_y"]))

    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            ax0, ay0, ax1, ay1 = boxes[i]
            bx0, by0, bx1, by1 = boxes[j]
            sep_x = max(ax0 - bx1, bx0 - ax1)
            sep_y = max(ay0 - by1, by0 - ay1)
            assert max(sep_x, sep_y) >= spacing - 0.1


def test_gcode_stl_and_samples_cache_headers_and_304(client: TestClient):
    token = _login(client, "2345678", "student123")["access_token"]
    printers = client.get("/api/printers", headers=_auth_header(token)).json()
    printer = printers[0]
    slot = printer["slots"][0]

    r_up = client.post(
        "/api/jobs/upload",
        headers=_auth_header(token),
        files={"file": ("cache_test.stl", _make_stl_bytes((20.0, 20.0, 10.0)), "model/stl")},
        data={"printer_id": str(printer["id"]), "slot_id": str(slot["id"])},
    )
    assert r_up.status_code == 201, r_up.text
    job_id = r_up.json()["id"]

    r_slice = client.post(
        f"/api/jobs/{job_id}/slice?sync=true",
        headers=_auth_header(token),
        json={
            "printer_id": printer["id"],
            "slot_id": slot["id"],
            "pos_x_mm": 0.0,
            "pos_y_mm": 0.0,
            "quat_x": 0.0,
            "quat_y": 0.0,
            "quat_z": 0.0,
            "quat_w": 1.0,
            "scale": 1.0,
        },
    )
    assert r_slice.status_code == 200, r_slice.text

    # /api/jobs/{id}/stl
    r_stl = client.get(f"/api/jobs/{job_id}/stl", headers=_auth_header(token))
    assert r_stl.status_code == 200
    assert r_stl.headers["cache-control"] == "private, max-age=3600"
    stl_etag = r_stl.headers["etag"]
    assert stl_etag
    r_stl_304 = client.get(
        f"/api/jobs/{job_id}/stl",
        headers={**_auth_header(token), "If-None-Match": stl_etag},
    )
    assert r_stl_304.status_code == 304

    # /api/jobs/{id}/gcode
    r_gcode = client.get(f"/api/jobs/{job_id}/gcode", headers=_auth_header(token))
    assert r_gcode.status_code == 200
    assert r_gcode.headers["cache-control"] == "private, max-age=3600"
    gcode_etag = r_gcode.headers["etag"]
    assert gcode_etag
    r_gcode_304 = client.get(
        f"/api/jobs/{job_id}/gcode",
        headers={**_auth_header(token), "If-None-Match": gcode_etag},
    )
    assert r_gcode_304.status_code == 304

    # /api/samples/{id}
    r_sample = client.get("/api/samples/tilted-bracket.stl")
    assert r_sample.status_code == 200
    assert r_sample.headers["cache-control"] == "public, max-age=86400"
    sample_etag = r_sample.headers["etag"]
    assert sample_etag
    r_sample_304 = client.get(
        "/api/samples/tilted-bracket.stl",
        headers={"If-None-Match": sample_etag},
    )
    assert r_sample_304.status_code == 304
