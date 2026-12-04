"""Tests for Multi-STL Build Plate, Auto-Arrange, Clone, Reorient, Ref-counted Cleanup, and Multicolor MMU."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pytest
import trimesh
from fastapi.testclient import TestClient

from app import database, main
from app.config import settings
from app.models import JobStatus, OrcaProfile, PrintJob, PrintJobPart, Printer, PrinterSlot
from app.services import fdm_monster
from app.services.arrange import ArrangePartInput, arrange_parts_2d
from app.services.slicer import OrcaSlicerCliAdapter, PlatePartSliceSpec


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated TestClient backed by a fresh temp SQLite DB and data dir."""
    test_data_dir = tmp_path / "data"
    test_db_path = test_data_dir / "test_multi_stl.db"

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


def _make_stl_bytes(extents=(20.0, 20.0, 15.0)) -> bytes:
    mesh = trimesh.creation.box(extents=list(extents))
    buf = io.BytesIO()
    mesh.export(buf, file_type="stl")
    return buf.getvalue()


def _make_heavy_stl_bytes(radius: float = 15.0) -> tuple[bytes, int]:
    mesh = trimesh.creation.uv_sphere(radius=radius, count=[260, 260])
    assert len(mesh.faces) > 125_000
    buf = io.BytesIO()
    mesh.export(buf, file_type="stl")
    return buf.getvalue(), len(mesh.faces)


def _get_mmu_printer(client: TestClient, token: str) -> dict:
    printers = client.get("/api/printers", headers=_auth_header(token)).json()
    return next(p for p in printers if p.get("has_mmu") and len(p["slots"]) >= 2)


# ---------------------------------------------------------------------------
# 1. Unit tests for deterministic 2D MaxRects BSSF arrange
# ---------------------------------------------------------------------------


def test_arrange_parts_2d_packing_rotation_and_overflow():
    # Single part stays at (0, 0)
    single = arrange_parts_2d(
        [ArrangePartInput(part_id=1, size_x_mm=40.0, size_y_mm=30.0)],
        bed_x_mm=250.0,
        bed_y_mm=210.0,
        spacing_mm=6.0,
    )
    assert len(single) == 1
    assert single[0].pos_x_mm == 0.0
    assert single[0].pos_y_mm == 0.0
    assert single[0].overflow is False

    # Multiple parts pack cleanly without overlap, centered near (0, 0)
    parts = [
        ArrangePartInput(part_id=i, size_x_mm=40.0, size_y_mm=30.0, sort_order=i)
        for i in range(1, 7)
    ]
    placed = arrange_parts_2d(parts, bed_x_mm=250.0, bed_y_mm=210.0, spacing_mm=6.0)
    assert all(not p.overflow for p in placed)
    # Deterministic
    placed_2 = arrange_parts_2d(parts, bed_x_mm=250.0, bed_y_mm=210.0, spacing_mm=6.0)
    assert placed == placed_2

    # Verify pairwise spacing >= 6mm and all inside bed
    boxes = []
    for inp, plc in zip(parts, placed):
        w = inp.size_y_mm if plc.rotated_90 else inp.size_x_mm
        h = inp.size_x_mm if plc.rotated_90 else inp.size_y_mm
        x0, x1 = plc.pos_x_mm - 0.5 * w, plc.pos_x_mm + 0.5 * w
        y0, y1 = plc.pos_y_mm - 0.5 * h, plc.pos_y_mm + 0.5 * h
        assert x0 >= -125.05 and x1 <= 125.05
        assert y0 >= -105.05 and y1 <= 105.05
        boxes.append((x0, y0, x1, y1))

    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            ax0, ay0, ax1, ay1 = boxes[i]
            bx0, by0, bx1, by1 = boxes[j]
            gap_x = max(bx0 - ax1, ax0 - bx1)
            gap_y = max(by0 - ay1, ay0 - by1)
            assert max(gap_x, gap_y) >= 5.95

    # Rotation helps fit a part that only fits rotated 90 deg
    rot_test = arrange_parts_2d(
        [
            ArrangePartInput(part_id=10, size_x_mm=120.0, size_y_mm=80.0),
            ArrangePartInput(part_id=11, size_x_mm=150.0, size_y_mm=50.0),
        ],
        bed_x_mm=150.0,
        bed_y_mm=150.0,
        spacing_mm=6.0,
        allow_rotation=True,
    )
    assert all(not p.overflow for p in rot_test)

    # Overflow parts are placed in a clean row outside the bed, never stacked at (0, 0)
    too_many = [
        ArrangePartInput(part_id=i, size_x_mm=80.0, size_y_mm=80.0, sort_order=i)
        for i in range(1, 7)
    ]
    overflow_res = arrange_parts_2d(too_many, bed_x_mm=180.0, bed_y_mm=180.0, spacing_mm=6.0)
    overflowed = [p for p in overflow_res if p.overflow]
    assert len(overflowed) >= 2
    for p in overflowed:
        assert p.pos_y_mm > 90.0
    # Overflow parts do not overlap each other
    for i in range(len(overflowed)):
        for j in range(i + 1, len(overflowed)):
            assert abs(overflowed[i].pos_x_mm - overflowed[j].pos_x_mm) >= 80.0 or abs(
                overflowed[i].pos_y_mm - overflowed[j].pos_y_mm
            ) >= 80.0


def test_arrange_parts_2d_preserves_bed_edge_margin():
    # Six 71x65 + 94x78 parts on a 300x300 bed should leave >= 8mm margin from bed edges
    parts = [
        ArrangePartInput(part_id=1, size_x_mm=71.3, size_y_mm=65.5, sort_order=0),
        ArrangePartInput(part_id=2, size_x_mm=94.2, size_y_mm=78.6, sort_order=1),
        ArrangePartInput(part_id=3, size_x_mm=71.3, size_y_mm=65.5, sort_order=2),
        ArrangePartInput(part_id=4, size_x_mm=71.3, size_y_mm=65.5, sort_order=3),
        ArrangePartInput(part_id=5, size_x_mm=94.2, size_y_mm=78.6, sort_order=4),
        ArrangePartInput(part_id=6, size_x_mm=71.3, size_y_mm=65.5, sort_order=5),
    ]
    placed = arrange_parts_2d(parts, bed_x_mm=300.0, bed_y_mm=300.0, spacing_mm=6.0, allow_rotation=True)
    assert all(not p.overflow for p in placed)
    by_id = {p.part_id: p for p in placed}
    for inp in parts:
        plc = by_id[inp.part_id]
        w = inp.size_y_mm if plc.rotated_90 else inp.size_x_mm
        h = inp.size_x_mm if plc.rotated_90 else inp.size_y_mm
        assert plc.pos_x_mm - 0.5 * w >= -150.0 + 7.95
        assert plc.pos_x_mm + 0.5 * w <= 150.0 - 7.95
        assert plc.pos_y_mm - 0.5 * h >= -150.0 + 7.95
        assert plc.pos_y_mm + 0.5 * h <= 150.0 - 7.95

    # Tight fit that requires edge-to-edge packing falls back to 0mm margin instead of overflowing
    tight = [
        ArrangePartInput(part_id=1, size_x_mm=145.0, size_y_mm=290.0, sort_order=0),
        ArrangePartInput(part_id=2, size_x_mm=145.0, size_y_mm=290.0, sort_order=1),
    ]
    tight_placed = arrange_parts_2d(tight, bed_x_mm=300.0, bed_y_mm=300.0, spacing_mm=6.0, allow_rotation=False)
    assert all(not p.overflow for p in tight_placed)


# ---------------------------------------------------------------------------
# 2. Multi-STL upload, append, mesh caching, clone, reorient, delete, arrange
# ---------------------------------------------------------------------------


def test_multi_stl_upload_append_clone_reorient_delete_and_refcount(client: TestClient):
    s_token = _login(client, "2345678", "student123")["access_token"]
    r_reg = client.post(
        "/api/auth/register",
        json={"da": "2399001", "name": "Camille", "password": "password123"},
    )
    assert r_reg.status_code in (200, 201), r_reg.text
    other_token = r_reg.json()["access_token"]
    printer = _get_mmu_printer(client, s_token)
    slot1 = printer["slots"][0]
    slot2 = printer["slots"][1]

    # Single upload keeps exact filename
    r_single = client.post(
        "/api/jobs/upload",
        headers=_auth_header(s_token),
        files={"file": ("bracket.stl", _make_stl_bytes((20, 20, 12)), "model/stl")},
        data={"printer_id": str(printer["id"]), "slot_id": str(slot1["id"])},
    )
    assert r_single.status_code == 201, r_single.text
    single_job = r_single.json()
    assert single_job["original_filename"] == "bracket.stl"
    assert single_job["part_count"] == 1
    assert len(single_job["parts"]) == 1
    assert single_job["is_multicolor"] is False

    # Multi-file upload auto-arranges and formats original_filename
    r_multi = client.post(
        "/api/jobs/upload",
        headers=_auth_header(s_token),
        files=[
            ("files", ("part_a.stl", _make_stl_bytes((30, 20, 10)), "model/stl")),
            ("files", ("part_b.stl", _make_stl_bytes((25, 25, 14)), "model/stl")),
            ("files", ("part_c.stl", _make_stl_bytes((18, 22, 12)), "model/stl")),
        ],
        data={"printer_id": str(printer["id"]), "slot_id": str(slot1["id"]), "auto_arrange": "true"},
    )
    assert r_multi.status_code == 201, r_multi.text
    job = r_multi.json()
    job_id = job["id"]
    assert job["part_count"] == 3
    assert len(job["parts"]) == 3
    assert job["original_filename"] == "part_a.stl (+2)"
    assert job["is_multicolor"] is False
    # Parts should not all be stacked at (0, 0)
    positions = {(p["pos_x_mm"], p["pos_y_mm"]) for p in job["parts"]}
    assert len(positions) == 3

    # Part mesh streaming with ETag and 304 Not Modified
    part0 = job["parts"][0]
    r_mesh = client.get(part0["mesh_url"], headers=_auth_header(s_token))
    assert r_mesh.status_code == 200
    etag = r_mesh.headers.get("etag")
    assert etag
    assert "private, no-cache" in r_mesh.headers.get("cache-control", "")
    r_304 = client.get(part0["mesh_url"], headers={**_auth_header(s_token), "If-None-Match": etag})
    assert r_304.status_code == 304
    r_304_weak = client.get(part0["mesh_url"], headers={**_auth_header(s_token), "If-None-Match": f"W/{etag}"})
    assert r_304_weak.status_code == 304
    r_304_list = client.get(
        part0["mesh_url"],
        headers={**_auth_header(s_token), "If-None-Match": f'"other-etag", W/{etag}'},
    )
    assert r_304_list.status_code == 304

    # Non-owner student is forbidden from reading part mesh or mutating plate
    assert client.get(part0["mesh_url"], headers=_auth_header(other_token)).status_code == 403
    assert (
        client.post(
            f"/api/jobs/{job_id}/parts/{part0['id']}/clone",
            headers=_auth_header(other_token),
            json={"count": 1},
        ).status_code
        == 403
    )

    # Append via POST /api/jobs/{id}/parts using slot 2 -> becomes multicolor
    r_add = client.post(
        f"/api/jobs/{job_id}/parts",
        headers=_auth_header(s_token),
        files=[("files", ("part_d.stl", _make_stl_bytes((22, 22, 16)), "model/stl"))],
        data={"slot_id": str(slot2["id"]), "auto_arrange": "true"},
    )
    assert r_add.status_code == 200, r_add.text
    added_job = r_add.json()
    assert added_job["part_count"] == 4
    assert added_job["original_filename"] == "part_a.stl (+3)"
    assert added_job["is_multicolor"] is True
    assert len(added_job["used_filaments"]) == 2

    # Append via POST /api/jobs/upload?job_id=...
    r_append_up = client.post(
        "/api/jobs/upload",
        headers=_auth_header(s_token),
        files={"file": ("part_e.stl", _make_stl_bytes((15, 15, 10)), "model/stl")},
        data={"printer_id": str(printer["id"]), "slot_id": str(slot1["id"]), "job_id": str(job_id)},
    )
    assert r_append_up.status_code == 201, r_append_up.text
    assert r_append_up.json()["part_count"] == 5

    # Clone part0 (count=2) while syncing a custom transform on part1
    part1 = added_job["parts"][1]
    r_clone = client.post(
        f"/api/jobs/{job_id}/parts/{part0['id']}/clone",
        headers=_auth_header(s_token),
        json={
            "count": 2,
            "auto_arrange": True,
            "spacing_mm": 6.0,
            "parts": [
                {
                    "part_id": part1["id"],
                    "slot_id": slot2["id"],
                    "pos_x_mm": 12.0,
                    "pos_y_mm": -8.0,
                    "quat_x": 0.0,
                    "quat_y": 0.0,
                    "quat_z": 0.0,
                    "quat_w": 1.0,
                    "scale": 1.1,
                }
            ],
        },
    )
    assert r_clone.status_code == 200, r_clone.text
    cloned_job = r_clone.json()
    assert cloned_job["part_count"] == 7
    updated_p1 = next(p for p in cloned_job["parts"] if p["id"] == part1["id"])
    assert updated_p1["slot_id"] == slot2["id"]
    assert updated_p1["scale"] == pytest.approx(1.1, abs=1e-4)

    # Reorient ONLY one clone -> sibling clones keep their shared STL intact!
    clones = [p for p in cloned_job["parts"] if p["original_filename"] == "part_a.stl"]
    assert len(clones) == 3
    target_clone = clones[1]
    sibling_clone = clones[0]

    with database.SessionLocal() as db:
        t_row = db.get(PrintJobPart, target_clone["id"])
        s_row = db.get(PrintJobPart, sibling_clone["id"])
        assert t_row is not None and s_row is not None
        old_shared_oriented = Path(t_row.oriented_stl_path)
        assert t_row.oriented_stl_path == s_row.oriented_stl_path

    r_reorient = client.post(
        f"/api/jobs/{job_id}/parts/{target_clone['id']}/reorient",
        headers=_auth_header(s_token),
    )
    assert r_reorient.status_code == 200, r_reorient.text

    with database.SessionLocal() as db:
        t_after = db.get(PrintJobPart, target_clone["id"])
        s_after = db.get(PrintJobPart, sibling_clone["id"])
        assert t_after is not None and s_after is not None
        assert Path(t_after.oriented_stl_path) != old_shared_oriented
        assert Path(t_after.oriented_stl_path).exists()
        assert Path(s_after.oriented_stl_path) == old_shared_oriented
        assert old_shared_oriented.exists()

    # Deleting sibling_clone keeps shared STL because another clone still uses it
    r_del_sib = client.delete(
        f"/api/jobs/{job_id}/parts/{sibling_clone['id']}",
        headers=_auth_header(s_token),
    )
    assert r_del_sib.status_code == 200
    assert r_del_sib.json()["deleted_job"] is False
    assert old_shared_oriented.exists()

    # Delete remaining parts of single_job -> last part deletes entire job + files
    single_part_id = single_job["parts"][0]["id"]
    with database.SessionLocal() as db:
        s_job_row = db.get(PrintJob, single_job["id"])
        assert s_job_row is not None
        single_oriented = Path(s_job_row.oriented_stl_path)
        assert single_oriented.exists()

    r_del_last = client.delete(
        f"/api/jobs/{single_job['id']}/parts/{single_part_id}",
        headers=_auth_header(s_token),
    )
    assert r_del_last.status_code == 200
    assert r_del_last.json() == {"deleted_job": True, "job": None}
    assert not single_oriented.exists()
    assert client.get(f"/api/jobs/{single_job['id']}", headers=_auth_header(s_token)).status_code == 404


def test_part_mesh_heavy_stl_preview_decimation(client: TestClient):
    s_token = _login(client, "2345678", "student123")["access_token"]
    printer = _get_mmu_printer(client, s_token)
    slot = printer["slots"][0]
    heavy_bytes, orig_faces = _make_heavy_stl_bytes(radius=14.0)

    r_up = client.post(
        "/api/jobs/upload",
        headers=_auth_header(s_token),
        files=[("files", ("heavy.stl", heavy_bytes, "model/stl"))],
        data={"printer_id": str(printer["id"]), "slot_id": str(slot["id"])},
    )
    assert r_up.status_code == 201, r_up.text
    part = r_up.json()["parts"][0]

    r_prev = client.get(part["mesh_url"], headers=_auth_header(s_token))
    r_full = client.get(f"{part['mesh_url']}?full=true", headers=_auth_header(s_token))
    assert r_prev.status_code == 200 and r_full.status_code == 200
    assert len(r_full.content) > len(r_prev.content)
    full_mesh = trimesh.load(io.BytesIO(r_full.content), file_type="stl", force="mesh", process=False)
    assert len(full_mesh.faces) == orig_faces


def test_arrange_endpoint_with_printer_switch_and_slot_remap(client: TestClient):
    s_token = _login(client, "2345678", "student123")["access_token"]
    printers = client.get("/api/printers", headers=_auth_header(s_token)).json()
    p1 = printers[0]
    p2 = printers[1] if len(printers) > 1 else printers[0]

    r_up = client.post(
        "/api/jobs/upload",
        headers=_auth_header(s_token),
        files=[
            ("files", ("a.stl", _make_stl_bytes((25, 25, 10)), "model/stl")),
            ("files", ("b.stl", _make_stl_bytes((25, 25, 10)), "model/stl")),
        ],
        data={"printer_id": str(p1["id"]), "slot_id": str(p1["slots"][0]["id"])},
    )
    assert r_up.status_code == 201
    job = r_up.json()

    r_arr = client.post(
        f"/api/jobs/{job['id']}/arrange",
        headers=_auth_header(s_token),
        json={"printer_id": p2["id"], "spacing_mm": 8.0, "allow_rotation": True},
    )
    assert r_arr.status_code == 200, r_arr.text
    arr_job = r_arr.json()
    assert arr_job["printer_id"] == p2["id"]
    p2_slot_ids = {s["id"] for s in p2["slots"]}
    assert all(part["slot_id"] in p2_slot_ids for part in arr_job["parts"])


# ---------------------------------------------------------------------------
# 3. Multicolor slicing, bounds validation, approvals, and OrcaSlicerCliAdapter
# ---------------------------------------------------------------------------


def test_multi_part_multicolor_slice_and_approvals(client: TestClient):
    s_token = _login(client, "2345678", "student123")["access_token"]
    admin_token = _login(client, "admin", "admin123")["access_token"]
    printer = _get_mmu_printer(client, s_token)
    slot1 = printer["slots"][0]
    slot2 = printer["slots"][1]

    # Upload two identical boxes
    r_up = client.post(
        "/api/jobs/upload",
        headers=_auth_header(s_token),
        files=[
            ("files", ("box1.stl", _make_stl_bytes((24, 24, 15)), "model/stl")),
            ("files", ("box2.stl", _make_stl_bytes((24, 24, 15)), "model/stl")),
        ],
        data={"printer_id": str(printer["id"]), "slot_id": str(slot1["id"])},
    )
    assert r_up.status_code == 201
    job = r_up.json()
    p1, p2 = job["parts"][0], job["parts"][1]

    # Out-of-bounds on part 2 fails upfront with 400 OUT_OF_BOUNDS
    r_oob = client.post(
        f"/api/jobs/{job['id']}/slice?sync=true",
        headers=_auth_header(s_token),
        json={
            "printer_id": printer["id"],
            "slot_id": slot1["id"],
            "parts": [
                {"part_id": p1["id"], "slot_id": slot1["id"], "pos_x_mm": -30.0, "pos_y_mm": 0.0},
                {"part_id": p2["id"], "slot_id": slot2["id"], "pos_x_mm": 999.0, "pos_y_mm": 0.0},
            ],
        },
    )
    assert r_oob.status_code == 400
    assert r_oob.json()["detail"]["code"] == "OUT_OF_BOUNDS"

    # Single-color slice baseline for comparison
    r_sc = client.post(
        f"/api/jobs/{job['id']}/slice?sync=true",
        headers=_auth_header(s_token),
        json={
            "printer_id": printer["id"],
            "slot_id": slot1["id"],
            "supports_enabled": False,
            "parts": [
                {"part_id": p1["id"], "slot_id": slot1["id"], "pos_x_mm": -25.0, "pos_y_mm": 0.0},
                {"part_id": p2["id"], "slot_id": slot1["id"], "pos_x_mm": 25.0, "pos_y_mm": 0.0},
            ],
        },
    )
    assert r_sc.status_code == 200, r_sc.text
    sc_job = r_sc.json()
    assert sc_job["is_multicolor"] is False

    # Multicolor slice (slot 1 + slot 2)
    r_mc = client.post(
        f"/api/jobs/{job['id']}/slice?sync=true",
        headers=_auth_header(s_token),
        json={
            "printer_id": printer["id"],
            "slot_id": slot1["id"],
            "supports_enabled": False,
            "parts": [
                {"part_id": p1["id"], "slot_id": slot1["id"], "pos_x_mm": -25.0, "pos_y_mm": 0.0},
                {"part_id": p2["id"], "slot_id": slot2["id"], "pos_x_mm": 25.0, "pos_y_mm": 0.0},
            ],
        },
    )
    assert r_mc.status_code == 200, r_mc.text
    mc_job = r_mc.json()
    assert mc_job["status"] == JobStatus.SLICED.value
    assert mc_job["is_multicolor"] is True
    assert len(mc_job["used_filaments"]) == 2
    assert mc_job["estimated_grams"] > sc_job["estimated_grams"]

    with database.SessionLocal() as db:
        db_job = db.get(PrintJob, job["id"])
        assert db_job is not None and db_job.sliced_output_path is not None
        gcode = Path(db_job.sliced_output_path).read_text(encoding="utf-8")

    assert "; enable_prime_tower = 1" in gcode
    assert ";TYPE:Prime tower" in gcode
    assert "T0" in gcode
    assert "T1" in gcode

    # Verify /mine and /admin/approvals include parts & used_filaments
    mine = client.get("/api/jobs/mine", headers=_auth_header(s_token)).json()
    mine_job = next(j for j in mine["jobs"] if j["id"] == job["id"])
    assert mine_job["part_count"] == 2
    assert mine_job["is_multicolor"] is True

    me_data = client.get("/api/auth/me", headers=_auth_header(s_token)).json()
    teacher_id = me_data["teachers"][0]["id"]
    r_req = client.post(
        f"/api/jobs/{job['id']}/request-approval",
        headers=_auth_header(s_token),
        json={"note": "Multicolor plate", "teacher_id": teacher_id},
    )
    assert r_req.status_code == 200, r_req.text

    approvals = client.get("/api/admin/approvals", headers=_auth_header(admin_token)).json()
    pending_job = next(j for j in approvals["pending"] if j["id"] == job["id"])
    assert pending_job["part_count"] == 2
    assert pending_job["is_multicolor"] is True
    assert len(pending_job["used_filaments"]) == 2


def test_orcaslicer_cli_adapter_slice_plate_multicolor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    adapter = OrcaSlicerCliAdapter(cli_path="/opt/orca/orca-slicer")
    stl_a = tmp_path / "a.stl"
    stl_b = tmp_path / "b.stl"
    stl_a.write_bytes(_make_stl_bytes((20, 20, 15)))
    stl_b.write_bytes(_make_stl_bytes((20, 20, 15)))

    machine_json = tmp_path / "machine.json"
    machine_json.write_text(
        json.dumps(
            {
                "type": "machine",
                "from": "User",
                "name": "Voron MMU",
                "printable_area": ["0x0", "300x0", "300x300", "0x300"],
                "nozzle_diameter": ["0.4"],
                "extruder_colour": ["#FF0000"],
                "extruder_offset": ["0x0"],
                "retraction_length": ["0.8"],
                "retract_before_wipe": ["70%"],
            }
        ),
        encoding="utf-8",
    )
    process_json = tmp_path / "process.json"
    process_json.write_text(json.dumps({"type": "process", "from": "User", "layer_height": "0.20"}), encoding="utf-8")
    fil1_json = tmp_path / "fil1.json"
    fil1_json.write_text(json.dumps({"type": "filament", "from": "User", "name": "PLA Red"}), encoding="utf-8")
    fil3_json = tmp_path / "fil3.json"
    fil3_json.write_text(json.dumps({"type": "filament", "from": "User", "name": "PLA Blue"}), encoding="utf-8")

    machine_p = OrcaProfile(name="Voron MMU", kind="machine", filename="machine.json", file_path=str(machine_json))
    process_p = OrcaProfile(name="Standard", kind="process", filename="process.json", file_path=str(process_json))
    fil1_p = OrcaProfile(name="PLA Red", kind="filament", filename="fil1.json", file_path=str(fil1_json))
    fil3_p = OrcaProfile(name="PLA Blue", kind="filament", filename="fil3.json", file_path=str(fil3_json))

    from app.models import Filament

    printer = Printer(
        name="Voron",
        display_name="Voron MMU",
        fdm_monster_id="klipper-voron-mmu",
        printer_type="klipper",
        bed_x_mm=300.0,
        bed_y_mm=300.0,
        bed_z_mm=300.0,
        mmu_slots_count=4,
        machine_profile=machine_p,
        process_profile=process_p,
    )
    slot1 = PrinterSlot(
        slot_index=1,
        label="Slot 1",
        is_loaded=True,
        filament=Filament(name="Red", material="PLA", color_hex="#FF0000", filament_profile=fil1_p),
    )
    slot3 = PrinterSlot(
        slot_index=3,
        label="Slot 3",
        is_loaded=True,
        filament=Filament(name="Blue", material="PLA", color_hex="#0000FF", filament_profile=fil3_p),
    )

    captured: dict = {}

    def fake_run(cmd, capture_output, text, timeout, check):
        settings_paths = cmd[cmd.index("--load-settings") + 1].split(";")
        captured["machine"] = json.loads(Path(settings_paths[0]).read_text(encoding="utf-8"))
        captured["process"] = json.loads(Path(settings_paths[1]).read_text(encoding="utf-8"))
        fil_paths = cmd[cmd.index("--load-filaments") + 1].split(";")
        captured["filaments"] = [json.loads(Path(fp).read_text(encoding="utf-8"))["name"] for fp in fil_paths]

        with zipfile.ZipFile(Path(cmd[-1]), "r") as zf:
            captured["model_xml"] = zf.read("3D/3dmodel.model").decode("utf-8")
            captured["model_settings"] = zf.read("Metadata/model_settings.config").decode("utf-8")

        out_dir = Path(cmd[cmd.index("--outputdir") + 1])
        (out_dir / "plate.gcode").write_text(
            "; total filament used [g] = 15.50\n; estimated printing time (normal mode) = 45m 0s\n; total layers count = 75\nG28\n",
            encoding="utf-8",
        )
        return None

    monkeypatch.setattr("app.services.slicer.subprocess.run", fake_run)

    res = adapter.slice_plate(
        parts=[
            PlatePartSliceSpec(oriented_stl_path=stl_a, slot=slot1, pos_x_mm=-25.0, pos_y_mm=0.0),
            PlatePartSliceSpec(oriented_stl_path=stl_b, slot=slot3, pos_x_mm=25.0, pos_y_mm=0.0),
        ],
        output_gcode_path=tmp_path / "multi.gcode",
        printer=printer,
        supports_enabled=True,
    )
    assert res.estimated_grams == 15.50
    assert res.estimated_minutes == 45
    assert res.layer_count == 75

    # Machine per-extruder lists expanded to max_slot_index=3
    assert len(captured["machine"]["nozzle_diameter"]) == 3
    assert len(captured["machine"]["extruder_colour"]) == 3
    assert len(captured["machine"]["extruder_offset"]) == 3
    assert len(captured["machine"]["retraction_length"]) == 3
    assert len(captured["machine"]["retract_before_wipe"]) == 3

    # Process forces enable_prime_tower=1 with prime defaults
    assert captured["process"]["enable_prime_tower"] == "1"
    assert "prime_tower_width" in captured["process"]
    assert "prime_volume" in captured["process"]

    # --load-filaments has 3 entries (slot 1, slot 2 reusing primary, slot 3)
    assert captured["filaments"] == ["PLA Red", "PLA Red", "PLA Blue"]

    # 3MF has 2 objects and per-object extruder metadata + enable_prime_tower=1
    assert '<object id="1"' in captured["model_xml"]
    assert '<object id="2"' in captured["model_xml"]
    assert '<item objectid="1" printable="1"/>' in captured["model_xml"]
    assert '<item objectid="2" printable="1"/>' in captured["model_xml"]
    assert 'key="extruder" value="1"' in captured["model_settings"]
    assert 'key="extruder" value="3"' in captured["model_settings"]
    assert 'key="enable_prime_tower" value="1"' in captured["model_settings"]

    # Verify compact 250x210 bed (MK4S) keeps prime tower inside printable_area (not y=220!)
    mk4s_machine_json = tmp_path / "mk4s_machine.json"
    mk4s_machine_json.write_text(
        json.dumps(
            {
                "type": "machine",
                "from": "User",
                "name": "Prusa MK4S + MMU3",
                "printable_area": ["0x0", "250x0", "250x210", "0x210"],
                "nozzle_diameter": ["0.4"],
            }
        ),
        encoding="utf-8",
    )
    mk4s_p = OrcaProfile(name="MK4S", kind="machine", filename="mk4s.json", file_path=str(mk4s_machine_json))
    mk4s_printer = Printer(
        name="Prusa MK4S + MMU3",
        display_name="Prusa MK4S + MMU3",
        fdm_monster_id="prusalink-mk4s-1",
        printer_type="prusalink",
        bed_x_mm=250.0,
        bed_y_mm=210.0,
        bed_z_mm=220.0,
        mmu_slots_count=5,
        machine_profile=mk4s_p,
        process_profile=process_p,
    )
    adapter.slice_plate(
        parts=[
            PlatePartSliceSpec(oriented_stl_path=stl_a, slot=slot1, pos_x_mm=-25.0, pos_y_mm=0.0),
            PlatePartSliceSpec(oriented_stl_path=stl_b, slot=slot3, pos_x_mm=25.0, pos_y_mm=0.0),
        ],
        output_gcode_path=tmp_path / "mk4s_multi.gcode",
        printer=mk4s_printer,
        supports_enabled=True,
    )
    wx = float(captured["process"]["wipe_tower_x"][0])
    wy = float(captured["process"]["wipe_tower_y"][0])
    tw = float(captured["process"]["prime_tower_width"])
    assert 10.0 <= wx and wx + max(48.0, tw + 15.0) <= 250.0
    assert 10.0 <= wy and wy + max(55.0, tw + 20.0) <= 210.0
