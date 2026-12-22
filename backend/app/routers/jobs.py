"""Student job upload, 3D transform/slice, submit, approval request, and cancel routes (/api/jobs)."""

from __future__ import annotations

import asyncio
import re
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
import trimesh

from app.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.permissions import Permission, has_permission, require_permission
from app.models import (
    ClassEnrollment,
    DRAFT_STATUSES,
    JobStatus,
    PrintJob,
    PrintJobPart,
    Printer,
    PrinterSlot,
    PrinterStatus,
    SystemSettings,
    TeacherClass,
    User,
    utcnow,
)
from app.schemas import (
    ArrangeJobRequest,
    ClonePartRequest,
    DeletePartResponse,
    JobDetail,
    MyJobsResponse,
    PartTransformSync,
    RequestApprovalBody,
    SliceQueueStatsOut,
    SubmitJobRequest,
    TransformPayload,
)
from app.services.arrange import ArrangePartInput, arrange_parts_2d, rotate_quat_z_90
from app.services.bed_check import enforce_bed_check_for_print
from app.services.budget import (
    build_user_summary,
    compute_budget_check,
    get_system_settings,
)
from app.services.drafts import (
    delete_job_with_files,
    delete_user_drafts,
    purge_expired_drafts,
    unlink_unreferenced_job_files,
)
from app.services.fdm_monster import FdmMonsterError, LiveFdmMonsterAdapter, get_fdm_adapter
from app.services.filament_api import sync_printer_filament
from app.services.notifications import notify_job_completed
from app.services.profiles import read_upload_bounded
from app.services.serializers import serialize_job
from app.services.slice_queue import SliceQueueFullError, SliceTask, slice_queue
from app.services import slicer as slicer_service
from app.services.slicer import (
    BoundsResult,
    MockTrimeshSlicer,
    OutOfBoundsError,
    SlicerError,
    _merge_bounds,
    _validate_bed_bounds,
    run_auto_orient_with_preview,
)

router = APIRouter(prefix="/api/jobs", tags=["jobs"])

_SAFE_PATH_TOKEN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_EDITABLE_JOB_STATUSES: tuple[str, ...] = (
    JobStatus.DRAFT.value,
    JobStatus.SLICED.value,
    JobStatus.SLICE_FAILED.value,
    JobStatus.REJECTED.value,
)


def _fetch_job_by_id(db: Session, job_id: int) -> PrintJob:
    job = db.scalar(
        select(PrintJob)
        .where(PrintJob.id == job_id)
        .options(
            selectinload(PrintJob.user),
            selectinload(PrintJob.teacher),
            selectinload(PrintJob.printer).selectinload(Printer.machine_profile),
            selectinload(PrintJob.printer).selectinload(Printer.process_profile),
            selectinload(PrintJob.slot).selectinload(PrinterSlot.filament),
            selectinload(PrintJob.filament),
            selectinload(PrintJob.parts).selectinload(PrintJobPart.slot).selectinload(PrinterSlot.filament),
            selectinload(PrintJob.parts).selectinload(PrintJobPart.filament),
        )
    )
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "JOB_NOT_FOUND", "message": "Print job not found"},
        )
    return job


def _load_job_for_owner(db: Session, job_id: int, user: User) -> PrintJob:
    job = _fetch_job_by_id(db, job_id)
    if job.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "FORBIDDEN", "message": "Only the job owner can perform this action"},
        )
    return job


def _load_job_for_read(db: Session, job_id: int, user: User) -> PrintJob:
    job = _fetch_job_by_id(db, job_id)
    can_access = (
        job.user_id == user.id
        or has_permission(user, Permission.APPROVALS_JOBS_ALL)
        or (has_permission(user, Permission.APPROVALS_JOBS_OWN) and job.teacher_id == user.id)
    )
    if not can_access:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "FORBIDDEN", "message": "You do not have access to this job"},
        )
    return job


def _validate_printer_and_slot(db: Session, printer_id: int, slot_id: int) -> tuple[Printer, PrinterSlot]:
    printer = db.scalar(
        select(Printer)
        .where(Printer.id == printer_id)
        .options(
            selectinload(Printer.machine_profile),
            selectinload(Printer.process_profile),
        )
    )
    if printer is None or not printer.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRINTER_NOT_FOUND", "message": "Printer not found or disabled"},
        )

    slot = db.scalar(
        select(PrinterSlot)
        .where(PrinterSlot.id == slot_id, PrinterSlot.printer_id == printer.id)
        .options(
            selectinload(PrinterSlot.filament),
        )
    )
    if slot is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_SLOT", "message": "Selected slot does not belong to the selected printer"},
        )
    return printer, slot


def _ensure_job_editable(job: PrintJob, message: str) -> None:
    if job.status not in _EDITABLE_JOB_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "INVALID_JOB_STATE", "message": message},
        )


def _ensure_materialized_parts(db: Session, job: PrintJob) -> list[PrintJobPart]:
    """Ensure legacy 0-part jobs have an explicit PrintJobPart row before multi-part operations."""
    if job.parts:
        return list(job.parts)
    part = PrintJobPart(
        job_id=job.id,
        sort_order=0,
        name=Path(job.original_filename).stem or "model",
        original_filename=job.original_filename,
        original_stl_path=job.original_stl_path,
        oriented_stl_path=job.oriented_stl_path,
        preview_stl_path=job.preview_stl_path,
        slot_id=job.slot_id,
        filament_id=job.filament_id,
        pos_x_mm=job.pos_x_mm,
        pos_y_mm=job.pos_y_mm,
        quat_x=job.quat_x,
        quat_y=job.quat_y,
        quat_z=job.quat_z,
        quat_w=job.quat_w,
        scale=job.scale,
        bbox_min_x=job.bbox_min_x,
        bbox_max_x=job.bbox_max_x,
        bbox_min_y=job.bbox_min_y,
        bbox_max_y=job.bbox_max_y,
        bbox_min_z=job.bbox_min_z,
        bbox_max_z=job.bbox_max_z,
    )
    db.add(part)
    job.parts.append(part)
    db.flush()
    return [part]


def _remap_parts_to_printer(db: Session, job: PrintJob, target_printer: Printer, fallback_slot: PrinterSlot) -> None:
    """Remap all job part slots onto `target_printer` matching slot_index where possible."""
    target_slots = list(
        db.scalars(
            select(PrinterSlot)
            .where(PrinterSlot.printer_id == target_printer.id)
            .options(selectinload(PrinterSlot.filament))
            .order_by(PrinterSlot.slot_index.asc())
        )
    )
    by_index = {s.slot_index: s for s in target_slots}
    for part in job.parts:
        old_idx = part.slot.slot_index if part.slot else 1
        cand = by_index.get(old_idx)
        chosen = cand if (cand is not None and cand.is_loaded) else fallback_slot
        part.slot_id = chosen.id
        part.filament_id = chosen.filament_id


def _sync_parts_transforms(
    db: Session,
    job: PrintJob,
    printer: Printer,
    parts_payload: Optional[list[PartTransformSync]],
) -> None:
    if not parts_payload:
        return
    parts_by_id = {p.id: p for p in job.parts}
    slots_by_id = {
        s.id: s
        for s in db.scalars(
            select(PrinterSlot)
            .where(PrinterSlot.printer_id == printer.id)
            .options(selectinload(PrinterSlot.filament))
        )
    }
    for item in parts_payload:
        part = parts_by_id.get(item.part_id)
        if part is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_PART", "message": f"Part {item.part_id} does not belong to this job"},
            )
        if item.slot_id is not None:
            target_slot = slots_by_id.get(item.slot_id)
            if target_slot is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_SLOT", "message": "Selected slot does not belong to the selected printer"},
                )
            part.slot_id = target_slot.id
            part.filament_id = target_slot.filament_id
        part.pos_x_mm = item.pos_x_mm
        part.pos_y_mm = item.pos_y_mm
        part.quat_x = item.quat_x
        part.quat_y = item.quat_y
        part.quat_z = item.quat_z
        part.quat_w = item.quat_w
        part.scale = item.scale


def _recompute_part_bounds(
    part: PrintJobPart,
    geom: MockTrimeshSlicer,
    mesh: Optional[trimesh.Trimesh] = None,
) -> BoundsResult:
    _, bounds = geom.apply_transform(
        oriented_stl_path=Path(part.oriented_stl_path),
        pos_x_mm=part.pos_x_mm,
        pos_y_mm=part.pos_y_mm,
        quat_x=part.quat_x,
        quat_y=part.quat_y,
        quat_z=part.quat_z,
        quat_w=part.quat_w,
        scale=part.scale,
        mesh=mesh,
    )
    part.bbox_min_x = bounds.min_x
    part.bbox_max_x = bounds.max_x
    part.bbox_min_y = bounds.min_y
    part.bbox_max_y = bounds.max_y
    part.bbox_min_z = bounds.min_z
    part.bbox_max_z = bounds.max_z
    return bounds


def _apply_arrange_to_job(
    job: PrintJob,
    printer: Printer,
    *,
    spacing_mm: float = 6.0,
    allow_rotation: bool = True,
) -> None:
    geom = MockTrimeshSlicer()
    ordered_parts = sorted(job.parts, key=lambda p: (p.sort_order, p.id))
    mesh_cache: dict[str, trimesh.Trimesh] = {}
    old_positions: dict[int, tuple[float, float]] = {}
    inputs: list[ArrangePartInput] = []
    for part in ordered_parts:
        stl_key = part.oriented_stl_path
        cached_mesh = mesh_cache.get(stl_key)
        if cached_mesh is None:
            cached_mesh = slicer_service._load_mesh(Path(stl_key), process=False)
            mesh_cache[stl_key] = cached_mesh
        old_positions[part.id] = (part.pos_x_mm, part.pos_y_mm)
        b = _recompute_part_bounds(part, geom, mesh=cached_mesh)
        inputs.append(
            ArrangePartInput(
                part_id=part.id,
                size_x_mm=b.size_x_mm,
                size_y_mm=b.size_y_mm,
                sort_order=part.sort_order,
            )
        )

    placements = arrange_parts_2d(
        inputs,
        bed_x_mm=printer.bed_x_mm,
        bed_y_mm=printer.bed_y_mm,
        spacing_mm=spacing_mm,
        allow_rotation=allow_rotation,
    )
    by_part_id = {p.id: p for p in ordered_parts}
    for plc in placements:
        part = by_part_id[plc.part_id]
        old_x, old_y = old_positions[part.id]
        part.pos_x_mm = plc.pos_x_mm
        part.pos_y_mm = plc.pos_y_mm
        if plc.rotated_90:
            qx, qy, qz, qw = rotate_quat_z_90(part.quat_x, part.quat_y, part.quat_z, part.quat_w)
            part.quat_x = qx
            part.quat_y = qy
            part.quat_z = qz
            part.quat_w = qw
            _recompute_part_bounds(part, geom, mesh=mesh_cache[part.oriented_stl_path])
        else:
            dx = plc.pos_x_mm - old_x
            dy = plc.pos_y_mm - old_y
            part.bbox_min_x = round(part.bbox_min_x + dx, 3)
            part.bbox_max_x = round(part.bbox_max_x + dx, 3)
            part.bbox_min_y = round(part.bbox_min_y + dy, 3)
            part.bbox_max_y = round(part.bbox_max_y + dy, 3)


def _sync_job_summary_from_parts(job: PrintJob, *, reset_slice: bool = False) -> None:
    parts = sorted(job.parts, key=lambda p: (p.sort_order, p.id))
    if parts:
        first = parts[0]
        job.original_filename = first.original_filename
        job.original_stl_path = first.original_stl_path
        job.oriented_stl_path = first.oriented_stl_path
        job.preview_stl_path = first.preview_stl_path
        job.slot_id = first.slot_id
        job.filament_id = first.filament_id
        job.pos_x_mm = first.pos_x_mm
        job.pos_y_mm = first.pos_y_mm
        job.quat_x = first.quat_x
        job.quat_y = first.quat_y
        job.quat_z = first.quat_z
        job.quat_w = first.quat_w
        job.scale = first.scale
        job.bbox_min_x = min(p.bbox_min_x for p in parts)
        job.bbox_max_x = max(p.bbox_max_x for p in parts)
        job.bbox_min_y = min(p.bbox_min_y for p in parts)
        job.bbox_max_y = max(p.bbox_max_y for p in parts)
        job.bbox_min_z = min(p.bbox_min_z for p in parts)
        job.bbox_max_z = max(p.bbox_max_z for p in parts)

    if reset_slice:
        job.status = JobStatus.DRAFT.value
        job.slice_error = None
        job.estimated_grams = None
        job.estimated_minutes = None
        job.layer_count = None
        job.sliced_output_path = None
        job.gcode_filename = None


async def _ingest_uploaded_stl_part(
    upload: UploadFile,
    *,
    job_dir: Path,
    slot: PrinterSlot,
    sort_order: int,
    sys_settings: SystemSettings,
    created_files: list[Path],
) -> PrintJobPart:
    filename = Path(upload.filename or "model.stl").name
    if not filename.lower().endswith(".stl"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_FILE_TYPE", "message": "Only .stl files are supported"},
        )

    max_bytes = int(sys_settings.max_upload_mb) * 1024 * 1024
    raw_bytes = await read_upload_bounded(upload, max_bytes)
    if len(raw_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "EMPTY_FILE", "message": "Uploaded STL file is empty"},
        )

    token = uuid.uuid4().hex[:12]
    original_path = job_dir / f"{token}_original.stl"
    oriented_path = job_dir / f"{token}_oriented.stl"
    preview_path = job_dir / f"{token}_preview.stl"
    original_path.write_bytes(raw_bytes)
    created_files.append(original_path)

    created_files.append(oriented_path)
    try:
        bounds, has_preview = run_auto_orient_with_preview(
            original_path, oriented_path, preview_path, sys_settings
        )
    except SlicerError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_STL", "message": str(exc)},
        ) from exc
    if has_preview:
        created_files.append(preview_path)

    return PrintJobPart(
        sort_order=sort_order,
        name=Path(filename).stem or "model",
        original_filename=filename,
        original_stl_path=str(original_path),
        oriented_stl_path=str(oriented_path),
        preview_stl_path=str(preview_path) if has_preview else None,
        slot_id=slot.id,
        filament_id=slot.filament_id,
        pos_x_mm=0.0,
        pos_y_mm=0.0,
        quat_x=0.0,
        quat_y=0.0,
        quat_z=0.0,
        quat_w=1.0,
        scale=1.0,
        bbox_min_x=bounds.min_x,
        bbox_max_x=bounds.max_x,
        bbox_min_y=bounds.min_y,
        bbox_max_y=bounds.max_y,
        bbox_min_z=bounds.min_z,
        bbox_max_z=bounds.max_z,
    )


def _etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    """Match strong or weak (W/) ETags, including comma-separated If-None-Match lists."""
    if not if_none_match:
        return False
    target = etag[2:] if etag.startswith("W/") else etag
    for raw_tag in if_none_match.split(","):
        candidate = raw_tag.strip()
        if not candidate:
            continue
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == target:
            return True
    return False


def _serve_file_with_etag(
    request: Request,
    file_path: Path,
    *,
    media_type: str,
    filename: str,
    cache_control: str = "private, no-cache",
) -> Response:
    stat = file_path.stat()
    etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
    headers = {
        "Cache-Control": cache_control,
        "ETag": etag,
    }
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return FileResponse(
        path=file_path,
        media_type=media_type,
        filename=filename,
        headers=headers,
        stat_result=stat,
    )


def _serve_mesh_with_etag(
    request: Request,
    oriented_stl_path: str,
    preview_stl_path: Optional[str],
    download_filename: str,
    full: bool,
) -> Response:
    mesh_path = Path(oriented_stl_path)
    if not full and preview_stl_path:
        preview_candidate = Path(preview_stl_path)
        if preview_candidate.is_file():
            mesh_path = preview_candidate
    if not mesh_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "MESH_NOT_FOUND", "message": "Oriented mesh file not found"},
        )
    return _serve_file_with_etag(
        request,
        mesh_path,
        media_type="model/stl",
        filename=download_filename,
    )


@router.post("/upload", response_model=JobDetail, status_code=status.HTTP_201_CREATED)
async def upload_stl_job(
    file: Optional[UploadFile] = File(default=None),
    files: Optional[list[UploadFile]] = File(default=None),
    printer_id: int = Form(...),
    slot_id: int = Form(...),
    job_id: Optional[int] = Form(default=None),
    auto_arrange: bool = Form(default=True),
    spacing_mm: float = Form(default=6.0),
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Upload one or more .stl files, auto-orient each flat on the bed, and create or append to a DRAFT job."""
    uploads: list[UploadFile] = []
    if file is not None:
        uploads.append(file)
    if files:
        uploads.extend(files)
    if not uploads:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "NO_FILES", "message": "At least one .stl file is required"},
        )

    sys_settings = get_system_settings(db)
    printer, slot = _validate_printer_and_slot(db, printer_id, slot_id)

    settings.ensure_directories()
    created_files: list[Path] = []
    created_dir = False

    if job_id is not None:
        job = _load_job_for_owner(db, job_id, current_user)
        _ensure_job_editable(job, "Cannot add parts to a job that is already submitted")
        _ensure_materialized_parts(db, job)
        if job.printer_id != printer.id:
            job.printer_id = printer.id
            _remap_parts_to_printer(db, job, printer, slot)
        job_dir = Path(job.oriented_stl_path).parent
        job_dir.mkdir(parents=True, exist_ok=True)
        next_sort = max((p.sort_order for p in job.parts), default=-1) + 1
    else:
        job = None
        job_dir = settings.jobs_dir / uuid.uuid4().hex
        job_dir.mkdir(parents=True, exist_ok=True)
        created_dir = True
        next_sort = 0

    new_parts: list[PrintJobPart] = []
    try:
        for idx, up in enumerate(uploads):
            part = await _ingest_uploaded_stl_part(
                up,
                job_dir=job_dir,
                slot=slot,
                sort_order=next_sort + idx,
                sys_settings=sys_settings,
                created_files=created_files,
            )
            new_parts.append(part)
    except Exception:
        for fp in created_files:
            fp.unlink(missing_ok=True)
        if created_dir and job_dir.is_dir() and not any(job_dir.iterdir()):
            job_dir.rmdir()
        raise

    if job is None:
        first = new_parts[0]
        job = PrintJob(
            user_id=current_user.id,
            printer_id=printer.id,
            slot_id=slot.id,
            filament_id=slot.filament_id,
            status=JobStatus.DRAFT.value,
            original_filename=first.original_filename,
            original_stl_path=first.original_stl_path,
            oriented_stl_path=first.oriented_stl_path,
            preview_stl_path=first.preview_stl_path,
            pos_x_mm=first.pos_x_mm,
            pos_y_mm=first.pos_y_mm,
            quat_x=first.quat_x,
            quat_y=first.quat_y,
            quat_z=first.quat_z,
            quat_w=first.quat_w,
            scale=first.scale,
            bbox_min_x=first.bbox_min_x,
            bbox_max_x=first.bbox_max_x,
            bbox_min_y=first.bbox_min_y,
            bbox_max_y=first.bbox_max_y,
            bbox_min_z=first.bbox_min_z,
            bbox_max_z=first.bbox_max_z,
            supports_enabled=True,
        )
        db.add(job)
        db.flush()

    for part in new_parts:
        part.job_id = job.id
        db.add(part)
        job.parts.append(part)
    db.flush()

    if auto_arrange and len(job.parts) >= 2:
        _apply_arrange_to_job(job, printer, spacing_mm=spacing_mm, allow_rotation=True)

    _sync_job_summary_from_parts(job, reset_slice=True)
    db.commit()
    db.refresh(job)

    loaded = _load_job_for_owner(db, job.id, current_user)
    return serialize_job(db, loaded, sys_settings)


@router.post("/{job_id}/parts", response_model=JobDetail)
async def add_job_parts(
    job_id: int,
    files: list[UploadFile] = File(...),
    slot_id: Optional[int] = Form(default=None),
    auto_arrange: bool = Form(default=True),
    spacing_mm: float = Form(default=6.0),
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Append one or more .stl parts onto an existing draft job plate."""
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "NO_FILES", "message": "At least one .stl file is required"},
        )

    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    _ensure_job_editable(job, "Cannot add parts to a job that is already submitted")
    _ensure_materialized_parts(db, job)

    target_slot_id = slot_id if slot_id is not None else job.slot_id
    printer, slot = _validate_printer_and_slot(db, job.printer_id, target_slot_id)
    job_dir = Path(job.oriented_stl_path).parent
    job_dir.mkdir(parents=True, exist_ok=True)
    next_sort = max((p.sort_order for p in job.parts), default=-1) + 1

    created_files: list[Path] = []
    new_parts: list[PrintJobPart] = []
    try:
        for idx, up in enumerate(files):
            part = await _ingest_uploaded_stl_part(
                up,
                job_dir=job_dir,
                slot=slot,
                sort_order=next_sort + idx,
                sys_settings=sys_settings,
                created_files=created_files,
            )
            new_parts.append(part)
    except Exception:
        for fp in created_files:
            fp.unlink(missing_ok=True)
        raise

    for part in new_parts:
        part.job_id = job.id
        db.add(part)
        job.parts.append(part)
    db.flush()

    if auto_arrange and len(job.parts) >= 2:
        _apply_arrange_to_job(job, printer, spacing_mm=spacing_mm, allow_rotation=True)

    _sync_job_summary_from_parts(job, reset_slice=True)
    db.commit()
    return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)


@router.get("/{job_id}/parts/{part_id}/mesh")
def get_job_part_mesh(
    job_id: int,
    part_id: int,
    request: Request,
    full: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Stream a single part's preview (or full-resolution with ?full=true) oriented STL with ETag caching."""
    job = _load_job_for_read(db, job_id, current_user)
    part = next((p for p in job.parts if p.id == part_id), None)
    if part is not None:
        return _serve_mesh_with_etag(
            request,
            part.oriented_stl_path,
            part.preview_stl_path,
            f"oriented_{part.original_filename}",
            full,
        )
    if not job.parts and part_id == job.id:
        return _serve_mesh_with_etag(
            request,
            job.oriented_stl_path,
            job.preview_stl_path,
            f"oriented_{job.original_filename}",
            full,
        )
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail={"code": "PART_NOT_FOUND", "message": "Build plate part not found"},
    )


@router.post("/{job_id}/parts/{part_id}/clone", response_model=JobDetail)
def clone_job_part(
    job_id: int,
    part_id: int,
    body: ClonePartRequest,
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Clone an existing part `count` times on the build plate (sharing immutable STL paths safely)."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    _ensure_job_editable(job, "Cannot clone parts on a job that is already submitted")
    _ensure_materialized_parts(db, job)

    printer = job.printer or db.get(Printer, job.printer_id)
    if printer is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "PRINTER_NOT_FOUND", "message": "Printer not found"})

    _sync_parts_transforms(db, job, printer, body.parts)

    src_part = next((p for p in job.parts if p.id == part_id), None)
    if src_part is None and len(job.parts) == 1 and part_id == job.id:
        src_part = job.parts[0]
    if src_part is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PART_NOT_FOUND", "message": "Build plate part not found"},
        )

    next_sort = max((p.sort_order for p in job.parts), default=-1) + 1
    for i in range(body.count):
        offset = 0.0 if body.auto_arrange else float(i + 1) * 10.0
        clone = PrintJobPart(
            job_id=job.id,
            sort_order=next_sort + i,
            name=src_part.name,
            original_filename=src_part.original_filename,
            original_stl_path=src_part.original_stl_path,
            oriented_stl_path=src_part.oriented_stl_path,
            preview_stl_path=src_part.preview_stl_path,
            slot_id=src_part.slot_id,
            filament_id=src_part.filament_id,
            pos_x_mm=src_part.pos_x_mm + offset,
            pos_y_mm=src_part.pos_y_mm,
            quat_x=src_part.quat_x,
            quat_y=src_part.quat_y,
            quat_z=src_part.quat_z,
            quat_w=src_part.quat_w,
            scale=src_part.scale,
            bbox_min_x=src_part.bbox_min_x + offset,
            bbox_max_x=src_part.bbox_max_x + offset,
            bbox_min_y=src_part.bbox_min_y,
            bbox_max_y=src_part.bbox_max_y,
            bbox_min_z=src_part.bbox_min_z,
            bbox_max_z=src_part.bbox_max_z,
        )
        db.add(clone)
        job.parts.append(clone)
    db.flush()

    if body.auto_arrange:
        _apply_arrange_to_job(job, printer, spacing_mm=body.spacing_mm, allow_rotation=True)

    _sync_job_summary_from_parts(job, reset_slice=True)
    db.commit()
    return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)


@router.post("/{job_id}/parts/{part_id}/reorient", response_model=JobDetail)
def reorient_job_part(
    job_id: int,
    part_id: int,
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Re-run auto-orient into new unique STL paths for this part only (without mutating sibling clones)."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    _ensure_job_editable(job, "Cannot reorient a job that is already submitted")
    _ensure_materialized_parts(db, job)

    part = next((p for p in job.parts if p.id == part_id), None)
    if part is None and len(job.parts) == 1 and part_id == job.id:
        part = job.parts[0]
    if part is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PART_NOT_FOUND", "message": "Build plate part not found"},
        )

    old_oriented = part.oriented_stl_path
    old_preview = part.preview_stl_path

    job_dir = Path(part.original_stl_path).parent
    token = uuid.uuid4().hex[:12]
    new_oriented = job_dir / f"{token}_oriented.stl"
    new_preview = job_dir / f"{token}_preview.stl"

    bounds, has_preview = run_auto_orient_with_preview(
        Path(part.original_stl_path), new_oriented, new_preview, sys_settings
    )

    part.oriented_stl_path = str(new_oriented)
    part.preview_stl_path = str(new_preview) if has_preview else None
    part.quat_x = 0.0
    part.quat_y = 0.0
    part.quat_z = 0.0
    part.quat_w = 1.0
    part.scale = 1.0
    part.bbox_min_x = round(bounds.min_x + part.pos_x_mm, 3)
    part.bbox_max_x = round(bounds.max_x + part.pos_x_mm, 3)
    part.bbox_min_y = round(bounds.min_y + part.pos_y_mm, 3)
    part.bbox_max_y = round(bounds.max_y + part.pos_y_mm, 3)
    part.bbox_min_z = bounds.min_z
    part.bbox_max_z = bounds.max_z

    _sync_job_summary_from_parts(job, reset_slice=True)
    db.flush()
    unlink_unreferenced_job_files(db, [old_oriented, old_preview])
    db.commit()
    return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)


@router.delete("/{job_id}/parts/{part_id}", response_model=DeletePartResponse)
def delete_job_part(
    job_id: int,
    part_id: int,
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> DeletePartResponse:
    """Delete a part from the build plate (or delete the entire job if it was the last part)."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    _ensure_job_editable(job, "Cannot remove parts from a job that is already submitted")
    _ensure_materialized_parts(db, job)

    part = next((p for p in job.parts if p.id == part_id), None)
    if part is None and len(job.parts) == 1 and part_id == job.id:
        part = job.parts[0]
    if part is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PART_NOT_FOUND", "message": "Build plate part not found"},
        )

    if len(job.parts) <= 1:
        delete_job_with_files(db, job, commit=True)
        return DeletePartResponse(deleted_job=True, job=None)

    old_paths = [part.original_stl_path, part.oriented_stl_path, part.preview_stl_path]
    job.parts.remove(part)
    db.delete(part)
    _sync_job_summary_from_parts(job, reset_slice=True)
    db.flush()
    unlink_unreferenced_job_files(db, old_paths)
    db.commit()
    return DeletePartResponse(
        deleted_job=False,
        job=serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings),
    )


@router.post("/{job_id}/arrange", response_model=JobDetail)
def arrange_job_plate(
    job_id: int,
    body: ArrangeJobRequest,
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Auto-arrange all parts on the build plate using deterministic 2D MaxRects BSSF."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    _ensure_job_editable(job, "Cannot arrange parts on a job that is already submitted")
    _ensure_materialized_parts(db, job)

    target_printer_id = body.printer_id if body.printer_id is not None else job.printer_id
    printer = db.scalar(
        select(Printer)
        .where(Printer.id == target_printer_id)
        .options(selectinload(Printer.slots).selectinload(PrinterSlot.filament))
    )
    if printer is None or not printer.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PRINTER_NOT_FOUND", "message": "Printer not found or disabled"},
        )

    if body.printer_id is not None and body.printer_id != job.printer_id:
        sorted_slots = sorted(printer.slots, key=lambda s: s.slot_index)
        fallback_slot = next((s for s in sorted_slots if s.is_loaded), sorted_slots[0] if sorted_slots else None)
        if fallback_slot is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_SLOT", "message": "Selected printer has no filament slots"},
            )
        job.printer_id = printer.id
        _remap_parts_to_printer(db, job, printer, fallback_slot)

    _sync_parts_transforms(db, job, printer, body.parts)
    _apply_arrange_to_job(
        job,
        printer,
        spacing_mm=body.spacing_mm,
        allow_rotation=body.allow_rotation,
    )
    _sync_job_summary_from_parts(job, reset_slice=True)
    db.commit()
    return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)


@router.post("/{job_id}/reorient", response_model=JobDetail)
def reorient_job(
    job_id: int,
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Re-run server auto-orient on original.stl and reset transform to centered identity."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    _ensure_job_editable(job, "Cannot reorient a job that is already submitted")

    if job.parts:
        first_part = sorted(job.parts, key=lambda p: (p.sort_order, p.id))[0]
        old_oriented = first_part.oriented_stl_path
        old_preview = first_part.preview_stl_path
        job_dir = Path(first_part.original_stl_path).parent
        token = uuid.uuid4().hex[:12]
        new_oriented = job_dir / f"{token}_oriented.stl"
        new_preview = job_dir / f"{token}_preview.stl"
        bounds, has_preview = run_auto_orient_with_preview(
            Path(first_part.original_stl_path), new_oriented, new_preview, sys_settings
        )
        first_part.oriented_stl_path = str(new_oriented)
        first_part.preview_stl_path = str(new_preview) if has_preview else None
        first_part.pos_x_mm = 0.0
        first_part.pos_y_mm = 0.0
        first_part.quat_x = 0.0
        first_part.quat_y = 0.0
        first_part.quat_z = 0.0
        first_part.quat_w = 1.0
        first_part.scale = 1.0
        first_part.bbox_min_x = bounds.min_x
        first_part.bbox_max_x = bounds.max_x
        first_part.bbox_min_y = bounds.min_y
        first_part.bbox_max_y = bounds.max_y
        first_part.bbox_min_z = bounds.min_z
        first_part.bbox_max_z = bounds.max_z
        _sync_job_summary_from_parts(job, reset_slice=True)
        db.flush()
        unlink_unreferenced_job_files(db, [old_oriented, old_preview])
        db.commit()
        return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)

    oriented_path = Path(job.oriented_stl_path)
    preview_path = oriented_path.parent / "preview.stl"
    bounds, has_preview = run_auto_orient_with_preview(
        Path(job.original_stl_path), oriented_path, preview_path, sys_settings
    )
    if not has_preview:
        preview_path.unlink(missing_ok=True)
    job.preview_stl_path = str(preview_path) if has_preview else None
    job.pos_x_mm = 0.0
    job.pos_y_mm = 0.0
    job.quat_x = 0.0
    job.quat_y = 0.0
    job.quat_z = 0.0
    job.quat_w = 1.0
    job.scale = 1.0
    job.bbox_min_x = bounds.min_x
    job.bbox_max_x = bounds.max_x
    job.bbox_min_y = bounds.min_y
    job.bbox_max_y = bounds.max_y
    job.bbox_min_z = bounds.min_z
    job.bbox_max_z = bounds.max_z
    job.status = JobStatus.DRAFT.value
    job.slice_error = None
    job.estimated_grams = None
    job.estimated_minutes = None
    job.layer_count = None
    job.sliced_output_path = None
    job.gcode_filename = None
    db.commit()
    db.refresh(job)
    return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)


@router.get("/queue/stats", response_model=SliceQueueStatsOut)
def get_slice_queue_stats(
    _current_user: User = Depends(get_current_user),
) -> SliceQueueStatsOut:
    """Return live slice worker pool and queue depth statistics."""
    return SliceQueueStatsOut(**slice_queue.stats())


@router.get("/{job_id}/mesh")
def get_job_oriented_mesh(
    job_id: int,
    request: Request,
    full: bool = False,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Stream the preview (or full-resolution with ?full=true) oriented STL with ETag caching."""
    job = _load_job_for_read(db, job_id, current_user)
    return _serve_mesh_with_etag(
        request,
        job.oriented_stl_path,
        job.preview_stl_path,
        f"oriented_{job.original_filename}",
        full,
    )


@router.get("/{job_id}/stl")
def get_job_stl(
    job_id: int,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Stream the stored STL file for the owner, assigned teacher, or admin."""
    job = _load_job_for_read(db, job_id, current_user)
    stl_path = Path(job.oriented_stl_path) if job.oriented_stl_path else None
    if stl_path is None or not stl_path.exists():
        stl_path = Path(job.original_stl_path) if job.original_stl_path else None
    if stl_path is None or not stl_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "STL_NOT_FOUND", "message": "STL file not found"},
        )
    return _serve_file_with_etag(
        request,
        stl_path,
        media_type="application/octet-stream",
        filename=job.original_filename,
    )


@router.get("/{job_id}/gcode")
def get_job_gcode(
    job_id: int,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    """Stream the sliced G-code text file for the owner, assigned teacher, or admin."""
    job = _load_job_for_read(db, job_id, current_user)
    gcode_path = Path(job.sliced_output_path) if job.sliced_output_path else None
    if gcode_path is None or not gcode_path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "GCODE_NOT_FOUND", "message": "Sliced G-code file not found"},
        )
    return _serve_file_with_etag(
        request,
        gcode_path,
        media_type="text/plain; charset=utf-8",
        filename=job.gcode_filename or gcode_path.name,
    )


@router.post("/{job_id}/slice", response_model=JobDetail)
async def slice_job(
    job_id: int,
    payload: TransformPayload,
    sync: bool = False,
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Validate bed bounds, persist transform, and enqueue background slicing (or wait if sync=true)."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    if job.status not in (
        JobStatus.DRAFT.value,
        JobStatus.SLICED.value,
        JobStatus.SLICE_FAILED.value,
        JobStatus.REJECTED.value,
        JobStatus.SLICING_QUEUED.value,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "INVALID_JOB_STATE", "message": "Cannot re-slice a job after submission"},
        )

    printer, slot = _validate_printer_and_slot(db, payload.printer_id, payload.slot_id)

    geom = MockTrimeshSlicer()
    try:
        if payload.parts is not None and len(payload.parts) > 0:
            _ensure_materialized_parts(db, job)
            _sync_parts_transforms(db, job, printer, payload.parts)
            bounds_list: list[BoundsResult] = []
            for part in job.parts:
                b = _recompute_part_bounds(part, geom)
                _validate_bed_bounds(b, printer)
                bounds_list.append(b)
            bounds = _merge_bounds(bounds_list)
        elif job.parts:
            if len(job.parts) == 1:
                only_part = job.parts[0]
                only_part.slot_id = slot.id
                only_part.filament_id = slot.filament_id
                only_part.pos_x_mm = payload.pos_x_mm
                only_part.pos_y_mm = payload.pos_y_mm
                only_part.quat_x = payload.quat_x
                only_part.quat_y = payload.quat_y
                only_part.quat_z = payload.quat_z
                only_part.quat_w = payload.quat_w
                only_part.scale = payload.scale
            bounds_list = []
            for part in job.parts:
                b = _recompute_part_bounds(part, geom)
                _validate_bed_bounds(b, printer)
                bounds_list.append(b)
            bounds = _merge_bounds(bounds_list)
        else:
            _, bounds = geom.apply_transform(
                oriented_stl_path=Path(job.oriented_stl_path),
                pos_x_mm=payload.pos_x_mm,
                pos_y_mm=payload.pos_y_mm,
                quat_x=payload.quat_x,
                quat_y=payload.quat_y,
                quat_z=payload.quat_z,
                quat_w=payload.quat_w,
                scale=payload.scale,
            )
            _validate_bed_bounds(bounds, printer)
    except OutOfBoundsError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "OUT_OF_BOUNDS", "message": str(exc)},
        ) from exc
    except SlicerError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "SLICER_ERROR", "message": str(exc)},
        ) from exc

    if (
        sys_settings.filament_api_enabled
        and printer.filament_api_printer_id
        and (printer.mmu_slots_count <= 1 or slot.slot_index == 1)
    ):
        await sync_printer_filament(db, printer, sys_settings, target_slot=slot)

    job_dir = Path(job.oriented_stl_path).parent
    safe_stem = _SAFE_PATH_TOKEN_RE.sub("_", Path(job.original_filename).stem).strip("._-") or "model"
    safe_printer_id = _SAFE_PATH_TOKEN_RE.sub("_", str(printer.fdm_monster_id or "printer")).strip("._-") or "printer"
    gcode_path = job_dir / f"{safe_stem}_{safe_printer_id}_slot{slot.slot_index}.gcode"
    if not gcode_path.resolve().is_relative_to(job_dir.resolve()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_PATH", "message": "Invalid output G-code path"},
        )

    prev_status = job.status
    job.printer_id = printer.id
    job.slot_id = slot.id
    job.filament_id = slot.filament_id
    if job.parts:
        first = sorted(job.parts, key=lambda p: (p.sort_order, p.id))[0]
        job.pos_x_mm = first.pos_x_mm
        job.pos_y_mm = first.pos_y_mm
        job.quat_x = first.quat_x
        job.quat_y = first.quat_y
        job.quat_z = first.quat_z
        job.quat_w = first.quat_w
        job.scale = first.scale
        job.slot_id = first.slot_id
        job.filament_id = first.filament_id
    else:
        job.pos_x_mm = payload.pos_x_mm
        job.pos_y_mm = payload.pos_y_mm
        job.quat_x = payload.quat_x
        job.quat_y = payload.quat_y
        job.quat_z = payload.quat_z
        job.quat_w = payload.quat_w
        job.scale = payload.scale
    job.bbox_min_x = bounds.min_x
    job.bbox_max_x = bounds.max_x
    job.bbox_min_y = bounds.min_y
    job.bbox_max_y = bounds.max_y
    job.bbox_min_z = bounds.min_z
    job.bbox_max_z = bounds.max_z
    job.supports_enabled = payload.supports_enabled
    job.slice_error = None
    job.status = JobStatus.SLICING_QUEUED.value
    db.commit()

    max_workers = max(1, min(4, int(getattr(sys_settings, "max_concurrent_slices", 2) or 2)))
    slice_queue.ensure_started(max_workers=max_workers)
    try:
        task_seq = slice_queue.enqueue(
            SliceTask(
                job_id=job.id,
                printer_id=printer.id,
                slot_id=job.slot_id,
                pos_x_mm=job.pos_x_mm,
                pos_y_mm=job.pos_y_mm,
                quat_x=job.quat_x,
                quat_y=job.quat_y,
                quat_z=job.quat_z,
                quat_w=job.quat_w,
                scale=job.scale,
                supports_enabled=payload.supports_enabled,
                gcode_path=str(gcode_path),
            )
        )
    except SliceQueueFullError as exc:
        job.status = prev_status
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "SLICE_QUEUE_FULL", "message": str(exc)},
        ) from exc

    if sync:
        finished = await asyncio.to_thread(slice_queue.wait_for_job, job.id, task_seq, 180.0)
        db.expire_all()
        job = _load_job_for_owner(db, job.id, current_user)
        if not finished:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail={"code": "SLICE_TIMEOUT", "message": "Slicing timed out while waiting for completion"},
            )
        if job.status == JobStatus.SLICE_FAILED.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "SLICER_ERROR", "message": job.slice_error or "Slicing failed"},
            )
        return serialize_job(db, job, sys_settings)

    db.refresh(job)
    return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)


@router.post("/{job_id}/submit", response_model=JobDetail)
async def submit_job(
    job_id: int,
    body: Optional[SubmitJobRequest] = None,
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Atomically verify active budget & duration limit, then queue job in FDM Monster."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    if job.status != JobStatus.SLICED.value or job.estimated_grams is None or job.estimated_minutes is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "JOB_NOT_SLICED", "message": "Job must be sliced before submitting"},
        )

    if job.printer and str(job.printer.fdm_monster_id or "").startswith("manual-"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "PRINTER_NOT_LINKED_FDM",
                "message": "Cette imprimante n'est pas reliée à FDM Monster. Téléchargez le fichier G-code.",
            },
        )

    adapter = get_fdm_adapter(sys_settings)
    if job.printer is not None and isinstance(adapter, LiveFdmMonsterAdapter):
        live_status = await adapter.get_printer_status(
            job.printer.fdm_monster_id,
            fallback=job.printer.status,
        )
        if live_status != job.printer.status:
            job.printer.status = live_status
            db.commit()

    if job.printer and job.printer.status == PrinterStatus.PRINTING.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "PRINTER_BUSY",
                "message": "Cette imprimante est actuellement en cours d'impression. Sélectionnez une imprimante libre.",
            },
        )

    # Refresh user and compute budget check atomically
    db.refresh(job.user)
    budget = compute_budget_check(
        db=db,
        user=job.user,
        estimated_grams=job.estimated_grams,
        estimated_minutes=job.estimated_minutes,
        sys_settings=sys_settings,
        exclude_job_id=job.id,
    )
    if not budget.can_auto_submit:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "LIMIT_EXCEEDED",
                "message": "Print exceeds active weight budget, duration limit, or active job policy. Request admin approval instead.",
                "budget_check": budget.model_dump(),
            },
        )

    await enforce_bed_check_for_print(
        db,
        job.printer,
        sys_settings,
        trigger="submit",
        actor=current_user,
        job_id=job.id,
        override_bed_check=bool(body.override_bed_check) if body else False,
    )

    gcode_path = Path(job.sliced_output_path or "")
    try:
        remote_id, remote_status = await adapter.queue_job(
            job.printer,
            gcode_path,
            job,
            start_immediately=True,
        )
    except FdmMonsterError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "FDM_MONSTER_ERROR", "message": str(exc)},
        ) from exc

    job.fdm_monster_job_id = remote_id
    job.status = remote_status
    job.submitted_at = utcnow()
    if job.printer is not None and isinstance(adapter, LiveFdmMonsterAdapter):
        if remote_status == JobStatus.PRINTING.value:
            job.printer.status = PrinterStatus.PRINTING.value
        elif remote_status == JobStatus.QUEUED.value:
            job.printer.queue_count = (job.printer.queue_count or 0) + 1
    db.commit()
    db.refresh(job)
    return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)


@router.post("/{job_id}/request-approval", response_model=JobDetail)
def request_job_approval(
    job_id: int,
    body: RequestApprovalBody,
    current_user: User = Depends(require_permission(Permission.SLICER_USE)),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Reserve active grams and route a sliced job in PENDING_APPROVAL to a teacher."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_owner(db, job_id, current_user)
    if job.status != JobStatus.SLICED.value or job.estimated_grams is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "JOB_NOT_SLICED", "message": "Job must be sliced before requesting approval"},
        )

    owner = job.user
    student_teacher_ids = list(
        db.scalars(
            select(TeacherClass.teacher_id)
            .join(ClassEnrollment, ClassEnrollment.class_id == TeacherClass.id)
            .join(User, TeacherClass.teacher_id == User.id)
            .where(
                ClassEnrollment.da == owner.da,
                User.role == "teacher",
                User.is_active == True,  # noqa: E712
            )
            .distinct()
        )
    )

    selected_teacher_id: int
    if body.teacher_id is not None:
        teacher = db.get(User, body.teacher_id)
        if teacher is None or teacher.role != "teacher" or not teacher.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "TEACHER_NOT_FOUND", "message": "Selected teacher not found or inactive"},
            )
        if len(student_teacher_ids) >= 1 and body.teacher_id not in student_teacher_ids:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "INVALID_TEACHER_SELECTION",
                    "message": "Selected teacher does not match your enrolled classes",
                },
            )
        selected_teacher_id = teacher.id
    else:
        if len(student_teacher_ids) == 1:
            selected_teacher_id = student_teacher_ids[0]
        elif len(student_teacher_ids) > 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "TEACHER_REQUIRED",
                    "message": "Please choose which teacher should review this request",
                },
            )
        elif owner.requested_teacher_id is not None:
            req_teacher = db.get(User, owner.requested_teacher_id)
            if req_teacher is not None and req_teacher.role == "teacher" and req_teacher.is_active:
                selected_teacher_id = req_teacher.id
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "TEACHER_REQUIRED",
                        "message": "Please choose which teacher should review this request",
                    },
                )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "TEACHER_REQUIRED",
                    "message": "Please choose which teacher should review this request",
                },
            )

    job.teacher_id = selected_teacher_id
    job.student_note = body.note.strip() if body.note else None
    job.status = JobStatus.PENDING_APPROVAL.value
    job.submitted_at = utcnow()
    db.commit()
    db.refresh(job)
    return serialize_job(db, _load_job_for_owner(db, job.id, current_user), sys_settings)


@router.get("/mine", response_model=MyJobsResponse)
def get_my_jobs(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MyJobsResponse:
    """Return the current user's budget summary and jobs ordered newest-first."""
    purge_expired_drafts(db)
    sys_settings = get_system_settings(db)
    jobs = list(
        db.scalars(
            select(PrintJob)
            .where(PrintJob.user_id == current_user.id)
            .options(
                selectinload(PrintJob.user),
                selectinload(PrintJob.teacher),
                selectinload(PrintJob.printer),
                selectinload(PrintJob.slot).selectinload(PrinterSlot.filament),
                selectinload(PrintJob.filament),
                selectinload(PrintJob.parts).selectinload(PrintJobPart.slot).selectinload(PrinterSlot.filament),
                selectinload(PrintJob.parts).selectinload(PrintJobPart.filament),
            )
            .order_by(PrintJob.created_at.desc(), PrintJob.id.desc())
        )
    )
    return MyJobsResponse(
        user=build_user_summary(db, current_user, sys_settings),
        jobs=[serialize_job(db, j, sys_settings) for j in jobs],
    )


@router.get("/{job_id}", response_model=JobDetail)
def get_job_detail(
    job_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Return full detail (including live slice queue position/status) for an accessible job."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_read(db, job_id, current_user)
    return serialize_job(db, job, sys_settings)


@router.delete("/drafts")
def clear_my_drafts(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    """Delete all DRAFT and SLICED jobs (+ files) owned by the current user."""
    deleted = delete_user_drafts(db, current_user.id)
    return {"deleted": deleted}


@router.delete("/{job_id}")
def delete_my_draft(
    job_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, int | bool]:
    """Delete a single DRAFT or SLICED job (+ files) owned by the current user."""
    job = db.scalar(
        select(PrintJob)
        .where(PrintJob.id == job_id, PrintJob.user_id == current_user.id)
        .options(selectinload(PrintJob.parts))
    )
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "JOB_NOT_FOUND", "message": "Print job not found"},
        )
    if job.status not in DRAFT_STATUSES and job.status != JobStatus.SLICE_FAILED.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "NOT_A_DRAFT",
                "message": "Only DRAFT, SLICED, or SLICE_FAILED jobs can be deleted",
            },
        )
    delete_job_with_files(db, job, commit=True)
    return {"deleted": True, "id": job_id}


@router.post("/{job_id}/cancel", response_model=JobDetail)
async def cancel_job(
    job_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Cancel an active job (PENDING_APPROVAL, QUEUED, PRINTING) and refund its active grams."""
    sys_settings = get_system_settings(db)
    job = _load_job_for_read(db, job_id, current_user)
    cancellable = (
        JobStatus.PENDING_APPROVAL.value,
        JobStatus.QUEUED.value,
        JobStatus.PRINTING.value,
    )
    if job.status not in cancellable:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "INVALID_JOB_STATE", "message": f"Cannot cancel job in status {job.status}"},
        )

    was_printing = job.status == JobStatus.PRINTING.value
    if job.status in (JobStatus.QUEUED.value, JobStatus.PRINTING.value) and job.fdm_monster_job_id:
        adapter = get_fdm_adapter(sys_settings)
        try:
            await adapter.cancel_job(
                job.fdm_monster_job_id,
                job_status=job.status,
                printer_fdm_id=(job.printer.fdm_monster_id if job.printer else None),
            )
        except FdmMonsterError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"code": "FDM_MONSTER_ERROR", "message": str(exc)},
            ) from exc

    job.status = JobStatus.CANCELLED.value
    job.completed_at = utcnow()
    if was_printing and job.printer is not None:
        other_printing = db.scalar(
            select(PrintJob.id).where(
                PrintJob.printer_id == job.printer_id,
                PrintJob.id != job.id,
                PrintJob.status == JobStatus.PRINTING.value,
            )
        )
        if other_printing is None:
            job.printer.status = PrinterStatus.IDLE.value
    db.commit()
    db.refresh(job)
    return serialize_job(db, _load_job_for_read(db, job.id, current_user), sys_settings)


@router.post("/{job_id}/dev-complete", response_model=JobDetail)
async def dev_complete_job(
    job_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JobDetail:
    """Mock-mode helper: mark a QUEUED/PRINTING job COMPLETED so active grams auto-refund immediately."""
    if not settings.dev_seed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "DEV_ENDPOINT_DISABLED",
                "message": "dev-complete is disabled when dev_seed is false",
            },
        )
    sys_settings = get_system_settings(db)
    if sys_settings.fdm_monster_mode != "mock":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "NOT_IN_MOCK_MODE", "message": "dev-complete is only available when fdm_monster_mode is 'mock'"},
        )

    job = _load_job_for_read(db, job_id, current_user)
    if job.status not in (JobStatus.QUEUED.value, JobStatus.PRINTING.value):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "INVALID_JOB_STATE", "message": "Only QUEUED or PRINTING jobs can be completed"},
        )

    if job.fdm_monster_job_id:
        adapter = get_fdm_adapter(sys_settings)
        if hasattr(adapter, "complete_job"):
            await adapter.complete_job(job.fdm_monster_job_id)  # type: ignore[union-attr]

    job.status = JobStatus.COMPLETED.value
    job.completed_at = utcnow()
    db.commit()
    db.refresh(job)
    loaded = _load_job_for_read(db, job.id, current_user)
    await notify_job_completed(loaded)
    return serialize_job(db, loaded, sys_settings)
