"""Unit and API tests for Issue #15: cancelling active/queued/pending print jobs."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import httpx
import pytest
import trimesh
from fastapi.testclient import TestClient

from app import database, main
from app.config import settings
from app.models import JobStatus, PrintJob, Printer, PrinterStatus, SystemSettings
from app.services import fdm_monster
from app.services.fdm_monster import FdmMonsterError, LiveFdmMonsterAdapter


@pytest.fixture()
def dev_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated dev-mode TestClient backed by a fresh temp SQLite DB."""
    test_data_dir = tmp_path / "data"
    test_db_path = test_data_dir / "test_cancel.db"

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


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(client: TestClient, da: str, password: str) -> dict:
    resp = client.post("/api/auth/login", json={"da": da, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _make_cube_stl_bytes(extents=(25.0, 25.0, 20.0)) -> bytes:
    mesh = trimesh.creation.box(extents=list(extents))
    buf = io.BytesIO()
    mesh.export(buf, file_type="stl")
    return buf.getvalue()


def _upload_and_slice(
    client: TestClient,
    token: str,
    printer_id: int,
    slot_id: int,
    *,
    filename: str = "cube.stl",
    extents=(25.0, 25.0, 20.0),
) -> dict:
    up = client.post(
        "/api/jobs/upload",
        headers=_auth(token),
        files={"file": (filename, _make_cube_stl_bytes(extents), "model/stl")},
        data={"printer_id": str(printer_id), "slot_id": str(slot_id)},
    )
    assert up.status_code == 201, up.text
    jid = up.json()["id"]
    sl = client.post(
        f"/api/jobs/{jid}/slice?sync=true",
        headers=_auth(token),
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
            "supports_enabled": True,
        },
    )
    assert sl.status_code == 200, sl.text
    return sl.json()


def _configure_live_mode(printer_id: int) -> None:
    with database.SessionLocal() as db:
        cfg = db.get(SystemSettings, 1)
        assert cfg is not None
        cfg.fdm_monster_mode = "live"
        cfg.fdm_monster_url = "http://fdm-monster:4000"
        cfg.fdm_monster_api_key = "fdmm_api_" + ("C" * 43)
        p_row = db.get(Printer, printer_id)
        assert p_row is not None
        p_row.status = PrinterStatus.IDLE.value
        p_row.queue_count = 0
        db.commit()


# ---------------------------------------------------------------------------
# Unit tests: LiveFdmMonsterAdapter.cancel_job
# ---------------------------------------------------------------------------


def test_live_cancel_printing_calls_printer_cancel_and_tolerates_set_cancelled_errors(
    monkeypatch: pytest.MonkeyPatch,
):
    calls: list[tuple[str, str]] = []
    set_cancelled_status = {"code": 403}

    async def mock_get(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("GET", u))
        req = httpx.Request("GET", u)
        if u.endswith("/api/v2/print-jobs/42"):
            return httpx.Response(403, json={"message": "Forbidden"}, request=req)
        raise AssertionError(f"Unexpected GET {u}")

    async def mock_post(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("POST", u))
        req = httpx.Request("POST", u)
        if u.endswith("/api/v2/printer/klipper-voron-1/job/cancel"):
            return httpx.Response(200, json={"message": "Cancelled"}, request=req)
        if u.endswith("/api/v2/print-jobs/42/set-cancelled"):
            return httpx.Response(set_cancelled_status["code"], json={"message": "Ignored"}, request=req)
        raise AssertionError(f"Unexpected POST {u}")

    async def mock_delete(self, url, **kwargs):  # noqa: ANN001
        raise AssertionError(f"DELETE must not be called for PRINTING job: {url}")

    monkeypatch.setattr(httpx.AsyncClient, "get", mock_get)
    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)
    monkeypatch.setattr(httpx.AsyncClient, "delete", mock_delete)

    adapter = LiveFdmMonsterAdapter("http://fdm-monster:4000", "fdmm_api_" + ("A" * 43))

    # Operator key: 403 on set-cancelled is tolerated after printer cancel succeeds
    asyncio.run(
        adapter.cancel_job(
            "klipper-voron-1:42",
            job_status=JobStatus.PRINTING.value,
            printer_fdm_id="klipper-voron-1",
        )
    )
    assert calls == [
        ("GET", "http://fdm-monster:4000/api/v2/print-jobs/42"),
        ("POST", "http://fdm-monster:4000/api/v2/printer/klipper-voron-1/job/cancel"),
        ("POST", "http://fdm-monster:4000/api/v2/print-jobs/42/set-cancelled"),
    ]

    # 400 on set-cancelled (already marked by printer adapter) is also tolerated,
    # and printer_fdm_id fallback works when fdm_monster_job_id has no colon.
    calls.clear()
    set_cancelled_status["code"] = 400
    asyncio.run(
        adapter.cancel_job(
            "42",
            job_status=JobStatus.PRINTING.value,
            printer_fdm_id="klipper-voron-1",
        )
    )
    assert calls[1] == ("POST", "http://fdm-monster:4000/api/v2/printer/klipper-voron-1/job/cancel")


def test_live_cancel_printing_failure_and_missing_printer_id_raise(monkeypatch: pytest.MonkeyPatch):
    async def mock_get(self, url, **kwargs):  # noqa: ANN001
        req = httpx.Request("GET", url)
        return httpx.Response(403, request=req)

    async def mock_post(self, url, **kwargs):  # noqa: ANN001
        req = httpx.Request("POST", url)
        return httpx.Response(500, json={"message": "Moonraker offline"}, request=req)

    monkeypatch.setattr(httpx.AsyncClient, "get", mock_get)
    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)

    adapter = LiveFdmMonsterAdapter("http://fdm-monster:4000", "fdmm_api_" + ("A" * 43))

    with pytest.raises(FdmMonsterError, match="Moonraker offline"):
        asyncio.run(
            adapter.cancel_job(
                "klipper-voron-1:42",
                job_status=JobStatus.PRINTING.value,
            )
        )

    with pytest.raises(FdmMonsterError, match="missing printer ID"):
        asyncio.run(
            adapter.cancel_job(
                "42",
                job_status=JobStatus.PRINTING.value,
                printer_fdm_id=None,
            )
        )


def test_live_cancel_already_terminal_remote_job_is_noop(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[str, str]] = []

    async def mock_get(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("GET", u))
        return httpx.Response(200, json={"id": 42, "status": "COMPLETED"}, request=httpx.Request("GET", u))

    async def mock_post(self, url, **kwargs):  # noqa: ANN001
        raise AssertionError(f"POST must not be called for terminal job: {url}")

    async def mock_delete(self, url, **kwargs):  # noqa: ANN001
        raise AssertionError(f"DELETE must not be called for terminal job: {url}")

    monkeypatch.setattr(httpx.AsyncClient, "get", mock_get)
    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)
    monkeypatch.setattr(httpx.AsyncClient, "delete", mock_delete)

    adapter = LiveFdmMonsterAdapter("http://fdm-monster:4000", "fdmm_api_" + ("A" * 43))
    asyncio.run(adapter.cancel_job("klipper-voron-1:42", job_status=JobStatus.PRINTING.value))
    assert calls == [("GET", "http://fdm-monster:4000/api/v2/print-jobs/42")]


def test_live_cancel_queued_in_queue_removes_without_aborting_printer(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[str, str]] = []

    async def mock_get(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("GET", u))
        req = httpx.Request("GET", u)
        if u.endswith("/api/v2/print-jobs/88"):
            # Operator key cannot read /print-jobs/:id -> 403
            return httpx.Response(403, request=req)
        if u.endswith("/api/v2/print-queue/klipper-voron-1"):
            return httpx.Response(
                200,
                json={"count": 2, "queue": [{"id": 87}, {"jobId": 88}]},
                request=req,
            )
        raise AssertionError(f"Unexpected GET {u}")

    async def mock_delete(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("DELETE", u))
        req = httpx.Request("DELETE", u)
        if u.endswith("/api/v2/print-queue/klipper-voron-1/88"):
            return httpx.Response(200, json={"removed": True}, request=req)
        raise AssertionError(f"Unexpected DELETE {u}")

    async def mock_post(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("POST", u))
        req = httpx.Request("POST", u)
        if u.endswith("/api/v2/printer/klipper-voron-1/job/cancel"):
            raise AssertionError("Active printer must NOT be cancelled for a queued job")
        if u.endswith("/api/v2/print-jobs/88/set-cancelled"):
            return httpx.Response(403, request=req)
        raise AssertionError(f"Unexpected POST {u}")

    monkeypatch.setattr(httpx.AsyncClient, "get", mock_get)
    monkeypatch.setattr(httpx.AsyncClient, "delete", mock_delete)
    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)

    adapter = LiveFdmMonsterAdapter("http://fdm-monster:4000", "fdmm_api_" + ("A" * 43))
    asyncio.run(adapter.cancel_job("klipper-voron-1:88", job_status=JobStatus.QUEUED.value))

    assert calls == [
        ("GET", "http://fdm-monster:4000/api/v2/print-jobs/88"),
        ("GET", "http://fdm-monster:4000/api/v2/print-queue/klipper-voron-1"),
        ("DELETE", "http://fdm-monster:4000/api/v2/print-queue/klipper-voron-1/88"),
        ("POST", "http://fdm-monster:4000/api/v2/print-jobs/88/set-cancelled"),
    ]


def test_live_cancel_queued_promoted_to_printing_detects_and_cancels_printer(
    monkeypatch: pytest.MonkeyPatch,
):
    calls: list[tuple[str, str]] = []
    mode = {"key_role": "admin"}

    async def mock_get(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("GET", u))
        req = httpx.Request("GET", u)
        if u.endswith("/api/v2/print-jobs/91"):
            if mode["key_role"] == "admin":
                return httpx.Response(200, json={"id": 91, "status": "PRINTING"}, request=req)
            return httpx.Response(403, request=req)
        if u.endswith("/api/v2/print-queue/klipper-voron-1"):
            return httpx.Response(200, json={"count": 0, "queue": []}, request=req)
        if u.endswith("/api/v2/printer/klipper-voron-1/socket"):
            return httpx.Response(
                200,
                json={"notify_status_update": {"payload": {"print_stats": {"state": "printing"}}}},
                request=req,
            )
        raise AssertionError(f"Unexpected GET {u}")

    async def mock_post(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("POST", u))
        req = httpx.Request("POST", u)
        if u.endswith("/api/v2/printer/klipper-voron-1/job/cancel"):
            return httpx.Response(200, json={"message": "Cancelled"}, request=req)
        if u.endswith("/api/v2/print-jobs/91/set-cancelled"):
            code = 200 if mode["key_role"] == "admin" else 403
            return httpx.Response(code, request=req)
        raise AssertionError(f"Unexpected POST {u}")

    async def mock_delete(self, url, **kwargs):  # noqa: ANN001
        raise AssertionError(f"DELETE must not be called when promoted job is PRINTING: {url}")

    monkeypatch.setattr(httpx.AsyncClient, "get", mock_get)
    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)
    monkeypatch.setattr(httpx.AsyncClient, "delete", mock_delete)

    adapter = LiveFdmMonsterAdapter("http://fdm-monster:4000", "fdmm_api_" + ("A" * 43))

    # Case 1: Admin key discovers PRINTING directly from /print-jobs/91
    asyncio.run(adapter.cancel_job("klipper-voron-1:91", job_status=JobStatus.QUEUED.value))
    assert calls == [
        ("GET", "http://fdm-monster:4000/api/v2/print-jobs/91"),
        ("POST", "http://fdm-monster:4000/api/v2/printer/klipper-voron-1/job/cancel"),
        ("POST", "http://fdm-monster:4000/api/v2/print-jobs/91/set-cancelled"),
    ]

    # Case 2: Operator key (403 on /print-jobs/91) checks queue (empty) + socket (printing) -> printer cancel
    calls.clear()
    mode["key_role"] = "operator"
    asyncio.run(adapter.cancel_job("klipper-voron-1:91", job_status=JobStatus.QUEUED.value))
    assert calls == [
        ("GET", "http://fdm-monster:4000/api/v2/print-jobs/91"),
        ("GET", "http://fdm-monster:4000/api/v2/print-queue/klipper-voron-1"),
        ("GET", "http://fdm-monster:4000/api/v2/printer/klipper-voron-1/socket"),
        ("POST", "http://fdm-monster:4000/api/v2/printer/klipper-voron-1/job/cancel"),
        ("POST", "http://fdm-monster:4000/api/v2/print-jobs/91/set-cancelled"),
    ]


def test_live_cancel_queued_delete_failure_and_idle_fallback(monkeypatch: pytest.MonkeyPatch):
    scenario = {"mode": "delete_500"}
    calls: list[tuple[str, str]] = []

    async def mock_get(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("GET", u))
        req = httpx.Request("GET", u)
        if u.endswith("/api/v2/print-jobs/55"):
            return httpx.Response(403, request=req)
        if u.endswith("/api/v2/print-queue/klipper-voron-1"):
            if scenario["mode"] == "delete_500":
                return httpx.Response(200, json={"queue": [{"id": 55}]}, request=req)
            return httpx.Response(200, json={"queue": []}, request=req)
        if u.endswith("/api/v2/printer/klipper-voron-1/socket"):
            return httpx.Response(
                200,
                json={"notify_status_update": {"payload": {"print_stats": {"state": "standby"}}}},
                request=req,
            )
        raise AssertionError(f"Unexpected GET {u}")

    async def mock_delete(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("DELETE", u))
        req = httpx.Request("DELETE", u)
        if scenario["mode"] == "delete_500":
            return httpx.Response(500, json={"message": "Queue error"}, request=req)
        return httpx.Response(404, request=req)

    async def mock_post(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("POST", u))
        req = httpx.Request("POST", u)
        if u.endswith("/api/v2/print-jobs/55/set-cancelled"):
            return httpx.Response(403, request=req)
        raise AssertionError(f"Unexpected POST {u}")

    monkeypatch.setattr(httpx.AsyncClient, "get", mock_get)
    monkeypatch.setattr(httpx.AsyncClient, "delete", mock_delete)
    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)

    adapter = LiveFdmMonsterAdapter("http://fdm-monster:4000", "fdmm_api_" + ("A" * 43))

    # 1) Confirmed in queue -> DELETE failure raises FdmMonsterError
    with pytest.raises(FdmMonsterError, match="Queue error"):
        asyncio.run(adapter.cancel_job("klipper-voron-1:55", job_status=JobStatus.QUEUED.value))

    # 2) Not in queue and socket is idle -> DELETE 404 is ignored + best-effort set-cancelled
    calls.clear()
    scenario["mode"] = "idle_fallback"
    asyncio.run(adapter.cancel_job("klipper-voron-1:55", job_status=JobStatus.QUEUED.value))
    assert calls == [
        ("GET", "http://fdm-monster:4000/api/v2/print-jobs/55"),
        ("GET", "http://fdm-monster:4000/api/v2/print-queue/klipper-voron-1"),
        ("GET", "http://fdm-monster:4000/api/v2/printer/klipper-voron-1/socket"),
        ("DELETE", "http://fdm-monster:4000/api/v2/print-queue/klipper-voron-1/55"),
        ("POST", "http://fdm-monster:4000/api/v2/print-jobs/55/set-cancelled"),
    ]


# ---------------------------------------------------------------------------
# API tests: POST /api/jobs/{job_id}/cancel
# ---------------------------------------------------------------------------


def test_api_cancel_printing_live_mode_success_and_502_rollback(
    dev_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    s_token = _login(dev_client, "2345678", "student123")["access_token"]
    printers = dev_client.get("/api/printers", headers=_auth(s_token)).json()
    voron = next(p for p in printers if p["fdm_monster_id"] == "klipper-voron-1")
    slot = voron["slots"][0]
    remote_pid = voron["fdm_monster_id"]

    _configure_live_mode(voron["id"])
    sliced = _upload_and_slice(dev_client, s_token, voron["id"], slot["id"], filename="active.stl")
    job_id = sliced["id"]

    printer_cancel_mode = {"fail": True}
    cancel_calls: list[tuple[str, str]] = []

    async def mock_get(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        req = httpx.Request("GET", u)
        if u.endswith(f"/api/v2/printer/{remote_pid}/socket"):
            return httpx.Response(
                200,
                json={"notify_status_update": {"payload": {"print_stats": {"state": "standby"}}}},
                request=req,
            )
        if u.endswith("/api/v2/print-jobs/101"):
            cancel_calls.append(("GET", u))
            return httpx.Response(403, request=req)
        raise AssertionError(f"Unexpected GET {u}")

    async def mock_post(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        req = httpx.Request("POST", u)
        if u.endswith("/api/v2/file-storage/upload"):
            return httpx.Response(200, json={"fileStorageId": "fs-101"}, request=req)
        if u.endswith(f"/api/v2/print-queue/{remote_pid}/from-file"):
            return httpx.Response(200, json={"id": 101, "status": "QUEUED"}, request=req)
        if u.endswith(f"/api/v2/print-queue/{remote_pid}/submit/101"):
            return httpx.Response(200, json={"message": "Submitted"}, request=req)
        if u.endswith(f"/api/v2/printer/{remote_pid}/job/cancel"):
            cancel_calls.append(("POST", u))
            if printer_cancel_mode["fail"]:
                return httpx.Response(502, json={"message": "Printer unreachable"}, request=req)
            return httpx.Response(200, json={"message": "Cancelled"}, request=req)
        if u.endswith("/api/v2/print-jobs/101/set-cancelled"):
            cancel_calls.append(("POST", u))
            return httpx.Response(403, request=req)
        raise AssertionError(f"Unexpected POST {u}")

    async def mock_delete(self, url, **kwargs):  # noqa: ANN001
        raise AssertionError(f"DELETE must not be called when cancelling PRINTING job: {url}")

    monkeypatch.setattr(httpx.AsyncClient, "get", mock_get)
    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)
    monkeypatch.setattr(httpx.AsyncClient, "delete", mock_delete)

    r_sub = dev_client.post(f"/api/jobs/{job_id}/submit", headers=_auth(s_token))
    assert r_sub.status_code == 200, r_sub.text
    assert r_sub.json()["status"] == "PRINTING"

    # 1) When FDM Monster /printer/{pid}/job/cancel fails -> 502, local job stays PRINTING
    r_fail = dev_client.post(f"/api/jobs/{job_id}/cancel", headers=_auth(s_token))
    assert r_fail.status_code == 502
    assert r_fail.json()["detail"]["code"] == "FDM_MONSTER_ERROR"

    with database.SessionLocal() as db:
        db_job = db.get(PrintJob, job_id)
        db_printer = db.get(Printer, voron["id"])
        assert db_job is not None and db_job.status == JobStatus.PRINTING.value
        assert db_job.completed_at is None
        assert db_printer is not None and db_printer.status == PrinterStatus.PRINTING.value

    me_still_reserved = dev_client.get("/api/auth/me", headers=_auth(s_token)).json()
    assert me_still_reserved["active_grams_used"] == pytest.approx(sliced["estimated_grams"], abs=0.05)

    # 2) When printer cancel succeeds -> 200 CANCELLED, printer freed to IDLE, grams refunded
    cancel_calls.clear()
    printer_cancel_mode["fail"] = False
    r_ok = dev_client.post(f"/api/jobs/{job_id}/cancel", headers=_auth(s_token))
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["status"] == "CANCELLED"
    assert cancel_calls == [
        ("GET", "http://fdm-monster:4000/api/v2/print-jobs/101"),
        ("POST", f"http://fdm-monster:4000/api/v2/printer/{remote_pid}/job/cancel"),
        ("POST", "http://fdm-monster:4000/api/v2/print-jobs/101/set-cancelled"),
    ]

    with database.SessionLocal() as db:
        db_printer = db.get(Printer, voron["id"])
        assert db_printer is not None and db_printer.status == PrinterStatus.IDLE.value

    me_refunded = dev_client.get("/api/auth/me", headers=_auth(s_token)).json()
    assert me_refunded["active_grams_used"] == 0.0


def test_api_cancel_queued_in_queue_vs_promoted_live_mode(
    dev_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
):
    s_token = _login(dev_client, "2345678", "student123")["access_token"]
    printers = dev_client.get("/api/printers", headers=_auth(s_token)).json()
    voron = next(p for p in printers if p["fdm_monster_id"] == "klipper-voron-1")
    slot = voron["slots"][0]
    remote_pid = voron["fdm_monster_id"]

    _configure_live_mode(voron["id"])
    j1 = _upload_and_slice(dev_client, s_token, voron["id"], slot["id"], filename="q1.stl")
    j2 = _upload_and_slice(dev_client, s_token, voron["id"], slot["id"], filename="q2.stl")

    # Seed DB state as two QUEUED jobs on the printer (e.g. queued behind an active print)
    with database.SessionLocal() as db:
        p_row = db.get(Printer, voron["id"])
        assert p_row is not None
        p_row.status = PrinterStatus.PRINTING.value
        job1 = db.get(PrintJob, j1["id"])
        job2 = db.get(PrintJob, j2["id"])
        assert job1 is not None and job2 is not None
        job1.status = JobStatus.QUEUED.value
        job1.fdm_monster_job_id = f"{remote_pid}:201"
        job2.status = JobStatus.QUEUED.value
        job2.fdm_monster_job_id = f"{remote_pid}:202"
        db.commit()

    calls: list[tuple[str, str]] = []

    async def mock_get(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("GET", u))
        req = httpx.Request("GET", u)
        if u.endswith("/api/v2/print-jobs/201") or u.endswith("/api/v2/print-jobs/202"):
            return httpx.Response(403, request=req)
        if u.endswith(f"/api/v2/print-queue/{remote_pid}"):
            # 201 is still in queue; 202 was promoted to printing and left queue
            return httpx.Response(200, json={"count": 1, "queue": [{"id": 201}]}, request=req)
        if u.endswith(f"/api/v2/printer/{remote_pid}/socket"):
            return httpx.Response(
                200,
                json={"notify_status_update": {"payload": {"print_stats": {"state": "printing"}}}},
                request=req,
            )
        raise AssertionError(f"Unexpected GET {u}")

    async def mock_delete(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("DELETE", u))
        return httpx.Response(200, json={"removed": True}, request=httpx.Request("DELETE", u))

    async def mock_post(self, url, **kwargs):  # noqa: ANN001
        u = str(url)
        calls.append(("POST", u))
        req = httpx.Request("POST", u)
        if u.endswith(f"/api/v2/printer/{remote_pid}/job/cancel"):
            return httpx.Response(200, json={"message": "Cancelled"}, request=req)
        if u.endswith("/set-cancelled"):
            return httpx.Response(403, request=req)
        raise AssertionError(f"Unexpected POST {u}")

    monkeypatch.setattr(httpx.AsyncClient, "get", mock_get)
    monkeypatch.setattr(httpx.AsyncClient, "delete", mock_delete)
    monkeypatch.setattr(httpx.AsyncClient, "post", mock_post)

    # 1) Job 201 is still queued -> DELETE from queue only, active print NOT aborted
    r1 = dev_client.post(f"/api/jobs/{j1['id']}/cancel", headers=_auth(s_token))
    assert r1.status_code == 200, r1.text
    assert r1.json()["status"] == "CANCELLED"
    assert ("DELETE", f"http://fdm-monster:4000/api/v2/print-queue/{remote_pid}/201") in calls
    assert ("POST", f"http://fdm-monster:4000/api/v2/printer/{remote_pid}/job/cancel") not in calls

    # 2) Job 202 was promoted to printing -> detects via empty queue + live socket and cancels printer
    calls.clear()
    r2 = dev_client.post(f"/api/jobs/{j2['id']}/cancel", headers=_auth(s_token))
    assert r2.status_code == 200, r2.text
    assert r2.json()["status"] == "CANCELLED"
    assert ("POST", f"http://fdm-monster:4000/api/v2/printer/{remote_pid}/job/cancel") in calls

    me = dev_client.get("/api/auth/me", headers=_auth(s_token)).json()
    assert me["active_grams_used"] == 0.0


def test_api_cancel_pending_approval_and_mock_mode(dev_client: TestClient):
    s_auth = _login(dev_client, "2345678", "student123")
    s_token = s_auth["access_token"]
    teacher_id = s_auth["user"]["teachers"][0]["id"]
    printers = dev_client.get("/api/printers", headers=_auth(s_token)).json()
    voron = next(p for p in printers if p["fdm_monster_id"] == "klipper-voron-1")
    slot = voron["slots"][0]

    # 1) PENDING_APPROVAL cancel refunds reserved grams
    oversized = dev_client.get("/api/samples/oversized-housing.stl").content
    up = dev_client.post(
        "/api/jobs/upload",
        headers=_auth(s_token),
        files={"file": ("big.stl", oversized, "model/stl")},
        data={"printer_id": str(voron["id"]), "slot_id": str(slot["id"])},
    )
    assert up.status_code == 201
    big_id = up.json()["id"]
    sl = dev_client.post(
        f"/api/jobs/{big_id}/slice?sync=true",
        headers=_auth(s_token),
        json={
            "printer_id": voron["id"],
            "slot_id": slot["id"],
            "pos_x_mm": 0.0,
            "pos_y_mm": 0.0,
            "quat_x": 0.0,
            "quat_y": 0.0,
            "quat_z": 0.0,
            "quat_w": 1.0,
            "scale": 1.0,
            "supports_enabled": True,
        },
    )
    assert sl.status_code == 200
    r_req = dev_client.post(
        f"/api/jobs/{big_id}/request-approval",
        headers=_auth(s_token),
        json={"note": "Big part", "teacher_id": teacher_id},
    )
    assert r_req.status_code == 200
    assert r_req.json()["status"] == "PENDING_APPROVAL"
    assert dev_client.get("/api/auth/me", headers=_auth(s_token)).json()["active_grams_used"] > 0

    r_cancel_pending = dev_client.post(f"/api/jobs/{big_id}/cancel", headers=_auth(s_token))
    assert r_cancel_pending.status_code == 200
    assert r_cancel_pending.json()["status"] == "CANCELLED"
    assert dev_client.get("/api/auth/me", headers=_auth(s_token)).json()["active_grams_used"] == 0.0

    # 2) Mock mode cancel on QUEUED and PRINTING jobs
    small = _upload_and_slice(dev_client, s_token, voron["id"], slot["id"], filename="mock_q.stl")
    r_sub = dev_client.post(f"/api/jobs/{small['id']}/submit", headers=_auth(s_token))
    assert r_sub.status_code == 200
    fdm_id = r_sub.json()["fdm_monster_job_id"]
    assert fdm_id in fdm_monster._MOCK_JOBS

    # Flip job + printer to PRINTING to cover PRINTING cancel in mock mode too
    with database.SessionLocal() as db:
        j_row = db.get(PrintJob, small["id"])
        p_row = db.get(Printer, voron["id"])
        assert j_row is not None and p_row is not None
        j_row.status = JobStatus.PRINTING.value
        p_row.status = PrinterStatus.PRINTING.value
        db.commit()

    r_cancel_mock = dev_client.post(f"/api/jobs/{small['id']}/cancel", headers=_auth(s_token))
    assert r_cancel_mock.status_code == 200
    assert r_cancel_mock.json()["status"] == "CANCELLED"
    assert fdm_monster._MOCK_JOBS[fdm_id]["status"] == "CANCELLED"
    with database.SessionLocal() as db:
        p_row = db.get(Printer, voron["id"])
        assert p_row is not None and p_row.status == PrinterStatus.IDLE.value
    assert dev_client.get("/api/auth/me", headers=_auth(s_token)).json()["active_grams_used"] == 0.0


def test_api_cancel_printing_keeps_printer_printing_when_other_printing_job_exists(
    dev_client: TestClient,
):
    s_token = _login(dev_client, "2345678", "student123")["access_token"]
    printers = dev_client.get("/api/printers", headers=_auth(s_token)).json()
    voron = next(p for p in printers if p["fdm_monster_id"] == "klipper-voron-1")
    slot = voron["slots"][0]

    j1 = _upload_and_slice(dev_client, s_token, voron["id"], slot["id"], filename="p1.stl")
    j2 = _upload_and_slice(dev_client, s_token, voron["id"], slot["id"], filename="p2.stl")

    with database.SessionLocal() as db:
        p_row = db.get(Printer, voron["id"])
        row1 = db.get(PrintJob, j1["id"])
        row2 = db.get(PrintJob, j2["id"])
        assert p_row is not None and row1 is not None and row2 is not None
        p_row.status = PrinterStatus.PRINTING.value
        row1.status = JobStatus.PRINTING.value
        row1.fdm_monster_job_id = "mock-1"
        row2.status = JobStatus.PRINTING.value
        row2.fdm_monster_job_id = "mock-2"
        db.commit()

    r_cancel = dev_client.post(f"/api/jobs/{j1['id']}/cancel", headers=_auth(s_token))
    assert r_cancel.status_code == 200
    assert r_cancel.json()["status"] == "CANCELLED"

    with database.SessionLocal() as db:
        p_row = db.get(Printer, voron["id"])
        assert p_row is not None and p_row.status == PrinterStatus.PRINTING.value
