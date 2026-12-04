"""HTTP cache-control and ETag revalidation regression tests (Issue #19)."""

from __future__ import annotations

import io
import re
import time
from pathlib import Path

import pytest
import trimesh
from fastapi.testclient import TestClient

from app import database, main
from app.config import settings
from app.services import fdm_monster


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated TestClient backed by a fresh temp SQLite DB and data dir."""
    test_data_dir = tmp_path / "data"
    test_db_path = test_data_dir / "test_cache_revalidation.db"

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


def _make_stl_bytes(extents=(20.0, 20.0, 10.0)) -> bytes:
    mesh = trimesh.creation.box(extents=list(extents))
    buf = io.BytesIO()
    mesh.export(buf, file_type="stl")
    return buf.getvalue()


def _extract_x_coords(gcode_text: str) -> list[float]:
    return [float(m.group(1)) for m in re.finditer(r"G[01]\b[^\n]*\bX(-?\d+(?:\.\d+)?)\b", gcode_text)]


def test_mutable_job_endpoints_emit_no_cache_and_revalidate_etags(client: TestClient):
    token = _login(client, "2345678", "student123")["access_token"]
    printers = client.get("/api/printers", headers=_auth_header(token)).json()
    printer = printers[0]
    slot = printer["slots"][0]

    r_up = client.post(
        "/api/jobs/upload",
        headers=_auth_header(token),
        files={"file": ("reval_box.stl", _make_stl_bytes((20.0, 20.0, 10.0)), "model/stl")},
        data={"printer_id": str(printer["id"]), "slot_id": str(slot["id"])},
    )
    assert r_up.status_code == 201, r_up.text
    job = r_up.json()
    job_id = job["id"]
    part_id = job["parts"][0]["id"]

    # Initial slice at origin (0, 0)
    r_slice_1 = client.post(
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
            "parts": [
                {
                    "part_id": part_id,
                    "slot_id": slot["id"],
                    "pos_x_mm": 0.0,
                    "pos_y_mm": 0.0,
                    "quat_x": 0.0,
                    "quat_y": 0.0,
                    "quat_z": 0.0,
                    "quat_w": 1.0,
                    "scale": 1.0,
                }
            ],
        },
    )
    assert r_slice_1.status_code == 200, r_slice_1.text

    # All mutable endpoints return Cache-Control: private, no-cache, ETag, and 304 on matching If-None-Match
    for url in (
        f"/api/jobs/{job_id}/gcode",
        f"/api/jobs/{job_id}/mesh",
        f"/api/jobs/{job_id}/parts/{part_id}/mesh",
        f"/api/jobs/{job_id}/stl",
    ):
        resp = client.get(url, headers=_auth_header(token))
        assert resp.status_code == 200, f"{url}: {resp.text}"
        assert resp.headers["cache-control"] == "private, no-cache", url
        etag = resp.headers["etag"]
        assert etag, url

        resp_304 = client.get(url, headers={**_auth_header(token), "If-None-Match": etag})
        assert resp_304.status_code == 304, url
        assert resp_304.headers["cache-control"] == "private, no-cache", url
        assert resp_304.headers["etag"] == etag, url

    # Capture initial G-code ETag and X coordinate range
    r_gcode_1 = client.get(f"/api/jobs/{job_id}/gcode", headers=_auth_header(token))
    etag_1 = r_gcode_1.headers["etag"]
    xs_1 = _extract_x_coords(r_gcode_1.text)
    assert xs_1, "Expected G0/G1 X coordinates in sliced G-code"
    mean_x_1 = sum(xs_1) / len(xs_1)

    # Move the part +40mm in X and re-slice
    time.sleep(0.02)
    r_slice_2 = client.post(
        f"/api/jobs/{job_id}/slice?sync=true",
        headers=_auth_header(token),
        json={
            "printer_id": printer["id"],
            "slot_id": slot["id"],
            "pos_x_mm": 40.0,
            "pos_y_mm": 0.0,
            "quat_x": 0.0,
            "quat_y": 0.0,
            "quat_z": 0.0,
            "quat_w": 1.0,
            "scale": 1.0,
            "parts": [
                {
                    "part_id": part_id,
                    "slot_id": slot["id"],
                    "pos_x_mm": 40.0,
                    "pos_y_mm": 0.0,
                    "quat_x": 0.0,
                    "quat_y": 0.0,
                    "quat_z": 0.0,
                    "quat_w": 1.0,
                    "scale": 1.0,
                }
            ],
        },
    )
    assert r_slice_2.status_code == 200, r_slice_2.text

    # Re-fetching G-code even with old If-None-Match returns 200 OK with new ETag and shifted coordinates
    r_gcode_2 = client.get(
        f"/api/jobs/{job_id}/gcode",
        headers={**_auth_header(token), "If-None-Match": etag_1},
    )
    assert r_gcode_2.status_code == 200
    assert r_gcode_2.headers["cache-control"] == "private, no-cache"
    etag_2 = r_gcode_2.headers["etag"]
    assert etag_2 != etag_1
    xs_2 = _extract_x_coords(r_gcode_2.text)
    assert xs_2
    mean_x_2 = sum(xs_2) / len(xs_2)
    assert mean_x_2 - mean_x_1 == pytest.approx(40.0, abs=1.0)

    # Reorienting a part updates the part mesh ETag and returns 200 OK when old ETag is sent
    part_mesh_url = f"/api/jobs/{job_id}/parts/{part_id}/mesh"
    mesh_etag_1 = client.get(part_mesh_url, headers=_auth_header(token)).headers["etag"]

    time.sleep(0.02)
    r_reorient = client.post(f"/api/jobs/{job_id}/parts/{part_id}/reorient", headers=_auth_header(token))
    assert r_reorient.status_code == 200, r_reorient.text

    r_mesh_2 = client.get(
        part_mesh_url,
        headers={**_auth_header(token), "If-None-Match": mesh_etag_1},
    )
    assert r_mesh_2.status_code == 200
    assert r_mesh_2.headers["cache-control"] == "private, no-cache"
    assert r_mesh_2.headers["etag"] != mesh_etag_1

    # Samples endpoint remains long-lived public cacheable
    r_sample = client.get("/api/samples/tilted-bracket.stl")
    assert r_sample.status_code == 200
    assert r_sample.headers["cache-control"] == "public, max-age=86400"
