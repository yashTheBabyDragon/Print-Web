"""FastAPI application for the standalone Print-Web remote OrcaSlicer node."""

from __future__ import annotations

import hmac
import json
import logging
import os
import platform
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import __version__
from app.config import SlicerNodeSettings
from app.registration import RegistrationManager
from app.slicer_runner import (
    InvalidSliceInputError,
    SlicerNodeError,
    SlicerRunner,
    sanitize_filename_stem,
)

logger = logging.getLogger(__name__)

SERVICE_NAME = "print-web-slicer-node"
_UPLOAD_CHUNK_BYTES = 1024 * 1024  # 1 MiB


def _error_response(status_code: int, code: str, message: str, headers: Optional[dict[str, str]] = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": {"code": code, "message": message}},
        headers=headers,
    )


def _validate_auth_startup(settings: SlicerNodeSettings) -> None:
    if settings.slicer_node_allow_unauthenticated:
        return
    if settings.slicer_node_api_token.strip():
        return
    if settings.enrollment_configured:
        return
    raise RuntimeError(
        "Refusing to start unauthenticated slicer node: set SLICER_NODE_API_TOKEN, "
        "configure self-registration (PRINT_WEB_SERVER_URL, SLICER_NODE_ENROLLMENT_TOKEN, "
        "SLICER_NODE_ADVERTISE_URL), or explicitly set SLICER_NODE_ALLOW_UNAUTHENTICATED=true."
    )


def _create_runtime_state(settings: SlicerNodeSettings) -> tuple[SlicerRunner, RegistrationManager, float]:
    resolved_cli = settings.resolve_orca_cli_path()
    runner = SlicerRunner(
        mode=settings.slicer_node_mode,
        cli_path=resolved_cli,
        max_concurrency=settings.slicer_node_max_concurrency,
        require_orca=settings.require_orca,
    )
    runner.refresh_probe()
    reg_manager = RegistrationManager(settings, runner)
    started_at = time.monotonic()
    return runner, reg_manager, started_at


async def _read_upload_bounded(
    upload: UploadFile,
    *,
    remaining_budget: int,
    field_name: str,
) -> bytes:
    """Read an UploadFile in bounded chunks, rejecting payloads over remaining_budget with 413."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > remaining_budget:
            raise SlicerNodeError(
                413,
                "FILE_TOO_LARGE",
                f"Uploaded payload for '{field_name}' exceeds maximum allowed upload limit",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _validate_model_filename(filename: Optional[str]) -> str:
    name = (filename or "").strip()
    lower = name.lower()
    if not name or not (lower.endswith(".3mf") or lower.endswith(".stl")):
        raise InvalidSliceInputError("Field 'model' must be a .3mf or .stl file")
    return name


def _validate_profile_json(raw: bytes, filename: Optional[str], field_name: str) -> bytes:
    if filename is not None and filename.strip() and not filename.strip().lower().endswith(".json"):
        raise InvalidSliceInputError(f"Field '{field_name}' must be a .json profile file")
    if not raw:
        raise InvalidSliceInputError(f"Uploaded profile '{field_name}' is empty")
    try:
        parsed = json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise InvalidSliceInputError(f"Uploaded profile '{field_name}' is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise InvalidSliceInputError(f"Uploaded profile '{field_name}' must contain a JSON object")
    return raw


def get_settings(request: Request) -> SlicerNodeSettings:
    return request.app.state.settings


def get_runner(request: Request) -> SlicerRunner:
    return request.app.state.runner


def require_bearer_auth(
    request: Request,
    authorization: Optional[str] = Header(default=None),
) -> None:
    cfg: SlicerNodeSettings = request.app.state.settings
    expected = cfg.slicer_node_api_token.strip()
    if cfg.slicer_node_allow_unauthenticated and not expected:
        return
    if not expected:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "Node bearer token is not initialized"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not authorization:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "Missing Authorization bearer token"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    scheme, _, provided = authorization.partition(" ")
    if scheme.lower() != "bearer" or not provided:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "Invalid Authorization header format"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not hmac.compare_digest(provided.strip().encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "message": "Invalid bearer token"},
            headers={"WWW-Authenticate": "Bearer"},
        )


def create_app(settings_override: Optional[SlicerNodeSettings] = None) -> FastAPI:
    """Create and configure the slicer-node FastAPI application."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg = settings_override or SlicerNodeSettings()
        _validate_auth_startup(cfg)
        runner, reg_manager, started_at = _create_runtime_state(cfg)
        app.state.settings = cfg
        app.state.runner = runner
        app.state.registration = reg_manager
        app.state.started_at = started_at

        reg_manager.start()
        try:
            yield
        finally:
            await reg_manager.stop()

    application = FastAPI(
        title="Print-Web Remote Slicer Node",
        version=__version__,
        lifespan=lifespan,
    )

    @application.exception_handler(SlicerNodeError)
    async def _handle_slicer_node_error(_request: Request, exc: SlicerNodeError) -> JSONResponse:
        return _error_response(exc.status_code, exc.code, exc.message)

    @application.exception_handler(RequestValidationError)
    async def _handle_validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        details = "; ".join(
            f"{'.'.join(str(loc) for loc in err.get('loc', ()))}: {err.get('msg', 'invalid')}"
            for err in exc.errors()
        )
        return _error_response(422, "INVALID_INPUT", details or "Invalid request payload")

    @application.get("/health")
    async def health(
        request: Request,
        cfg: SlicerNodeSettings = Depends(get_settings),
        runner: SlicerRunner = Depends(get_runner),
    ) -> JSONResponse:
        uptime = round(time.monotonic() - float(request.app.state.started_at), 3)
        healthy = not (cfg.require_orca and not runner.orca_ready)
        payload = {
            "status": "ok" if healthy else "degraded",
            "service": SERVICE_NAME,
            "version": __version__,
            "node_name": cfg.slicer_node_name,
            "mode": cfg.slicer_node_mode,
            "orca_ready": runner.orca_ready,
            "orca_version": runner.orca_version,
            "max_concurrency": runner.max_concurrency,
            "active_slices": runner.active_slices,
            "uptime_seconds": uptime,
        }
        return JSONResponse(status_code=200 if healthy else 503, content=payload)

    @application.get("/api/v1/status", dependencies=[Depends(require_bearer_auth)])
    async def status(
        request: Request,
        cfg: SlicerNodeSettings = Depends(get_settings),
        runner: SlicerRunner = Depends(get_runner),
    ) -> dict:
        uptime = round(time.monotonic() - float(request.app.state.started_at), 3)
        healthy = not (cfg.require_orca and not runner.orca_ready)
        return {
            "status": "ok" if healthy else "degraded",
            "service": SERVICE_NAME,
            "version": __version__,
            "node_name": cfg.slicer_node_name,
            "mode": cfg.slicer_node_mode,
            "orca_ready": runner.orca_ready,
            "orca_version": runner.orca_version,
            "orca_cli_path": runner.cli_path,
            "max_concurrency": runner.max_concurrency,
            "active_slices": runner.active_slices,
            "total_slices_completed": runner.total_slices_completed,
            "total_slices_failed": runner.total_slices_failed,
            "cpu_count": os.cpu_count() or 1,
            "platform": platform.platform(),
            "uptime_seconds": uptime,
        }

    @application.post("/api/v1/slice", dependencies=[Depends(require_bearer_auth)])
    async def slice_endpoint(
        request: Request,
        cfg: SlicerNodeSettings = Depends(get_settings),
        runner: SlicerRunner = Depends(get_runner),
        model: UploadFile = File(...),
        machine_profile: Optional[UploadFile] = File(default=None),
        process_profile: Optional[UploadFile] = File(default=None),
        filament_profiles: Optional[list[UploadFile]] = File(default=None),
        timeout_seconds: Optional[int] = Form(default=None),
    ) -> Response:
        model_filename = _validate_model_filename(model.filename)
        effective_timeout = (
            cfg.slicer_node_default_timeout
            if timeout_seconds is None
            else max(10, min(600, int(timeout_seconds)))
        )

        max_bytes = cfg.max_upload_bytes
        content_length_raw = request.headers.get("content-length")
        if content_length_raw is not None:
            try:
                content_length = int(content_length_raw)
            except ValueError:
                content_length = 0
            # Allow up to 2 MiB multipart boundary/header overhead over max_bytes before fast-failing
            if content_length > max_bytes + 2 * 1024 * 1024:
                raise SlicerNodeError(
                    413,
                    "FILE_TOO_LARGE",
                    f"Request payload exceeds {cfg.slicer_node_max_upload_mb} MiB limit",
                )

        remaining_budget = max_bytes
        model_bytes = await _read_upload_bounded(
            model, remaining_budget=remaining_budget, field_name="model"
        )
        if not model_bytes:
            raise InvalidSliceInputError("Uploaded model file is empty")
        remaining_budget -= len(model_bytes)

        machine_bytes: Optional[bytes] = None
        if machine_profile is not None:
            raw = await _read_upload_bounded(
                machine_profile, remaining_budget=remaining_budget, field_name="machine_profile"
            )
            machine_bytes = _validate_profile_json(raw, machine_profile.filename, "machine_profile")
            remaining_budget -= len(machine_bytes)

        process_bytes: Optional[bytes] = None
        if process_profile is not None:
            raw = await _read_upload_bounded(
                process_profile, remaining_budget=remaining_budget, field_name="process_profile"
            )
            process_bytes = _validate_profile_json(raw, process_profile.filename, "process_profile")
            remaining_budget -= len(process_bytes)

        filament_bytes_list: list[bytes] = []
        for idx, fil_upload in enumerate(filament_profiles or []):
            raw = await _read_upload_bounded(
                fil_upload,
                remaining_budget=remaining_budget,
                field_name=f"filament_profiles[{idx}]",
            )
            validated = _validate_profile_json(raw, fil_upload.filename, f"filament_profiles[{idx}]")
            filament_bytes_list.append(validated)
            remaining_budget -= len(validated)

        gcode_bytes, gcode_filename, duration_ms = await runner.slice_model(
            model_bytes=model_bytes,
            model_filename=model_filename,
            machine_profile_bytes=machine_bytes,
            process_profile_bytes=process_bytes,
            filament_profiles_bytes=filament_bytes_list,
            timeout_seconds=effective_timeout,
        )

        safe_gcode_name = f"{sanitize_filename_stem(gcode_filename, 'output')}.gcode"
        safe_node_name = cfg.slicer_node_name.replace("\r", "").replace("\n", "")
        safe_orca_version = (runner.orca_version or "").replace("\r", "").replace("\n", "")

        return Response(
            content=gcode_bytes,
            media_type="application/octet-stream",
            headers={
                "X-Slice-Duration-Ms": str(duration_ms),
                "X-Slicer-Node-Name": safe_node_name,
                "X-Orca-Version": safe_orca_version,
                "X-Gcode-Filename": safe_gcode_name,
            },
        )

    return application


app = create_app()
