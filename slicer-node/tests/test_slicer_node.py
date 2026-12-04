"""Unit and integration tests for the standalone remote OrcaSlicer node."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
import zipfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import SlicerNodeSettings
from app.main import create_app
from app.registration import RegistrationManager, ensure_node_api_token
from app.slicer_runner import SlicerRunner, validate_orca_cli_path


def _auth_headers(token: str = "test-secret-token") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_gcode_3mf_bytes(inner_name: str = "Metadata/plate_1.gcode", gcode_text: str = "G28\nG1 X1 Y1\n") -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(inner_name, gcode_text)
    return buf.getvalue()


def test_fail_closed_startup_without_token_or_enrollment():
    cfg = SlicerNodeSettings(
        slicer_node_mode="mock",
        slicer_node_api_token="",
        slicer_node_allow_unauthenticated=False,
    )
    app = create_app(cfg)
    with pytest.raises(RuntimeError, match="Refusing to start unauthenticated"):
        with TestClient(app):
            pass


def test_allow_unauthenticated_startup_when_explicitly_enabled():
    cfg = SlicerNodeSettings(
        slicer_node_name="unauth-dev-node",
        slicer_node_mode="mock",
        slicer_node_api_token="",
        slicer_node_allow_unauthenticated=True,
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 200
        r_status = client.get("/api/v1/status")
        assert r_status.status_code == 200
        assert r_status.json()["node_name"] == "unauth-dev-node"


def test_bearer_auth_constant_time_rejection_and_success():
    cfg = SlicerNodeSettings(
        slicer_node_name="auth-node",
        slicer_node_mode="mock",
        slicer_node_api_token="top-secret-token-123",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        # /health is unauthenticated
        assert client.get("/health").status_code == 200

        # Missing auth -> 401 UNAUTHORIZED
        r_missing = client.get("/api/v1/status")
        assert r_missing.status_code == 401
        assert r_missing.json()["detail"]["code"] == "UNAUTHORIZED"

        # Wrong token -> 401 UNAUTHORIZED
        r_wrong = client.get("/api/v1/status", headers=_auth_headers("wrong-token"))
        assert r_wrong.status_code == 401
        assert r_wrong.json()["detail"]["code"] == "UNAUTHORIZED"

        # Wrong scheme -> 401 UNAUTHORIZED
        r_scheme = client.get("/api/v1/status", headers={"Authorization": "Basic dXNlcjpwYXNz"})
        assert r_scheme.status_code == 401
        assert r_scheme.json()["detail"]["code"] == "UNAUTHORIZED"

        # Slice missing auth -> 401
        r_slice_unauth = client.post(
            "/api/v1/slice",
            files={"model": ("cube.stl", b"solid cube\nendsolid cube\n", "application/octet-stream")},
        )
        assert r_slice_unauth.status_code == 401
        assert r_slice_unauth.json()["detail"]["code"] == "UNAUTHORIZED"

        # Valid token -> 200
        r_ok = client.get("/api/v1/status", headers=_auth_headers("top-secret-token-123"))
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["status"] == "ok"
        assert body["service"] == "print-web-slicer-node"
        assert body["version"] == "1.0.0"
        assert body["node_name"] == "auth-node"
        assert body["mode"] == "mock"
        assert body["orca_ready"] is True
        assert body["max_concurrency"] == 2
        assert body["active_slices"] == 0
        assert body["total_slices_completed"] == 0
        assert body["total_slices_failed"] == 0
        assert isinstance(body["cpu_count"], int) and body["cpu_count"] >= 1
        assert isinstance(body["platform"], str) and len(body["platform"]) > 0
        assert isinstance(body["uptime_seconds"], float)


def test_health_returns_503_when_require_orca_and_probe_fails(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "app.slicer_runner.probe_orcaslicer",
        lambda cli_path=None: (False, None, "OrcaSlicer binary not found"),
    )
    cfg = SlicerNodeSettings(
        slicer_node_name="no-orca-node",
        slicer_node_mode="orcaslicer",
        slicer_node_require_orca=True,
        slicer_node_api_token="secret",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        r_health = client.get("/health")
        assert r_health.status_code == 503
        data = r_health.json()
        assert data["status"] == "degraded"
        assert data["orca_ready"] is False
        assert data["orca_version"] is None

        r_slice = client.post(
            "/api/v1/slice",
            headers=_auth_headers("secret"),
            files={"model": ("part.stl", b"solid p\nendsolid p\n", "application/octet-stream")},
        )
        assert r_slice.status_code == 503
        assert r_slice.json()["detail"]["code"] == "ORCA_UNAVAILABLE"


def test_slice_mock_mode_stl_and_3mf_with_profiles():
    cfg = SlicerNodeSettings(
        slicer_node_name="mock-worker-1",
        slicer_node_mode="mock",
        slicer_node_api_token="mock-token",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        machine_json = json.dumps({"name": "Voron 2.4"}).encode("utf-8")
        process_json = json.dumps({"layer_height": "0.2"}).encode("utf-8")
        fil_1 = json.dumps({"filament_type": ["PLA"]}).encode("utf-8")
        fil_2 = json.dumps({"filament_type": ["PETG"]}).encode("utf-8")

        resp = client.post(
            "/api/v1/slice",
            headers=_auth_headers("mock-token"),
            files=[
                ("model", ("benchy_v2.3mf", b"PK\x03\x04mock3mfdata", "application/octet-stream")),
                ("machine_profile", ("machine.json", machine_json, "application/json")),
                ("process_profile", ("process.json", process_json, "application/json")),
                ("filament_profiles", ("fil1.json", fil_1, "application/json")),
                ("filament_profiles", ("fil2.json", fil_2, "application/json")),
            ],
            data={"timeout_seconds": "9999"},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/octet-stream")
        assert int(resp.headers["X-Slice-Duration-Ms"]) >= 1
        assert resp.headers["X-Slicer-Node-Name"] == "mock-worker-1"
        assert resp.headers["X-Orca-Version"] == "mock"
        assert resp.headers["X-Gcode-Filename"] == "benchy_v2.gcode"

        text = resp.content.decode("utf-8")
        assert "; total filament used [g] = 12.34" in text
        assert "; estimated printing time (normal mode) = 25m 0s" in text
        assert "; total layers count = 60" in text
        assert "G90\nM83\nG28\nG1 X10 Y10 E0.5\nM84\n" in text

        status = client.get("/api/v1/status", headers=_auth_headers("mock-token")).json()
        assert status["total_slices_completed"] == 1
        assert status["total_slices_failed"] == 0
        assert status["active_slices"] == 0


def test_slice_invalid_inputs_return_422():
    cfg = SlicerNodeSettings(
        slicer_node_mode="mock",
        slicer_node_api_token="tok",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        # Bad extension
        r_ext = client.post(
            "/api/v1/slice",
            headers=_auth_headers("tok"),
            files={"model": ("model.obj", b"v 0 0 0", "application/octet-stream")},
        )
        assert r_ext.status_code == 422
        assert r_ext.json()["detail"]["code"] == "INVALID_INPUT"

        # Empty model
        r_empty = client.post(
            "/api/v1/slice",
            headers=_auth_headers("tok"),
            files={"model": ("model.stl", b"", "application/octet-stream")},
        )
        assert r_empty.status_code == 422
        assert r_empty.json()["detail"]["code"] == "INVALID_INPUT"

        # Invalid JSON profile
        r_bad_json = client.post(
            "/api/v1/slice",
            headers=_auth_headers("tok"),
            files=[
                ("model", ("model.stl", b"solid x\nendsolid x\n", "application/octet-stream")),
                ("machine_profile", ("machine.json", b"{not-json", "application/json")),
            ],
        )
        assert r_bad_json.status_code == 422
        assert r_bad_json.json()["detail"]["code"] == "INVALID_INPUT"


def test_slice_orcaslicer_subprocess_gcode_and_gcode_3mf_and_errors(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "app.slicer_runner.probe_orcaslicer",
        lambda cli_path=None: (True, "2.3.0", "OrcaSlicer CLI ready (2.3.0)"),
    )

    captured_cmds: list[list[str]] = []
    captured_filament_contents: list[list[str]] = []

    def fake_run_gcode(cmd, cwd=None, capture_output=True, text=True, timeout=180):
        captured_cmds.append(list(cmd))
        fil_idx = cmd.index("--load-filaments") + 1
        fil_paths = [Path(p) for p in cmd[fil_idx].split(";")]
        captured_filament_contents.append([p.read_text(encoding="utf-8") for p in fil_paths])

        out_dir = Path(cmd[cmd.index("--outputdir") + 1])
        (out_dir / "part_plate_1.gcode").write_bytes(
            b"; total filament used [g] = 4.56\nG28\nM84\n"
        )
        return SimpleNamespace(returncode=0, stdout="Sliced ok", stderr="")

    monkeypatch.setattr("app.slicer_runner.subprocess.run", fake_run_gcode)

    cfg = SlicerNodeSettings(
        slicer_node_name="orca-node-1",
        slicer_node_mode="orcaslicer",
        orca_cli_path="/usr/local/bin/orca-slicer-headless",
        slicer_node_api_token="orca-tok",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        r1 = client.post(
            "/api/v1/slice",
            headers=_auth_headers("orca-tok"),
            files=[
                ("model", ("bracket.stl", b"solid b\nendsolid b\n", "application/octet-stream")),
                ("machine_profile", ("m.json", b'{"printer":"p1"}', "application/json")),
                ("process_profile", ("p.json", b'{"layer":"0.2"}', "application/json")),
                ("filament_profiles", ("f1.json", b'{"slot":1}', "application/json")),
                ("filament_profiles", ("f2.json", b'{"slot":2}', "application/json")),
            ],
            data={"timeout_seconds": "45"},
        )
        assert r1.status_code == 200
        assert r1.content == b"; total filament used [g] = 4.56\nG28\nM84\n"
        assert r1.headers["X-Orca-Version"] == "2.3.0"
        assert r1.headers["X-Gcode-Filename"] == "part_plate_1.gcode"

        cmd = captured_cmds[0]
        assert cmd[0] == "/usr/local/bin/orca-slicer-headless"
        assert "--allow-newer-file" in cmd
        assert "--orient" in cmd and cmd[cmd.index("--orient") + 1] == "0"
        assert "--arrange" in cmd and cmd[cmd.index("--arrange") + 1] == "0"
        assert "--load-settings" in cmd
        assert len(cmd[cmd.index("--load-settings") + 1].split(";")) == 2
        assert captured_filament_contents[0] == ['{"slot":1}', '{"slot":2}']
        assert cmd[-3] == "--slice" and cmd[-2] == "0"
        assert cmd[-1].endswith("bracket.stl")

        # Now test .gcode.3mf extraction
        def fake_run_gcode_3mf(cmd, cwd=None, capture_output=True, text=True, timeout=180):
            out_dir = Path(cmd[cmd.index("--outputdir") + 1])
            (out_dir / "plate.gcode.3mf").write_bytes(
                _make_gcode_3mf_bytes("Metadata/plate_1.gcode", "; from 3mf\nG28\n")
            )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr("app.slicer_runner.subprocess.run", fake_run_gcode_3mf)
        r2 = client.post(
            "/api/v1/slice",
            headers=_auth_headers("orca-tok"),
            files={"model": ("gear.3mf", b"PK\x03\x04gear", "application/octet-stream")},
        )
        assert r2.status_code == 200
        assert r2.content == b"; from 3mf\nG28\n"
        assert r2.headers["X-Gcode-Filename"] == "plate_1.gcode"

        # Now test timeout -> 504 SLICE_TIMEOUT
        def fake_timeout(cmd, cwd=None, capture_output=True, text=True, timeout=180):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

        monkeypatch.setattr("app.slicer_runner.subprocess.run", fake_timeout)
        r3 = client.post(
            "/api/v1/slice",
            headers=_auth_headers("orca-tok"),
            files={"model": ("slow.stl", b"solid s\nendsolid s\n", "application/octet-stream")},
            data={"timeout_seconds": "10"},
        )
        assert r3.status_code == 504
        assert r3.json()["detail"]["code"] == "SLICE_TIMEOUT"

        # Now test non-zero exit -> 500 SLICE_FAILED
        def fake_fail(cmd, cwd=None, capture_output=True, text=True, timeout=180):
            return SimpleNamespace(returncode=2, stdout="", stderr="invalid mesh geometry")

        monkeypatch.setattr("app.slicer_runner.subprocess.run", fake_fail)
        r4 = client.post(
            "/api/v1/slice",
            headers=_auth_headers("orca-tok"),
            files={"model": ("bad.stl", b"solid bad\nendsolid bad\n", "application/octet-stream")},
        )
        assert r4.status_code == 500
        assert r4.json()["detail"]["code"] == "SLICE_FAILED"
        assert "invalid mesh geometry" in r4.json()["detail"]["message"]

        st = client.get("/api/v1/status", headers=_auth_headers("orca-tok")).json()
        assert st["total_slices_completed"] == 2
        assert st["total_slices_failed"] == 2


def test_upload_limit_returns_413():
    cfg = SlicerNodeSettings(
        slicer_node_mode="mock",
        slicer_node_api_token="tok413",
        slicer_node_max_upload_mb=1,
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        oversized = b"x" * (1024 * 1024 + 1024)
        resp = client.post(
            "/api/v1/slice",
            headers=_auth_headers("tok413"),
            files={"model": ("huge.stl", oversized, "application/octet-stream")},
        )
        assert resp.status_code == 413
        assert resp.json()["detail"]["code"] == "FILE_TOO_LARGE"


@pytest.mark.anyio
async def test_concurrency_limit_returns_503_node_busy():
    runner = SlicerRunner(
        mode="mock",
        max_concurrency=1,
        require_orca=False,
        acquire_timeout_seconds=0.02,
    )
    runner.refresh_probe()

    # Hold the single concurrency slot synchronously via _run in a slow thread
    orig_mock = None
    import app.slicer_runner as sr_mod

    orig_mock = sr_mod.build_mock_gcode

    def slow_mock(model_filename: str):
        time.sleep(0.25)
        return orig_mock(model_filename)

    sr_mod.build_mock_gcode = slow_mock
    try:
        t1 = asyncio.create_task(runner.slice_model(model_bytes=b"solid 1", model_filename="a.stl"))
        await asyncio.sleep(0.03)
        with pytest.raises(Exception) as exc_info:
            await runner.slice_model(model_bytes=b"solid 2", model_filename="b.stl")
        assert getattr(exc_info.value, "status_code", None) == 503
        assert getattr(exc_info.value, "code", None) == "NODE_BUSY"
        gcode, name, _ms = await t1
        assert name == "a.gcode"
        assert b"G90" in gcode
    finally:
        sr_mod.build_mock_gcode = orig_mock


def test_validate_orca_cli_path_allowlist():
    assert validate_orca_cli_path("/usr/local/bin/orca-slicer-headless") == "/usr/local/bin/orca-slicer-headless"
    assert validate_orca_cli_path(r"C:\Program Files\OrcaSlicer\orca-slicer.exe")
    assert validate_orca_cli_path("/opt/orcaslicer-builtin/AppRun") == "/opt/orcaslicer-builtin/AppRun"

    with pytest.raises(ValueError):
        validate_orca_cli_path("/bin/sh")
    with pytest.raises(ValueError):
        validate_orca_cli_path("/opt/other/AppRun")
    with pytest.raises(ValueError):
        validate_orca_cli_path("/usr/local/bin/orca-slicer\n--evil")


@pytest.mark.anyio
async def test_registration_and_heartbeat_with_token_persistence(tmp_path: Path):
    token_file = tmp_path / "node_token"
    cfg = SlicerNodeSettings(
        slicer_node_name="reg-node-1",
        slicer_node_mode="mock",
        slicer_node_api_token="",
        slicer_node_token_file=str(token_file),
        print_web_server_url="https://printweb.example.com",
        slicer_node_enrollment_token="enroll-secret",
        slicer_node_advertise_url="http://10.0.0.42:8090",
        slicer_node_priority=50,
        slicer_node_heartbeat_seconds=15,
    )

    generated = ensure_node_api_token(cfg)
    assert generated.startswith("pwsn_")
    assert token_file.read_text(encoding="utf-8").strip() == generated

    # Reloading on restart reuses persisted token
    cfg_restarted = SlicerNodeSettings(
        slicer_node_name="reg-node-1",
        slicer_node_mode="mock",
        slicer_node_api_token="",
        slicer_node_token_file=str(token_file),
        print_web_server_url="https://printweb.example.com",
        slicer_node_enrollment_token="enroll-secret",
        slicer_node_advertise_url="http://10.0.0.42:8090",
    )
    assert ensure_node_api_token(cfg_restarted) == generated

    runner = SlicerRunner(mode="mock", max_concurrency=4, require_orca=False)
    runner.refresh_probe()

    seen_requests: list[tuple[str, str, dict]] = []
    reg_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal reg_attempts
        body = json.loads(request.content.decode("utf-8"))
        seen_requests.append((request.url.path, request.headers.get("authorization", ""), body))
        if request.url.path == "/api/slicer-nodes/register":
            reg_attempts += 1
            if reg_attempts == 1:
                return httpx.Response(503, json={"detail": "booting"})
            return httpx.Response(
                200,
                json={
                    "node_id": 7,
                    "name": "reg-node-1",
                    "status": "online",
                    "heartbeat_interval_seconds": 5,
                },
            )
        if request.url.path == "/api/slicer-nodes/7/heartbeat":
            return httpx.Response(200, json={"ok": True, "node_id": 7, "is_enabled": True})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    manager = RegistrationManager(
        cfg,
        runner,
        client_factory=lambda: httpx.AsyncClient(transport=transport),
        initial_backoff_seconds=0.05,
        max_backoff_seconds=0.1,
    )

    async with httpx.AsyncClient(transport=transport) as client:
        # First attempt fails 503, second succeeds
        with pytest.raises(httpx.HTTPStatusError):
            await manager.register_once(client)
        reg_resp = await manager.register_once(client)
        assert reg_resp["node_id"] == 7
        assert manager.node_id == 7
        assert manager.heartbeat_interval_seconds == 5

        hb_resp = await manager.send_heartbeat(client)
        assert hb_resp == {"ok": True, "node_id": 7, "is_enabled": True}

    assert seen_requests[1][0] == "/api/slicer-nodes/register"
    assert seen_requests[1][1] == "Bearer enroll-secret"
    assert seen_requests[1][2] == {
        "name": "reg-node-1",
        "base_url": "http://10.0.0.42:8090",
        "api_token": generated,
        "max_concurrency": 4,
        "priority": 50,
        "orca_version": "mock",
        "node_version": "1.0.0",
    }
    assert seen_requests[2][0] == "/api/slicer-nodes/7/heartbeat"
    assert seen_requests[2][1] == f"Bearer {generated}"
    assert seen_requests[2][2] == {
        "status": "online",
        "orca_version": "mock",
        "node_version": "1.0.0",
        "active_slices": 0,
        "max_concurrency": 4,
    }


def test_settings_clamping():
    cfg = SlicerNodeSettings(
        slicer_node_max_concurrency=99,
        slicer_node_default_timeout=1,
        slicer_node_max_upload_mb=5000,
        slicer_node_mode="mock",
    )
    assert cfg.slicer_node_max_concurrency == 16
    assert cfg.slicer_node_default_timeout == 10
    assert cfg.slicer_node_max_upload_mb == 1024
    assert cfg.require_orca is False


def test_enrollment_startup_generates_token_synchronously(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    token_file = tmp_path / "persisted_token"
    cfg = SlicerNodeSettings(
        slicer_node_name="enrolled-node",
        slicer_node_mode="mock",
        slicer_node_api_token="",
        slicer_node_token_file=str(token_file),
        print_web_server_url="http://127.0.0.1:9",
        slicer_node_enrollment_token="enroll-123",
        slicer_node_advertise_url="http://127.0.0.1:8090",
    )

    async def noop_loop(self):
        await asyncio.sleep(0)

    monkeypatch.setattr(RegistrationManager, "run_loop", noop_loop)
    app = create_app(cfg)
    with TestClient(app) as client:
        assert cfg.slicer_node_api_token.startswith("pwsn_")
        assert token_file.read_text(encoding="utf-8").strip() == cfg.slicer_node_api_token
        r_unauth = client.get("/api/v1/status")
        assert r_unauth.status_code == 401
        r_auth = client.get("/api/v1/status", headers=_auth_headers(cfg.slicer_node_api_token))
        assert r_auth.status_code == 200
        assert r_auth.json()["node_name"] == "enrolled-node"

