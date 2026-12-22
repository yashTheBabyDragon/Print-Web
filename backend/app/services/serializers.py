"""ORM-to-Pydantic serialization helpers."""

from __future__ import annotations

import json
from datetime import timezone
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from app.models import (
    JobStatus,
    PrintJob,
    Printer,
    PrinterSlot,
    SlicerEnrollmentToken,
    SlicerNode,
    SystemSettings,
    User,
    utcnow,
)
from app.schemas import (
    AdminPrinterOut,
    BoundingBoxOut,
    JobDetail,
    JobPartOut,
    JobUsedFilamentOut,
    PrinterOut,
    PrinterSlotOut,
    SlicerEnrollmentTokenOut,
    SlicerNodeOut,
    SystemSettingsOut,
)
from app.services.budget import compute_budget_check
from app.services.remote_slicer import mask_slicer_token
from app.services.slice_queue import slice_queue


def serialize_slot(slot: PrinterSlot) -> PrinterSlotOut:
    filament = slot.filament
    return PrinterSlotOut(
        id=slot.id,
        slot_index=slot.slot_index,
        label=slot.label,
        filament_id=slot.filament_id,
        filament_name=filament.name if filament else None,
        material=filament.material if filament else None,
        color_hex=filament.color_hex if filament else None,
        is_loaded=slot.is_loaded,
    )


def _parse_json_or_default(raw: Optional[str], default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def serialize_printer(printer: Printer) -> PrinterOut:
    fdm_id = str(printer.fdm_monster_id or "")
    raw_bed_status = str(getattr(printer, "bed_check_status", "unknown") or "unknown")
    bed_status = raw_bed_status if raw_bed_status in ("unknown", "clear", "obstructed", "error") else "unknown"
    return PrinterOut(
        id=printer.id,
        name=printer.display_name or printer.name,
        fdm_monster_id=fdm_id,
        printer_type=printer.printer_type,
        status=printer.status,
        queue_count=printer.queue_count,
        bed_x_mm=printer.bed_x_mm,
        bed_y_mm=printer.bed_y_mm,
        bed_z_mm=printer.bed_z_mm,
        mmu_slots_count=printer.mmu_slots_count,
        has_mmu=printer.mmu_slots_count > 1,
        is_manual=bool(getattr(printer, "is_manual", False)),
        is_fdm_linked=bool(fdm_id) and not fdm_id.startswith("manual-"),
        bed_check_enabled=bool(getattr(printer, "bed_check_enabled", False)),
        bed_check_status=bed_status,  # type: ignore[arg-type]
        bed_check_confidence=getattr(printer, "bed_check_confidence", None),
        bed_check_obstruction_score=getattr(printer, "bed_check_obstruction_score", None),
        bed_check_last_checked_at=getattr(printer, "bed_check_last_checked_at", None),
        bed_check_last_error=getattr(printer, "bed_check_last_error", None),
        slots=[serialize_slot(s) for s in sorted(printer.slots, key=lambda x: x.slot_index)],
    )


def serialize_admin_printer(printer: Printer) -> AdminPrinterOut:
    base = serialize_printer(printer)
    auth_type = str(getattr(printer, "camera_auth_type", "none") or "none")
    if auth_type not in ("none", "basic", "bearer", "header"):
        auth_type = "none"
    bed_type = str(getattr(printer, "bed_check_bed_type", "auto") or "auto")
    if bed_type not in ("auto", "smooth", "textured", "grid"):
        bed_type = "auto"
    ref_path = getattr(printer, "bed_check_reference_image_path", None)
    has_ref = bool(ref_path and Path(ref_path).is_file())
    roi_parsed = _parse_json_or_default(getattr(printer, "bed_check_roi_json", None), None)
    zones_parsed = _parse_json_or_default(getattr(printer, "bed_check_exclusion_zones_json", None), [])
    if not isinstance(zones_parsed, list):
        zones_parsed = []
    return AdminPrinterOut(
        **base.model_dump(),
        display_name=printer.display_name,
        is_enabled=printer.is_enabled,
        machine_profile_id=printer.machine_profile_id,
        process_profile_id=printer.process_profile_id,
        filament_api_printer_id=printer.filament_api_printer_id,
        camera_snapshot_url=getattr(printer, "camera_snapshot_url", None),
        camera_auth_type=auth_type,  # type: ignore[arg-type]
        camera_auth_username=getattr(printer, "camera_auth_username", None),
        has_camera_auth_secret=bool(getattr(printer, "camera_auth_secret", None)),
        camera_auth_header_name=getattr(printer, "camera_auth_header_name", None),
        bed_check_roi=roi_parsed if isinstance(roi_parsed, list) else None,
        bed_check_exclusion_zones=zones_parsed,
        bed_check_sensitivity=float(getattr(printer, "bed_check_sensitivity", 0.5) or 0.5),
        bed_check_bed_type=bed_type,  # type: ignore[arg-type]
        has_bed_check_reference_image=has_ref,
    )


def _bbox_out(
    min_x: float,
    max_x: float,
    min_y: float,
    max_y: float,
    min_z: float,
    max_z: float,
) -> BoundingBoxOut:
    return BoundingBoxOut(
        min_x=min_x,
        max_x=max_x,
        min_y=min_y,
        max_y=max_y,
        min_z=min_z,
        max_z=max_z,
        size_x_mm=round(max_x - min_x, 3),
        size_y_mm=round(max_y - min_y, 3),
        size_z_mm=round(max_z - min_z, 3),
    )


def serialize_job(
    db: Session,
    job: PrintJob,
    sys_settings: Optional[SystemSettings] = None,
) -> JobDetail:
    filament = job.filament or (job.slot.filament if job.slot else None)
    budget_check = None
    if job.estimated_grams is not None and job.estimated_minutes is not None:
        budget_check = compute_budget_check(
            db=db,
            user=job.user,
            estimated_grams=job.estimated_grams,
            estimated_minutes=job.estimated_minutes,
            sys_settings=sys_settings,
            exclude_job_id=job.id,
        )

    teacher_name = None
    if job.teacher_id is not None:
        teacher = job.teacher if job.teacher is not None else db.get(User, job.teacher_id)
        teacher_name = teacher.name if teacher else None

    queue_pos: Optional[int] = None
    if job.status in (JobStatus.SLICING_QUEUED.value, JobStatus.SLICING.value):
        pos = slice_queue.get_position(job.id)
        if pos is not None:
            queue_pos = pos
        elif job.status == JobStatus.SLICING.value:
            queue_pos = 0

    job_bbox = _bbox_out(
        job.bbox_min_x,
        job.bbox_max_x,
        job.bbox_min_y,
        job.bbox_max_y,
        job.bbox_min_z,
        job.bbox_max_z,
    )

    serialized_parts: list[JobPartOut] = []
    raw_parts = sorted(list(getattr(job, "parts", []) or []), key=lambda p: (p.sort_order, p.id))
    for part in raw_parts:
        p_slot = part.slot
        p_fil = part.filament or (p_slot.filament if p_slot else None)
        serialized_parts.append(
            JobPartOut(
                id=part.id,
                sort_order=part.sort_order,
                name=part.name,
                original_filename=part.original_filename,
                mesh_url=f"/api/jobs/{job.id}/parts/{part.id}/mesh",
                slot_id=part.slot_id,
                slot_index=p_slot.slot_index if p_slot else 1,
                slot_label=p_slot.label if p_slot else "",
                filament_id=p_fil.id if p_fil else None,
                filament_name=p_fil.name if p_fil else None,
                filament_material=p_fil.material if p_fil else None,
                filament_color_hex=p_fil.color_hex if p_fil else None,
                pos_x_mm=part.pos_x_mm,
                pos_y_mm=part.pos_y_mm,
                quat_x=part.quat_x,
                quat_y=part.quat_y,
                quat_z=part.quat_z,
                quat_w=part.quat_w,
                scale=part.scale,
                bbox=_bbox_out(
                    part.bbox_min_x,
                    part.bbox_max_x,
                    part.bbox_min_y,
                    part.bbox_max_y,
                    part.bbox_min_z,
                    part.bbox_max_z,
                ),
            )
        )

    if not serialized_parts:
        serialized_parts.append(
            JobPartOut(
                id=job.id,
                sort_order=0,
                name=Path(job.original_filename).stem or "model",
                original_filename=job.original_filename,
                mesh_url=f"/api/jobs/{job.id}/mesh",
                slot_id=job.slot_id,
                slot_index=job.slot.slot_index if job.slot else 1,
                slot_label=job.slot.label if job.slot else "",
                filament_id=filament.id if filament else None,
                filament_name=filament.name if filament else None,
                filament_material=filament.material if filament else None,
                filament_color_hex=filament.color_hex if filament else None,
                pos_x_mm=job.pos_x_mm,
                pos_y_mm=job.pos_y_mm,
                quat_x=job.quat_x,
                quat_y=job.quat_y,
                quat_z=job.quat_z,
                quat_w=job.quat_w,
                scale=job.scale,
                bbox=job_bbox,
            )
        )

    used_by_slot: dict[int, JobUsedFilamentOut] = {}
    for sp in serialized_parts:
        if sp.slot_id not in used_by_slot:
            used_by_slot[sp.slot_id] = JobUsedFilamentOut(
                slot_id=sp.slot_id,
                slot_index=sp.slot_index,
                slot_label=sp.slot_label,
                filament_id=sp.filament_id,
                filament_name=sp.filament_name,
                material=sp.filament_material,
                color_hex=sp.filament_color_hex,
            )
    used_filaments = sorted(used_by_slot.values(), key=lambda f: (f.slot_index, f.slot_id))
    part_count = len(serialized_parts)
    is_multicolor = len(used_filaments) >= 2
    first_filename = serialized_parts[0].original_filename or job.original_filename
    display_filename = f"{first_filename} (+{part_count - 1})" if part_count > 1 else first_filename

    return JobDetail(
        id=job.id,
        user_id=job.user_id,
        user_da=job.user.da if job.user else None,
        user_name=job.user.name if job.user else None,
        teacher_id=job.teacher_id,
        teacher_name=teacher_name,
        printer_id=job.printer_id,
        printer_name=job.printer.display_name if job.printer else "",
        slot_id=job.slot_id,
        slot_index=job.slot.slot_index if job.slot else 1,
        slot_label=job.slot.label if job.slot else "",
        filament_id=filament.id if filament else None,
        filament_name=filament.name if filament else None,
        filament_material=filament.material if filament else None,
        filament_color_hex=filament.color_hex if filament else None,
        status=job.status,
        original_filename=display_filename,
        oriented_mesh_url=f"/api/jobs/{job.id}/mesh",
        gcode_filename=job.gcode_filename,
        gcode_url=f"/api/jobs/{job.id}/gcode" if job.sliced_output_path else None,
        pos_x_mm=job.pos_x_mm,
        pos_y_mm=job.pos_y_mm,
        quat_x=job.quat_x,
        quat_y=job.quat_y,
        quat_z=job.quat_z,
        quat_w=job.quat_w,
        scale=job.scale,
        bbox=job_bbox,
        parts=serialized_parts,
        part_count=part_count,
        is_multicolor=is_multicolor,
        used_filaments=used_filaments,
        estimated_grams=job.estimated_grams,
        estimated_minutes=job.estimated_minutes,
        layer_count=job.layer_count,
        supports_enabled=job.supports_enabled,
        budget_check=budget_check,
        student_note=job.student_note,
        admin_note=job.admin_note,
        slice_error=job.slice_error,
        slice_queue_position=queue_pos,
        fdm_monster_job_id=job.fdm_monster_job_id,
        created_at=job.created_at,
        updated_at=job.updated_at,
        submitted_at=job.submitted_at,
        completed_at=job.completed_at,
    )


def serialize_settings(sys_settings: SystemSettings) -> SystemSettingsOut:
    from app.config import settings

    raw_key = sys_settings.fdm_monster_api_key or ""
    masked = ("*" * max(4, len(raw_key) - 4) + raw_key[-4:]) if raw_key else ""
    fdm_mode = sys_settings.fdm_monster_mode if settings.dev_seed else "live"
    slicer_mode = sys_settings.slicer_mode if settings.dev_seed else "orcaslicer"
    return SystemSettingsOut(
        default_max_active_grams=sys_settings.default_max_active_grams,
        enforce_duration_limit=sys_settings.enforce_duration_limit,
        default_max_print_minutes=sys_settings.default_max_print_minutes,
        allow_multiple_jobs_within_budget=sys_settings.allow_multiple_jobs_within_budget,
        max_upload_mb=sys_settings.max_upload_mb,
        fdm_monster_mode=fdm_mode,  # type: ignore[arg-type]
        fdm_monster_url=sys_settings.fdm_monster_url,
        fdm_monster_api_key=masked,
        has_fdm_monster_api_key=bool(raw_key),
        slicer_mode=slicer_mode,  # type: ignore[arg-type]
        orca_cli_path=sys_settings.orca_cli_path,
        max_concurrent_slices=max(1, min(4, int(getattr(sys_settings, "max_concurrent_slices", 2) or 2))),
        remote_slicing_mode=getattr(sys_settings, "remote_slicing_mode", "local") or "local",  # type: ignore[arg-type]
        filament_api_enabled=sys_settings.filament_api_enabled,
        filament_api_url=sys_settings.filament_api_url,
        bed_check_enabled=bool(getattr(sys_settings, "bed_check_enabled", False)),
        bed_check_url=str(getattr(sys_settings, "bed_check_url", "http://bedcheck-cv:8000") or "http://bedcheck-cv:8000"),
        bed_check_fail_closed=bool(getattr(sys_settings, "bed_check_fail_closed", True)),
        bed_check_poll_interval_seconds=max(15, int(getattr(sys_settings, "bed_check_poll_interval_seconds", 60) or 60)),
    )


def serialize_slicer_node(node: SlicerNode) -> SlicerNodeOut:
    raw_token = node.api_token or ""
    status_val = node.status if node.status in ("online", "degraded", "offline", "unknown") else "unknown"
    return SlicerNodeOut(
        id=node.id,
        name=node.name,
        base_url=node.base_url,
        api_token_masked=mask_slicer_token(raw_token),
        has_api_token=bool(raw_token),
        is_enabled=bool(node.is_enabled),
        max_concurrency=int(node.max_concurrency),
        priority=int(node.priority),
        status=status_val,  # type: ignore[arg-type]
        orca_version=node.orca_version,
        node_version=node.node_version,
        active_slices=int(node.active_slices or 0),
        last_seen_at=node.last_seen_at,
        last_error=node.last_error,
        created_at=node.created_at,
        updated_at=node.updated_at,
    )


def serialize_enrollment_token(tok: SlicerEnrollmentToken) -> SlicerEnrollmentTokenOut:
    now = utcnow()
    exp = tok.expires_at
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    is_expired = exp is not None and exp <= now
    is_exhausted = tok.max_uses is not None and tok.uses_count >= tok.max_uses
    is_revoked = tok.revoked_at is not None
    is_active = not (is_revoked or is_expired or is_exhausted)
    return SlicerEnrollmentTokenOut(
        id=tok.id,
        label=tok.label,
        token_prefix=tok.token_prefix,
        max_uses=tok.max_uses,
        uses_count=int(tok.uses_count or 0),
        expires_at=tok.expires_at,
        revoked_at=tok.revoked_at,
        is_active=is_active,
        created_at=tok.created_at,
    )
