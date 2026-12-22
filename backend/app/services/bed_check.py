"""BedCheckCV HTTP client, camera snapshot fetcher, pre-print gate, and background poller.

Integrates with https://github.com/weegeeday/BedCheckCV:
- GET /health
- POST /check
"""

from __future__ import annotations

import base64
import json
import logging
from datetime import timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    BedCheckLog,
    Printer,
    PrinterStatus,
    SystemSettings,
    User,
    utcnow,
)
from app.permissions import Permission, has_permission
from app.schemas import (
    BedCheckHealthOut,
    BedCheckObstructionOut,
    BedCheckResultOut,
)

logger = logging.getLogger(__name__)

MAX_SNAPSHOT_BYTES = 15 * 1024 * 1024  # 15 MiB cap
_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"


class BedCheckError(Exception):
    """Raised when fetching a camera snapshot or calling BedCheckCV fails."""


def validate_camera_snapshot_url(url: str) -> str:
    """Validate that a camera snapshot URL uses http or https with a host."""
    cleaned = (url or "").strip()
    if not cleaned:
        return ""
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Camera snapshot URL must start with http:// or https:// and include a host.")
    return cleaned


def _validate_point(pt: Any, label: str) -> list[float]:
    if not isinstance(pt, (list, tuple)) or len(pt) != 2:
        raise ValueError(f"{label} points must have exactly 2 coordinates [x, y].")
    x, y = float(pt[0]), float(pt[1])
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        raise ValueError(f"{label} coordinates must be normalized in [0.0, 1.0].")
    return [round(x, 6), round(y, 6)]


def validate_roi(roi: Any) -> list[list[float]]:
    """Validate a 4-point normalized ROI quadrilateral."""
    if not isinstance(roi, list) or len(roi) != 4:
        raise ValueError("ROI must contain exactly 4 [x, y] points.")
    return [_validate_point(pt, "roi") for pt in roi]


def validate_exclusion_zones(zones: Any) -> list[list[list[float]]]:
    """Validate a list of normalized exclusion polygons (each >= 3 points)."""
    if zones is None:
        return []
    if not isinstance(zones, list):
        raise ValueError("Exclusion zones must be a list of polygons.")
    result: list[list[list[float]]] = []
    for idx, poly in enumerate(zones):
        if not isinstance(poly, list) or len(poly) < 3:
            raise ValueError(f"Exclusion zone #{idx + 1} must have at least 3 [x, y] points.")
        result.append([_validate_point(pt, f"exclusion_zones[{idx}]") for pt in poly])
    return result


def get_reference_image_dir() -> Path:
    """Return directory storing empty-bed reference images for printers."""
    ref_dir = Path(settings.data_dir) / "bed_references"
    ref_dir.mkdir(parents=True, exist_ok=True)
    return ref_dir


def save_reference_image(printer: Printer, image_bytes: bytes, content_type: str = "image/jpeg") -> Path:
    """Persist an empty-bed reference image for a printer and update its path."""
    ext = ".jpg"
    ct = (content_type or "").lower()
    if "png" in ct:
        ext = ".png"
    elif "webp" in ct:
        ext = ".webp"

    # Remove old reference file if extension changed
    if printer.bed_check_reference_image_path:
        old_path = Path(printer.bed_check_reference_image_path)
        if old_path.is_file():
            try:
                old_path.unlink()
            except OSError:
                pass

    dest = get_reference_image_dir() / f"printer_{printer.id}_reference{ext}"
    dest.write_bytes(image_bytes)
    printer.bed_check_reference_image_path = str(dest)
    return dest


def delete_reference_image(printer: Printer) -> bool:
    """Delete a printer's stored empty-bed reference image if present."""
    removed = False
    if printer.bed_check_reference_image_path:
        old_path = Path(printer.bed_check_reference_image_path)
        if old_path.is_file():
            try:
                old_path.unlink()
                removed = True
            except OSError:
                pass
    printer.bed_check_reference_image_path = None
    return removed


def _build_camera_request_kwargs(printer: Printer) -> dict[str, Any]:
    """Build httpx auth/headers kwargs for a printer's camera snapshot request."""
    auth_type = str(getattr(printer, "camera_auth_type", "none") or "none").lower()
    username = (getattr(printer, "camera_auth_username", None) or "").strip()
    secret = (getattr(printer, "camera_auth_secret", None) or "").strip()
    header_name = (getattr(printer, "camera_auth_header_name", None) or "").strip()

    headers: dict[str, str] = {"Accept": "image/jpeg, image/png, image/webp, image/*;q=0.8"}
    kwargs: dict[str, Any] = {"headers": headers}

    if auth_type == "basic" and (username or secret):
        kwargs["auth"] = httpx.BasicAuth(username=username, password=secret)
    elif auth_type == "bearer" and secret:
        headers["Authorization"] = f"Bearer {secret}"
    elif auth_type == "header" and secret:
        headers[header_name or "X-Api-Key"] = secret

    return kwargs


async def fetch_camera_snapshot(printer: Printer, timeout: float = 8.0) -> tuple[bytes, str]:
    """Fetch a single camera frame (JPEG/PNG/WebP) from a printer's snapshot URL."""
    url = (getattr(printer, "camera_snapshot_url", None) or "").strip()
    if not url:
        raise BedCheckError("Camera snapshot URL is not configured for this printer.")
    try:
        url = validate_camera_snapshot_url(url)
    except ValueError as exc:
        raise BedCheckError(str(exc)) from exc

    req_kwargs = _build_camera_request_kwargs(printer)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream("GET", url, **req_kwargs) as resp:
                resp.raise_for_status()
                content_type = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip().lower()

                # Gracefully extract first JPEG frame if the user pointed to an MJPEG stream
                if "multipart/x-mixed-replace" in content_type:
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        buf.extend(chunk)
                        soi = buf.find(_JPEG_SOI)
                        if soi != -1:
                            eoi = buf.find(_JPEG_EOI, soi + 2)
                            if eoi != -1:
                                return bytes(buf[soi : eoi + 2]), "image/jpeg"
                        if len(buf) > MAX_SNAPSHOT_BYTES:
                            raise BedCheckError("MJPEG stream did not yield a complete JPEG frame within 15 MB.")
                    raise BedCheckError("Camera stream ended before a complete JPEG frame was received.")

                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > MAX_SNAPSHOT_BYTES:
                        raise BedCheckError("Camera snapshot exceeded maximum allowed size (15 MB).")

                if not buf:
                    raise BedCheckError("Camera returned an empty response.")

                if not content_type.startswith("image/"):
                    # Infer from magic bytes if server returned application/octet-stream
                    if buf.startswith(_JPEG_SOI):
                        content_type = "image/jpeg"
                    elif buf.startswith(b"\x89PNG\r\n\x1a\n"):
                        content_type = "image/png"
                    elif buf[:4] == b"RIFF" and buf[8:12] == b"WEBP":
                        content_type = "image/webp"
                    else:
                        raise BedCheckError(f"Camera URL did not return an image (Content-Type: {content_type}).")

                return bytes(buf), content_type
    except BedCheckError:
        raise
    except httpx.HTTPStatusError as exc:
        raise BedCheckError(f"Camera snapshot failed with HTTP {exc.response.status_code}.") from exc
    except Exception as exc:
        raise BedCheckError(f"Failed to fetch camera snapshot: {exc}") from exc


def _to_data_url(raw_bytes: bytes, content_type: str = "image/jpeg") -> str:
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    return f"data:{content_type};base64,{b64}"


def _ensure_data_url(b64_or_uri: Optional[str], content_type: str = "image/jpeg") -> Optional[str]:
    if not b64_or_uri:
        return None
    cleaned = b64_or_uri.strip()
    if not cleaned:
        return None
    if cleaned.startswith("data:"):
        return cleaned
    return f"data:{content_type};base64,{cleaned}"


class BedCheckCvClient:
    """Async HTTP client for the BedCheckCV FastAPI microservice."""

    def __init__(self, base_url: str, timeout: float = 15.0) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.timeout = timeout

    async def check_health(self) -> BedCheckHealthOut:
        """Query GET /health on BedCheckCV."""
        if not self.base_url:
            return BedCheckHealthOut(ok=False, status="error", error="BedCheckCV URL is not configured")
        try:
            async with httpx.AsyncClient(timeout=min(self.timeout, 6.0)) as client:
                resp = await client.get(f"{self.base_url}/health")
                resp.raise_for_status()
                data = resp.json()
                status_str = str(data.get("status", "unknown"))
                opencv_ver = data.get("opencv_version") or data.get("cv2_version")
                return BedCheckHealthOut(
                    ok=status_str.lower() == "ok",
                    status=status_str,
                    opencv_version=str(opencv_ver) if opencv_ver is not None else None,
                )
        except Exception as exc:
            return BedCheckHealthOut(ok=False, status="error", error=str(exc))

    async def check_bed(
        self,
        *,
        image_bytes: bytes,
        roi: list[list[float]],
        sensitivity: float = 0.5,
        bed_type: str = "auto",
        exclusion_zones: Optional[list[list[list[float]]]] = None,
        reference_image_bytes: Optional[bytes] = None,
        debug: bool = False,
    ) -> dict[str, Any]:
        """Call POST /check on BedCheckCV with JSON payload."""
        if not self.base_url:
            raise BedCheckError("BedCheckCV URL is not configured.")

        payload: dict[str, Any] = {
            "image_base64": base64.b64encode(image_bytes).decode("ascii"),
            "roi": roi,
            "sensitivity": float(sensitivity),
            "bed_type": bed_type or "auto",
            "debug": bool(debug),
        }
        if exclusion_zones:
            payload["exclusion_zones"] = exclusion_zones
        if reference_image_bytes:
            payload["reference_image_base64"] = base64.b64encode(reference_image_bytes).decode("ascii")

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(f"{self.base_url}/check", json=payload)
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict) or "is_clear" not in data:
                    raise BedCheckError("BedCheckCV returned an unexpected response payload.")
                return data
        except BedCheckError:
            raise
        except httpx.HTTPStatusError as exc:
            detail_msg = ""
            try:
                err_json = exc.response.json()
                if isinstance(err_json, dict) and err_json.get("detail"):
                    detail_msg = f" — {err_json['detail']}"
            except Exception:
                pass
            raise BedCheckError(f"BedCheckCV returned HTTP {exc.response.status_code}{detail_msg}") from exc
        except Exception as exc:
            raise BedCheckError(f"Failed to contact BedCheckCV: {exc}") from exc


def _load_printer_roi(printer: Printer) -> Optional[list[list[float]]]:
    raw = getattr(printer, "bed_check_roi_json", None)
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return validate_roi(parsed)
    except Exception:
        return None


def _load_printer_exclusion_zones(printer: Printer) -> list[list[list[float]]]:
    raw = getattr(printer, "bed_check_exclusion_zones_json", None)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return validate_exclusion_zones(parsed)
    except Exception:
        return []


def _persist_bed_check_outcome(
    db: Session,
    printer: Printer,
    *,
    result: BedCheckResultOut,
    trigger: str,
    user_id: Optional[int] = None,
    job_id: Optional[int] = None,
) -> None:
    printer.bed_check_status = result.status
    printer.bed_check_confidence = result.confidence
    printer.bed_check_obstruction_score = result.obstruction_score
    printer.bed_check_last_checked_at = result.checked_at
    printer.bed_check_last_error = result.error

    db.add(
        BedCheckLog(
            printer_id=printer.id,
            job_id=job_id,
            user_id=user_id,
            trigger=trigger,
            status=result.status,
            is_clear=result.is_clear,
            confidence=result.confidence,
            obstruction_score=result.obstruction_score,
            obstruction_count=len(result.obstructions),
            error=result.error,
            created_at=result.checked_at,
        )
    )
    db.commit()


def record_bed_check_override(
    db: Session,
    printer: Printer,
    *,
    staff_user: User,
    job_id: Optional[int] = None,
    trigger: str = "override",
) -> None:
    """Record a staff override of a bed check gate in the audit log."""
    now = utcnow()
    db.add(
        BedCheckLog(
            printer_id=printer.id,
            job_id=job_id,
            user_id=staff_user.id,
            overridden_by_id=staff_user.id,
            trigger=trigger,
            status="overridden",
            is_clear=None,
            confidence=printer.bed_check_confidence,
            obstruction_score=printer.bed_check_obstruction_score,
            obstruction_count=0,
            error=printer.bed_check_last_error,
            created_at=now,
        )
    )
    db.commit()


async def run_printer_bed_check(
    db: Session,
    printer: Printer,
    sys_settings: SystemSettings,
    *,
    trigger: str = "manual",
    user_id: Optional[int] = None,
    job_id: Optional[int] = None,
    roi_override: Optional[list[list[float]]] = None,
    exclusion_zones_override: Optional[list[list[list[float]]]] = None,
    sensitivity_override: Optional[float] = None,
    bed_type_override: Optional[str] = None,
    debug: bool = False,
    use_reference_image: bool = True,
    persist_state: bool = True,
    include_snapshot_data_url: bool = False,
) -> BedCheckResultOut:
    """Capture a live camera snapshot and evaluate bed clearness via BedCheckCV."""
    now = utcnow()
    printer_name = printer.display_name or printer.name

    roi = roi_override if roi_override is not None else _load_printer_roi(printer)
    if roi is None:
        err_result = BedCheckResultOut(
            printer_id=printer.id,
            printer_name=printer_name,
            status="error",
            is_clear=None,
            checked_at=now,
            error="Bed check ROI polygon is not configured for this printer.",
        )
        if persist_state:
            _persist_bed_check_outcome(db, printer, result=err_result, trigger=trigger, user_id=user_id, job_id=job_id)
        return err_result

    zones = (
        exclusion_zones_override
        if exclusion_zones_override is not None
        else _load_printer_exclusion_zones(printer)
    )
    sensitivity = (
        float(sensitivity_override)
        if sensitivity_override is not None
        else float(getattr(printer, "bed_check_sensitivity", 0.5) or 0.5)
    )
    bed_type = bed_type_override or str(getattr(printer, "bed_check_bed_type", "auto") or "auto")

    snapshot_data_url: Optional[str] = None
    try:
        image_bytes, content_type = await fetch_camera_snapshot(printer)
        if include_snapshot_data_url:
            snapshot_data_url = _to_data_url(image_bytes, content_type)
    except BedCheckError as exc:
        err_result = BedCheckResultOut(
            printer_id=printer.id,
            printer_name=printer_name,
            status="error",
            is_clear=None,
            checked_at=now,
            error=str(exc),
        )
        if persist_state:
            _persist_bed_check_outcome(db, printer, result=err_result, trigger=trigger, user_id=user_id, job_id=job_id)
        return err_result

    ref_bytes: Optional[bytes] = None
    if use_reference_image and printer.bed_check_reference_image_path:
        ref_path = Path(printer.bed_check_reference_image_path)
        if ref_path.is_file():
            try:
                ref_bytes = ref_path.read_bytes()
            except OSError as exc:
                logger.warning("Failed to read reference image %s: %s", ref_path, exc)

    client = BedCheckCvClient(base_url=sys_settings.bed_check_url)
    try:
        data = await client.check_bed(
            image_bytes=image_bytes,
            roi=roi,
            sensitivity=sensitivity,
            bed_type=bed_type,
            exclusion_zones=zones if zones else None,
            reference_image_bytes=ref_bytes,
            debug=debug,
        )
    except BedCheckError as exc:
        err_result = BedCheckResultOut(
            printer_id=printer.id,
            printer_name=printer_name,
            status="error",
            is_clear=None,
            checked_at=now,
            error=str(exc),
            snapshot_data_url=snapshot_data_url,
        )
        if persist_state:
            _persist_bed_check_outcome(db, printer, result=err_result, trigger=trigger, user_id=user_id, job_id=job_id)
        return err_result

    is_clear = bool(data.get("is_clear"))
    confidence = float(data["confidence"]) if data.get("confidence") is not None else None
    obstruction_score = float(data["obstruction_score"]) if data.get("obstruction_score") is not None else None

    obstructions: list[BedCheckObstructionOut] = []
    for raw_obs in data.get("obstructions") or []:
        if isinstance(raw_obs, dict):
            obstructions.append(
                BedCheckObstructionOut(
                    bbox_normalized=[float(v) for v in (raw_obs.get("bbox_normalized") or [])],
                    bbox_warped=[int(v) for v in (raw_obs.get("bbox_warped") or [])],
                    area_ratio=float(raw_obs.get("area_ratio", 0.0)),
                    score=float(raw_obs.get("score", 0.0)),
                )
            )

    debug_overlay_data_url: Optional[str] = None
    debug_info: Optional[dict] = None
    raw_debug = data.get("debug")
    if isinstance(raw_debug, dict):
        debug_info = {k: v for k, v in raw_debug.items() if k != "debug_image_base64"}
        debug_overlay_data_url = _ensure_data_url(raw_debug.get("debug_image_base64"), "image/jpeg")

    result = BedCheckResultOut(
        printer_id=printer.id,
        printer_name=printer_name,
        status="clear" if is_clear else "obstructed",
        is_clear=is_clear,
        confidence=confidence,
        obstruction_score=obstruction_score,
        obstructions=obstructions,
        checked_at=now,
        error=None,
        snapshot_data_url=snapshot_data_url,
        debug_overlay_data_url=debug_overlay_data_url,
        debug_info=debug_info,
    )
    if persist_state:
        _persist_bed_check_outcome(db, printer, result=result, trigger=trigger, user_id=user_id, job_id=job_id)
    return result


async def enforce_bed_check_for_print(
    db: Session,
    printer: Optional[Printer],
    sys_settings: SystemSettings,
    *,
    trigger: str,
    actor: User,
    job_id: Optional[int] = None,
    override_bed_check: bool = False,
) -> Optional[BedCheckResultOut]:
    """Run the pre-print bed check gate before sending a job to an idle printer.

    Raises HTTPException(409) with structured `bed_check` payload (including annotated
    snapshot and `can_override`) when the bed is obstructed or check fails in fail-closed mode.
    """
    if printer is None:
        return None
    if not getattr(sys_settings, "bed_check_enabled", False):
        return None
    if not getattr(printer, "bed_check_enabled", False):
        return None

    can_override = has_permission(actor, Permission.PRINTERS_OVERRIDE_BED_CHECK)
    if override_bed_check:
        if not can_override:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "code": "FORBIDDEN",
                    "message": "Permission 'printers:override_bed_check' is required to override a bed check.",
                    "required_permission": Permission.PRINTERS_OVERRIDE_BED_CHECK.value,
                },
            )
        record_bed_check_override(
            db,
            printer,
            staff_user=actor,
            job_id=job_id,
            trigger=f"{trigger}_override",
        )
        return None

    result = await run_printer_bed_check(
        db,
        printer,
        sys_settings,
        trigger=trigger,
        user_id=actor.id,
        job_id=job_id,
        debug=True,
        persist_state=True,
        include_snapshot_data_url=True,
    )

    if result.status == "clear":
        return result

    if result.status == "obstructed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "BED_NOT_CLEAR",
                "message": "Print bed appears to be obstructed. Clear the build plate and try again.",
                "bed_check": result.model_dump(mode="json"),
                "can_override": can_override,
            },
        )

    # Error path (camera or BedCheckCV unreachable / misconfigured)
    if getattr(sys_settings, "bed_check_fail_closed", True):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "BED_CHECK_UNAVAILABLE",
                "message": result.error or "Bed check could not be completed and fail-closed mode is enabled.",
                "bed_check": result.model_dump(mode="json"),
                "can_override": can_override,
            },
        )

    logger.warning(
        "Bed check failed for printer %s (%s) in fail-open mode; allowing print: %s",
        printer.id,
        printer.display_name,
        result.error,
    )
    return result


async def poll_bed_checks_once(db: Session) -> int:
    """Background poller tick to check idle printers with bed check enabled."""
    sys_settings = db.get(SystemSettings, 1)
    if sys_settings is None or not getattr(sys_settings, "bed_check_enabled", False):
        return 0
    if not (getattr(sys_settings, "bed_check_url", "") or "").strip():
        return 0

    interval = max(15, int(getattr(sys_settings, "bed_check_poll_interval_seconds", 60) or 60))
    now = utcnow()

    printers = list(
        db.scalars(
            select(Printer)
            .where(
                Printer.is_enabled.is_(True),
                Printer.bed_check_enabled.is_(True),
                Printer.status == PrinterStatus.IDLE.value,
                Printer.camera_snapshot_url.is_not(None),
                Printer.bed_check_roi_json.is_not(None),
            )
            .order_by(Printer.id.asc())
        )
    )

    checked_count = 0
    for printer in printers:
        last_at = printer.bed_check_last_checked_at
        if last_at is not None:
            if last_at.tzinfo is None:
                last_at = last_at.replace(tzinfo=timezone.utc)
            if (now - last_at).total_seconds() < interval:
                continue
        try:
            await run_printer_bed_check(
                db,
                printer,
                sys_settings,
                trigger="poll",
                debug=False,
                persist_state=True,
                include_snapshot_data_url=False,
            )
            checked_count += 1
        except Exception as exc:
            logger.warning("Bed check poll failed for printer %s: %s", printer.display_name, exc)

    return checked_count
