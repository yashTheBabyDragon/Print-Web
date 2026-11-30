"""Draft lifecycle helpers: ref-counted file deletion, user draft clearing, and 24h TTL purge."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.models import DRAFT_STATUSES, PrintJob, PrintJobPart, utcnow

logger = logging.getLogger(__name__)

DRAFT_TTL_HOURS = 24


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _norm_path(raw: str) -> str:
    try:
        return str(Path(raw).resolve())
    except OSError:
        return raw


def unlink_unreferenced_job_files(db: Session, candidate_paths: Iterable[Optional[str]]) -> None:
    """Unlink files inside jobs_dir only if no remaining PrintJob or PrintJobPart references them."""
    raw_list = [p for p in candidate_paths if p]
    if not raw_list:
        return

    norm_to_raws: dict[str, set[str]] = {}
    query_tokens: set[str] = set()
    for raw in raw_list:
        norm = _norm_path(raw)
        norm_to_raws.setdefault(norm, set()).add(raw)
        query_tokens.add(raw)
        query_tokens.add(norm)

    referenced_norms: set[str] = set()

    job_refs = db.execute(
        select(
            PrintJob.original_stl_path,
            PrintJob.oriented_stl_path,
            PrintJob.preview_stl_path,
            PrintJob.sliced_output_path,
        ).where(
            or_(
                PrintJob.original_stl_path.in_(query_tokens),
                PrintJob.oriented_stl_path.in_(query_tokens),
                PrintJob.preview_stl_path.in_(query_tokens),
                PrintJob.sliced_output_path.in_(query_tokens),
            )
        )
    ).all()
    for row in job_refs:
        for val in row:
            if val:
                referenced_norms.add(_norm_path(val))

    part_refs = db.execute(
        select(
            PrintJobPart.original_stl_path,
            PrintJobPart.oriented_stl_path,
            PrintJobPart.preview_stl_path,
        ).where(
            or_(
                PrintJobPart.original_stl_path.in_(query_tokens),
                PrintJobPart.oriented_stl_path.in_(query_tokens),
                PrintJobPart.preview_stl_path.in_(query_tokens),
            )
        )
    ).all()
    for row in part_refs:
        for val in row:
            if val:
                referenced_norms.add(_norm_path(val))

    try:
        jobs_root = settings.jobs_dir.resolve()
    except OSError:
        jobs_root = None

    candidate_dirs: set[Path] = set()
    for norm, raws in norm_to_raws.items():
        if norm in referenced_norms:
            continue
        raw = next(iter(raws))
        file_path = Path(raw)
        try:
            resolved = file_path.resolve()
            if jobs_root is not None and resolved.is_relative_to(jobs_root):
                resolved.unlink(missing_ok=True)
                candidate_dirs.add(resolved.parent)
            else:
                logger.warning("Refusing to unlink job file outside jobs_dir: %s", file_path)
        except OSError as exc:
            logger.warning("Failed to remove job file %s: %s", file_path, exc)

    if jobs_root is not None:
        for parent in sorted(candidate_dirs, key=lambda p: len(p.parts), reverse=True):
            try:
                cur = parent.resolve()
                while cur != jobs_root and cur.is_relative_to(jobs_root):
                    if cur.is_dir() and not any(cur.iterdir()):
                        cur.rmdir()
                        cur = cur.parent
                    else:
                        break
            except OSError:
                continue


def delete_job_with_files(db: Session, job: PrintJob, *, commit: bool = True) -> None:
    """Safely remove unreferenced STL/G-code files from disk and delete the PrintJob DB row."""
    raw_paths: list[Optional[str]] = [
        job.original_stl_path,
        job.oriented_stl_path,
        job.preview_stl_path,
        job.sliced_output_path,
    ]
    for part in getattr(job, "parts", []) or []:
        raw_paths.extend([part.original_stl_path, part.oriented_stl_path, part.preview_stl_path])

    db.delete(job)
    db.flush()
    unlink_unreferenced_job_files(db, raw_paths)
    if commit:
        db.commit()


def delete_user_drafts(db: Session, user_id: int) -> int:
    """Delete all DRAFT and SLICED jobs (+ files) owned by a user."""
    drafts = list(
        db.scalars(
            select(PrintJob)
            .where(
                PrintJob.user_id == user_id,
                PrintJob.status.in_(DRAFT_STATUSES),
            )
            .options(selectinload(PrintJob.parts))
        )
    )
    for job in drafts:
        delete_job_with_files(db, job, commit=False)
    if drafts:
        db.commit()
    return len(drafts)


def purge_expired_drafts(db: Session, max_age_hours: int = DRAFT_TTL_HOURS) -> int:
    """Delete all DRAFT and SLICED jobs older than max_age_hours (based on updated_at or created_at)."""
    cutoff = utcnow() - timedelta(hours=max_age_hours)
    drafts = list(
        db.scalars(
            select(PrintJob)
            .where(PrintJob.status.in_(DRAFT_STATUSES))
            .options(selectinload(PrintJob.parts))
        )
    )
    expired = [
        job
        for job in drafts
        if _as_utc(job.updated_at or job.created_at) < cutoff
    ]
    for job in expired:
        delete_job_with_files(db, job, commit=False)
    if expired:
        db.commit()
    return len(expired)
