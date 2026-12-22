"""Unit and integration tests for BedCheckCV client, snapshot fetcher, pre-print gates, overrides, and poller."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import trimesh
from app import database, main
from app.config import settings
from app.models import BedCheckLog, JobStatus, PrintJob, Printer, PrinterStatus, SystemSettings, utcnow
from app.services import bed_check, fdm_monster
from app.services.bed_check import BedCheckCvClient, fetch_camera_snapshot, poll_bed_checks_once

FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
FAKE_OVERLAY_B64 = base64.b64encode(FAKE_JPEG).decode("ascii")
VALID_ROI = [[0.15, 0.2], [0.85, 0.2], [0.85, 0.85], [0.15, 0.85]]


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated SQLite DB + FastAPI TestClient."""
    test_data_dir = tmp_path / "data"
    test_db_path = test_data_dir / "test_bed_check.db"

    monkeypatch.setattr(settings, "data_dir", test_data_dir)
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{test_db_path.as_posix()}")
    monkeypatch.setattr(settings, "dev_seed", True)

    test_engine = database._build_engine(settings.effective_database_url)
    test_session_local = database.sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    monkeypatch.setattr(database, "engine", test_engine)
    monkeypatch.setattr(database, "SessionLocal", test_session_local)
    monkeypatch.setattr(main, "SessionLocal", test_session_local)

    fdm_monster._MOCK_JOBS.clear()

    with TestClient(main.app) as tc:
        yield tc, test_session_local

    test_engine.dispose()


def _patch_bed_check_httpx(monkeypatch: pytest.MonkeyPatch, handler):
    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def _mock_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(bed_check.httpx, "AsyncClient", _mock_async_client)


def _login(tc: TestClient, identifier: str, password: str) -> dict[str, str]:
    resp = tc.post("/api/auth/login", json={"identifier": identifier, "password": password})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _create_sliced_job(tc: TestClient, headers: dict[str, str], printer_id: int, slot_id: int) -> int:
    box = trimesh.creation.box(extents=[20.0, 20.0, 20.0])
    stl_bytes = box.export(file_type="stl")
    up = tc.post(
        "/api/jobs/upload",
        headers=headers,
        data={"printer_id": str(printer_id), "slot_id": str(slot_id)},
        files={"file": ("cube.stl", stl_bytes, "application/octet-stream")},
    )
    assert up.status_code == 201, up.text
    job_id = up.json()["id"]
    sl = tc.post(
        f"/api/jobs/{job_id}/slice",
        headers=headers,
        params={"sync": "true"},
        json={
            "printer_id": printer_id,
            "slot_id": slot_id,
            "pos_x_mm": 0.0,
            "pos_y_mm": 0.0,
            "quat_x": 0.0,
            "quat_y": 0.0,
            "quat_z": 0.0,
            "quat_w": 1.0,
            "scale": 1.0,
            "supports_enabled": False,
        },
    )
    assert sl.status_code == 200, sl.text
    return job_id


def test_bed_check_client_and_snapshot_fetcher(monkeypatch: pytest.MonkeyPatch):
    """Verify BedCheckCvClient (/health, /check) and camera snapshot auth + MJPEG extraction."""
    captured_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "version": "1.0.0", "opencv_version": "4.10.0"})
        if request.url.path == "/check":
            body = json.loads(request.content.decode("utf-8"))
            assert body["roi"] == VALID_ROI
            assert body["sensitivity"] == 0.65
            assert body["bed_type"] == "textured"
            assert body["reference_image_base64"]
            return httpx.Response(
                200,
                json={
                    "is_clear": False,
                    "confidence": 0.93,
                    "obstruction_score": 0.81,
                    "obstructions": [
                        {
                            "bbox_normalized": [0.4, 0.4, 0.6, 0.6],
                            "bbox_warped": [200, 200, 80, 80],
                            "area_ratio": 0.04,
                            "score": 0.81,
                        }
                    ],
                    "debug": {
                        "detected_bed_type": "textured",
                        "color_peak": 0.7,
                        "edge_peak": 0.5,
                        "texture_peak": 0.8,
                        "fused_peak": 0.81,
                        "threshold_used": 0.4,
                        "min_area_px": 150,
                        "valid_area_ratio": 0.98,
                        "processing_ms": 22.5,
                        "debug_image_base64": FAKE_OVERLAY_B64,
                    },
                },
            )
        if request.url.path == "/snap.jpg":
            assert request.headers.get("x-api-key") == "secret123"
            return httpx.Response(200, content=FAKE_JPEG, headers={"Content-Type": "image/jpeg"})
        if request.url.path == "/stream":
            mjpeg_chunk = (
                b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                + FAKE_JPEG
                + b"\r\n--frame\r\n"
            )
            return httpx.Response(
                200,
                content=mjpeg_chunk,
                headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame"},
            )
        return httpx.Response(404)

    _patch_bed_check_httpx(monkeypatch, handler)

    client = BedCheckCvClient("http://bedcheck-cv.local:8000/")
    health = asyncio.run(client.check_health())
    assert health.ok is True
    assert health.opencv_version == "4.10.0"

    res = asyncio.run(
        client.check_bed(
            image_bytes=FAKE_JPEG,
            roi=VALID_ROI,
            sensitivity=0.65,
            bed_type="textured",
            reference_image_bytes=FAKE_JPEG,
            debug=True,
        )
    )
    assert res["is_clear"] is False
    assert res["obstruction_score"] == 0.81

    # Test header auth snapshot fetch
    p = Printer(
        name="P1",
        display_name="P1",
        fdm_monster_id="p1",
        camera_snapshot_url="http://cam.local/snap.jpg",
        camera_auth_type="header",
        camera_auth_header_name="X-Api-Key",
        camera_auth_secret="secret123",
    )
    img, ct = asyncio.run(fetch_camera_snapshot(p))
    assert img == FAKE_JPEG
    assert ct == "image/jpeg"

    # Test MJPEG stream single-frame extraction
    p.camera_snapshot_url = "http://cam.local/stream"
    p.camera_auth_type = "none"
    img2, ct2 = asyncio.run(fetch_camera_snapshot(p))
    assert img2 == FAKE_JPEG
    assert ct2 == "image/jpeg"


def test_admin_calibration_reference_and_preprint_gates(isolated_env, monkeypatch: pytest.MonkeyPatch):
    """End-to-end test: settings, calibration, reference capture, student block, staff override, fail-open/closed."""
    tc, session_local = isolated_env
    admin_headers = _login(tc, "admin", "admin123")
    teacher_headers = _login(tc, "m.tremblay@example.edu", "teacher123")
    student_headers = _login(tc, "2345678", "student123")

    state = {"is_clear": False, "cv_error": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "version": "1.0.0", "opencv_version": "4.10.0"})
        if request.url.path == "/webcam/snapshot":
            return httpx.Response(200, content=FAKE_JPEG, headers={"Content-Type": "image/jpeg"})
        if request.url.path == "/check":
            if state["cv_error"]:
                return httpx.Response(503, json={"detail": "service overloaded"})
            return httpx.Response(
                200,
                json={
                    "is_clear": state["is_clear"],
                    "confidence": 0.95,
                    "obstruction_score": 0.05 if state["is_clear"] else 0.88,
                    "obstructions": []
                    if state["is_clear"]
                    else [
                        {
                            "bbox_normalized": [0.3, 0.3, 0.6, 0.6],
                            "bbox_warped": [150, 150, 120, 120],
                            "area_ratio": 0.06,
                            "score": 0.88,
                        }
                    ],
                    "debug": {
                        "detected_bed_type": "smooth",
                        "color_peak": 0.8,
                        "edge_peak": 0.6,
                        "texture_peak": 0.5,
                        "fused_peak": 0.88,
                        "threshold_used": 0.45,
                        "min_area_px": 150,
                        "valid_area_ratio": 0.99,
                        "processing_ms": 18.0,
                        "debug_image_base64": FAKE_OVERLAY_B64,
                    },
                },
            )
        return httpx.Response(404)

    _patch_bed_check_httpx(monkeypatch, handler)

    # 1. Enable BedCheckCV globally & test health
    patch_res = tc.patch(
        "/api/admin/settings",
        headers=admin_headers,
        json={
            "bed_check_enabled": True,
            "bed_check_url": "http://bedcheck-cv.local:8000",
            "bed_check_fail_closed": True,
            "bed_check_poll_interval_seconds": 30,
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    assert patch_res.json()["bed_check_enabled"] is True

    test_res = tc.post("/api/admin/bed-check/test", headers=admin_headers, json={})
    assert test_res.status_code == 200
    assert test_res.json()["ok"] is True
    assert test_res.json()["opencv_version"] == "4.10.0"

    # 2. Configure printer 1 with camera URL + ROI + enable bed check
    printers = tc.get("/api/admin/printers", headers=admin_headers).json()
    p1 = printers[0]
    p1_id = p1["id"]
    slot1_id = p1["slots"][0]["id"]

    upd = tc.patch(
        f"/api/admin/printers/{p1_id}",
        headers=admin_headers,
        json={
            "bed_check_enabled": True,
            "camera_snapshot_url": "http://printer-cam.local/webcam/snapshot",
            "bed_check_roi": VALID_ROI,
            "bed_check_exclusion_zones": [[[0.0, 0.0], [0.1, 0.0], [0.1, 0.1]]],
            "bed_check_sensitivity": 0.55,
            "bed_check_bed_type": "auto",
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["bed_check_enabled"] is True
    assert upd.json()["bed_check_roi"] == VALID_ROI

    # 3. Proxy snapshot & capture/delete empty-bed reference
    snap = tc.get(f"/api/admin/printers/{p1_id}/camera-snapshot", headers=admin_headers)
    assert snap.status_code == 200
    assert snap.content == FAKE_JPEG

    cap_ref = tc.post(f"/api/admin/printers/{p1_id}/bed-check/reference", headers=admin_headers)
    assert cap_ref.status_code == 200
    assert cap_ref.json()["has_bed_check_reference_image"] is True

    get_ref = tc.get(f"/api/admin/printers/{p1_id}/bed-check/reference", headers=admin_headers)
    assert get_ref.status_code == 200
    assert get_ref.content == FAKE_JPEG

    # 4. Student submits sliced job when bed is OBSTRUCTED -> 409 BED_NOT_CLEAR, can_override=False
    job_id = _create_sliced_job(tc, student_headers, p1_id, slot1_id)
    sub_blocked = tc.post(f"/api/jobs/{job_id}/submit", headers=student_headers)
    assert sub_blocked.status_code == 409
    detail = sub_blocked.json()["detail"]
    assert detail["code"] == "BED_NOT_CLEAR"
    assert detail["can_override"] is False
    assert detail["bed_check"]["debug_overlay_data_url"].startswith("data:image/jpeg;base64,")

    # Student attempting override -> 403 FORBIDDEN
    sub_forbid = tc.post(
        f"/api/jobs/{job_id}/submit",
        headers=student_headers,
        json={"override_bed_check": True},
    )
    assert sub_forbid.status_code == 403

    # 5. Clear the bed -> student submit succeeds!
    state["is_clear"] = True
    sub_ok = tc.post(f"/api/jobs/{job_id}/submit", headers=student_headers)
    assert sub_ok.status_code == 200, sub_ok.text
    assert sub_ok.json()["status"] in (JobStatus.QUEUED.value, JobStatus.PRINTING.value)

    # 6. Teacher submits own job when obstructed -> can_override=True -> overrides successfully
    state["is_clear"] = False
    t_job_id = _create_sliced_job(tc, teacher_headers, p1_id, slot1_id)
    t_blocked = tc.post(f"/api/jobs/{t_job_id}/submit", headers=teacher_headers)
    assert t_blocked.status_code == 409
    assert t_blocked.json()["detail"]["can_override"] is True

    t_override = tc.post(
        f"/api/jobs/{t_job_id}/submit",
        headers=teacher_headers,
        json={"override_bed_check": True},
    )
    assert t_override.status_code == 200, t_override.text

    # 7. Service error: fail-closed blocks (409 BED_CHECK_UNAVAILABLE), fail-open allows
    state["cv_error"] = True
    job_id_2 = _create_sliced_job(tc, student_headers, p1_id, slot1_id)
    err_blocked = tc.post(f"/api/jobs/{job_id_2}/submit", headers=student_headers)
    assert err_blocked.status_code == 409
    assert err_blocked.json()["detail"]["code"] == "BED_CHECK_UNAVAILABLE"

    tc.patch("/api/admin/settings", headers=admin_headers, json={"bed_check_fail_closed": False})
    err_allowed = tc.post(f"/api/jobs/{job_id_2}/submit", headers=student_headers)
    assert err_allowed.status_code == 200, err_allowed.text

    # 8. Verify audit logs recorded checks & override
    logs_res = tc.get(f"/api/admin/printers/{p1_id}/bed-check/logs", headers=admin_headers)
    assert logs_res.status_code == 200
    logs = logs_res.json()
    statuses = {entry["status"] for entry in logs}
    assert "obstructed" in statuses
    assert "clear" in statuses
    assert "overridden" in statuses
    assert "error" in statuses

    # 9. Delete reference image
    del_ref = tc.delete(f"/api/admin/printers/{p1_id}/bed-check/reference", headers=admin_headers)
    assert del_ref.status_code == 200
    assert del_ref.json()["has_bed_check_reference_image"] is False


def test_background_bed_check_poller_respects_interval(isolated_env, monkeypatch: pytest.MonkeyPatch):
    """Verify poll_bed_checks_once polls idle printers and skips recently checked printers."""
    tc, session_local = isolated_env

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/webcam/snapshot":
            return httpx.Response(200, content=FAKE_JPEG, headers={"Content-Type": "image/jpeg"})
        if request.url.path == "/check":
            return httpx.Response(
                200,
                json={"is_clear": True, "confidence": 0.99, "obstruction_score": 0.01, "obstructions": []},
            )
        return httpx.Response(404)

    _patch_bed_check_httpx(monkeypatch, handler)

    with session_local() as db:
        sys_s = db.get(SystemSettings, 1)
        assert sys_s is not None
        sys_s.bed_check_enabled = True
        sys_s.bed_check_url = "http://bedcheck-cv.local:8000"
        sys_s.bed_check_poll_interval_seconds = 60

        printer = db.scalars(select(Printer).order_by(Printer.id.asc())).first()
        assert printer is not None
        printer.status = PrinterStatus.IDLE.value
        printer.bed_check_enabled = True
        printer.camera_snapshot_url = "http://printer-cam.local/webcam/snapshot"
        printer.bed_check_roi_json = json.dumps(VALID_ROI)
        printer.bed_check_last_checked_at = None
        db.commit()

        first_run = asyncio.run(poll_bed_checks_once(db))
        assert first_run == 1

        # Immediately polling again should skip because interval (60s) hasn't elapsed
        second_run = asyncio.run(poll_bed_checks_once(db))
        assert second_run == 0

        # Backdate last_checked_at beyond 60s -> should poll again
        db.refresh(printer)
        printer.bed_check_last_checked_at = utcnow() - timedelta(seconds=120)
        db.commit()

        third_run = asyncio.run(poll_bed_checks_once(db))
        assert third_run == 1

        db.refresh(printer)
        assert printer.bed_check_status == "clear"
        log_count = len(list(db.scalars(select(BedCheckLog).where(BedCheckLog.printer_id == printer.id))))
        assert log_count == 2
