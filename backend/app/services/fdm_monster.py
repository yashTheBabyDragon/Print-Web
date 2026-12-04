"""FDM Monster adapters (mock & live) and background status poller."""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import (
    JobStatus,
    PrintJob,
    Printer,
    PrinterSlot,
    PrinterStatus,
    PrinterType,
    SystemSettings,
    utcnow,
)
from app.services.notifications import notify_job_completed

logger = logging.getLogger(__name__)


class FdmMonsterError(Exception):
    """Raised when FDM Monster integration fails."""


@dataclass
class RemotePrinterInfo:
    fdm_monster_id: str
    name: str
    printer_type: str
    status: str
    queue_count: int
    bed_x_mm: float
    bed_y_mm: float
    bed_z_mm: float
    mmu_slots_count: int


# In-memory state for MockFdmMonsterAdapter across requests in the same process
_MOCK_JOBS: dict[str, dict[str, str]] = {}

_DEFAULT_MOCK_PRINTERS: list[RemotePrinterInfo] = [
    RemotePrinterInfo(
        fdm_monster_id="klipper-voron-1",
        name="Voron 2.4 — Klipper #1",
        printer_type=PrinterType.KLIPPER.value,
        status=PrinterStatus.IDLE.value,
        queue_count=0,
        bed_x_mm=300.0,
        bed_y_mm=300.0,
        bed_z_mm=300.0,
        mmu_slots_count=4,
    ),
    RemotePrinterInfo(
        fdm_monster_id="klipper-ratrig-1",
        name="RatRig V-Core — Klipper #2",
        printer_type=PrinterType.KLIPPER.value,
        status=PrinterStatus.IDLE.value,
        queue_count=0,
        bed_x_mm=300.0,
        bed_y_mm=300.0,
        bed_z_mm=300.0,
        mmu_slots_count=1,
    ),
    RemotePrinterInfo(
        fdm_monster_id="prusalink-mk4s-1",
        name="Prusa MK4S + MMU3",
        printer_type=PrinterType.PRUSALINK.value,
        status=PrinterStatus.IDLE.value,
        queue_count=0,
        bed_x_mm=250.0,
        bed_y_mm=210.0,
        bed_z_mm=220.0,
        mmu_slots_count=5,
    ),
    RemotePrinterInfo(
        fdm_monster_id="prusalink-coreone-1",
        name="Prusa CORE One + MMU3",
        printer_type=PrinterType.PRUSALINK.value,
        status=PrinterStatus.IDLE.value,
        queue_count=0,
        bed_x_mm=250.0,
        bed_y_mm=220.0,
        bed_z_mm=270.0,
        mmu_slots_count=5,
    ),
    RemotePrinterInfo(
        fdm_monster_id="prusalink-mk35-1",
        name="Prusa MK3.5",
        printer_type=PrinterType.PRUSALINK.value,
        status=PrinterStatus.IDLE.value,
        queue_count=0,
        bed_x_mm=250.0,
        bed_y_mm=210.0,
        bed_z_mm=210.0,
        mmu_slots_count=1,
    ),
]


class MockFdmMonsterAdapter:
    """In-process mock FDM Monster simulator supporting Klipper & PrusaLink printers."""

    async def list_printers(self, db: Optional[Session] = None) -> list[RemotePrinterInfo]:
        results: list[RemotePrinterInfo] = []
        active_by_printer: dict[str, int] = {}
        for meta in _MOCK_JOBS.values():
            if meta["status"] in (JobStatus.QUEUED.value, JobStatus.PRINTING.value):
                pid = meta["fdm_printer_id"]
                active_by_printer[pid] = active_by_printer.get(pid, 0) + 1

        for p in _DEFAULT_MOCK_PRINTERS:
            q_count = active_by_printer.get(p.fdm_monster_id, 0)
            results.append(
                RemotePrinterInfo(
                    fdm_monster_id=p.fdm_monster_id,
                    name=p.name,
                    printer_type=p.printer_type,
                    status=PrinterStatus.PRINTING.value if q_count > 0 else PrinterStatus.IDLE.value,
                    queue_count=q_count,
                    bed_x_mm=p.bed_x_mm,
                    bed_y_mm=p.bed_y_mm,
                    bed_z_mm=p.bed_z_mm,
                    mmu_slots_count=p.mmu_slots_count,
                )
            )
        return results

    async def queue_job(
        self,
        printer: Printer,
        gcode_path: Path,
        job: PrintJob,
        *,
        start_immediately: Optional[bool] = None,
    ) -> tuple[str, str]:
        _ = start_immediately
        fdm_job_id = f"mock-fdm-{job.id}-{uuid.uuid4().hex[:8]}"
        _MOCK_JOBS[fdm_job_id] = {
            "fdm_printer_id": printer.fdm_monster_id,
            "status": JobStatus.QUEUED.value,
        }
        return fdm_job_id, JobStatus.QUEUED.value

    async def cancel_job(
        self,
        fdm_monster_job_id: str,
        *,
        job_status: Optional[str] = None,
        printer_fdm_id: Optional[str] = None,
    ) -> None:
        _ = (job_status, printer_fdm_id)
        if fdm_monster_job_id in _MOCK_JOBS:
            _MOCK_JOBS[fdm_monster_job_id]["status"] = JobStatus.CANCELLED.value

    async def complete_job(self, fdm_monster_job_id: str) -> None:
        if fdm_monster_job_id in _MOCK_JOBS:
            _MOCK_JOBS[fdm_monster_job_id]["status"] = JobStatus.COMPLETED.value

    async def get_job_status(self, fdm_monster_job_id: str) -> Optional[str]:
        entry = _MOCK_JOBS.get(fdm_monster_job_id)
        return entry["status"] if entry else None


def normalize_fdm_api_key(raw: str) -> str:
    """Normalize a user-supplied FDM Monster API key (quotes, whitespace, optional Bearer prefix)."""
    key = (raw or "").strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in ('"', "'"):
        key = key[1:-1].strip()
    key = re.sub(r"^bearer\s+", "", key, flags=re.IGNORECASE).strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in ('"', "'"):
        key = key[1:-1].strip()
    return key


def detect_truncated_fdm_api_key(api_key: str) -> Optional[str]:
    """Return a user-facing error if `api_key` looks like FDM Monster's table preview or truncated string."""
    if not api_key:
        return None
    if api_key.endswith("\u2026") or api_key.endswith("...") or (
        api_key.startswith("fdmm_api_") and len(api_key) <= 25
    ):
        return (
            "The FDM Monster API key looks truncated (e.g. copied from the API Keys table preview "
            "'fdmm_api_xxxx…'). Create a new key in FDM Monster and copy the full one-time secret "
            "shown in the creation dialog."
        )
    return None


def _extract_fdm_error_message(response: httpx.Response) -> str:
    """Extract a concise upstream error message from an FDM Monster error response."""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            for field in ("message", "error", "reason", "detail"):
                val = payload.get(field)
                if isinstance(val, str) and val.strip():
                    return val.strip()[:200]
    except Exception:
        pass
    text = (response.text or "").strip()
    if text:
        return text[:200]
    return ""


def _format_fdm_http_error(action: str, exc: httpx.HTTPStatusError, api_key: str) -> str:
    """Build an actionable error message for FDM Monster HTTP failures without leaking secrets."""
    status_code = exc.response.status_code
    upstream = _extract_fdm_error_message(exc.response)
    if status_code == 401:
        if not api_key:
            base = (
                f"Failed to {action}: 401 Unauthorized from {exc.request.url} "
                "(no API key sent — enter your full FDM Monster fdmm_api_... key)"
            )
        else:
            base = (
                f"Failed to {action}: 401 Unauthorized from {exc.request.url} "
                f"(sent Authorization: Bearer token, len={len(api_key)}; verify you copied the full "
                "one-time fdmm_api_... secret, not the table preview or Slicer API key)"
            )
    else:
        base = f"Failed to {action}: HTTP {status_code} from {exc.request.url}"
    return f"{base} — {upstream}" if upstream else base


class LiveFdmMonsterAdapter:
    """HTTP client adapter talking to a live FDM Monster v2 instance."""

    def __init__(self, base_url: str, api_key: str) -> None:
        cleaned = base_url.strip().rstrip("/")
        for suffix in ("/api/v2", "/api/v1", "/api"):
            if cleaned.endswith(suffix):
                cleaned = cleaned[: -len(suffix)].rstrip("/")
                break
        self.base_url = cleaned
        self.api_key = normalize_fdm_api_key(api_key)

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    @staticmethod
    def _parse_printer_type(raw_type: object) -> str:
        # FDM Monster v2 PrinterType enum: 0=OctoPrint, 1=Moonraker/Klipper, 2=PrusaLink, 3=BambuLab
        if isinstance(raw_type, int):
            return PrinterType.KLIPPER.value if raw_type == 1 else PrinterType.PRUSALINK.value
        text = str(raw_type or "").lower()
        if text == "1" or "klipper" in text or "moonraker" in text:
            return PrinterType.KLIPPER.value
        return PrinterType.PRUSALINK.value

    @staticmethod
    def _parse_socket_status(socket_data: dict, enabled: bool) -> str:
        if not enabled:
            return PrinterStatus.OFFLINE.value

        # Klipper / Moonraker payload
        notify = socket_data.get("notify_status_update")
        if isinstance(notify, dict):
            payload = notify.get("payload") or {}
            print_stats = payload.get("print_stats") or {}
            state = str(print_stats.get("state", "")).lower()
            if state in ("printing", "paused"):
                return PrinterStatus.PRINTING.value
            if state == "error":
                return PrinterStatus.ERROR.value
            if state in ("standby", "complete", "cancelled", "ready"):
                return PrinterStatus.IDLE.value

        # PrusaLink / OctoPrint payload
        current = socket_data.get("current")
        if isinstance(current, dict):
            payload = current.get("payload") or {}
            state_obj = payload.get("state") or {}
            flags = state_obj.get("flags") or {}
            if flags.get("error"):
                return PrinterStatus.ERROR.value
            if flags.get("printing") or flags.get("paused") or flags.get("pausing"):
                return PrinterStatus.PRINTING.value
            if flags.get("operational") or flags.get("ready"):
                return PrinterStatus.IDLE.value
            if flags.get("closedOrError"):
                return PrinterStatus.OFFLINE.value

            state_text = str(state_obj.get("text", "")).strip().lower()
            if "error" in state_text:
                return PrinterStatus.ERROR.value
            if "printing" in state_text or "paused" in state_text or "pausing" in state_text:
                return PrinterStatus.PRINTING.value
            if any(tok in state_text for tok in ("operational", "ready", "idle", "finished", "standby", "complete")):
                return PrinterStatus.IDLE.value

        return PrinterStatus.OFFLINE.value

    async def _fetch_live_printer_status(
        self,
        client: httpx.AsyncClient,
        fdm_monster_id: str,
        fallback: str,
    ) -> str:
        """Query FDM Monster's live socket cache for a single printer's current status."""
        pid_q = quote(fdm_monster_id, safe="")
        try:
            sock_resp = await client.get(
                f"{self.base_url}/api/v2/printer/{pid_q}/socket",
                headers=self._headers(),
                timeout=5.0,
            )
            if sock_resp.status_code == 200:
                sock_data = sock_resp.json()
                if isinstance(sock_data, dict) and (
                    isinstance(sock_data.get("notify_status_update"), dict)
                    or isinstance(sock_data.get("current"), dict)
                ):
                    return self._parse_socket_status(sock_data, enabled=True)
        except Exception as exc:
            logger.debug("Live socket status fetch failed for FDM Monster printer %s: %s", fdm_monster_id, exc)
        return fallback

    async def get_printer_status(
        self,
        fdm_monster_id: str,
        fallback: str = PrinterStatus.IDLE.value,
    ) -> str:
        """Fetch live status for one printer from FDM Monster, falling back cleanly on error."""
        async with httpx.AsyncClient(timeout=5.0) as client:
            return await self._fetch_live_printer_status(client, fdm_monster_id, fallback)

    @staticmethod
    def _split_remote_job_id(fdm_monster_job_id: str) -> tuple[Optional[str], str]:
        if ":" in fdm_monster_job_id:
            printer_id, job_id = fdm_monster_job_id.split(":", 1)
            return printer_id, job_id
        return None, fdm_monster_job_id

    async def list_printers(self) -> list[RemotePrinterInfo]:
        trunc_err = detect_truncated_fdm_api_key(self.api_key)
        if trunc_err:
            raise FdmMonsterError(trunc_err)
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(f"{self.base_url}/api/v2/printer", headers=self._headers())
                resp.raise_for_status()
                data = resp.json()

                items = data if isinstance(data, list) else data.get("printers", [])
                printers: list[RemotePrinterInfo] = []

                for item in items:
                    pid = str(item.get("id", item.get("fdm_monster_id")))
                    enabled = bool(item.get("enabled", True))
                    p_type = self._parse_printer_type(
                        item.get("printerType", item.get("type", item.get("printer_type")))
                    )

                    status_val = PrinterStatus.IDLE.value if enabled else PrinterStatus.OFFLINE.value
                    pid_q = quote(pid, safe="")
                    try:
                        sock_resp = await client.get(
                            f"{self.base_url}/api/v2/printer/{pid_q}/socket",
                            headers=self._headers(),
                        )
                        if sock_resp.status_code == 200:
                            status_val = self._parse_socket_status(sock_resp.json(), enabled)
                    except Exception as sock_exc:
                        logger.debug("Socket fetch failed for FDM Monster printer %s: %s", pid, sock_exc)

                    queue_count = 0
                    try:
                        q_resp = await client.get(
                            f"{self.base_url}/api/v2/print-queue/{pid_q}",
                            headers=self._headers(),
                        )
                        if q_resp.status_code == 200:
                            q_data = q_resp.json()
                            queue_count = int(q_data.get("count", len(q_data.get("queue", []))))
                    except Exception as q_exc:
                        logger.debug("Queue fetch failed for FDM Monster printer %s: %s", pid, q_exc)

                    default_bed = (300.0, 300.0, 300.0) if p_type == PrinterType.KLIPPER.value else (250.0, 210.0, 220.0)
                    printers.append(
                        RemotePrinterInfo(
                            fdm_monster_id=pid,
                            name=str(item.get("name", f"Printer {pid}")),
                            printer_type=p_type,
                            status=status_val,
                            queue_count=queue_count,
                            bed_x_mm=float(item.get("bed_x_mm", default_bed[0])),
                            bed_y_mm=float(item.get("bed_y_mm", default_bed[1])),
                            bed_z_mm=float(item.get("bed_z_mm", default_bed[2])),
                            mmu_slots_count=int(item.get("mmu_slots_count", 1)),
                        )
                    )
                return printers
        except httpx.HTTPStatusError as exc:
            raise FdmMonsterError(_format_fdm_http_error("fetch printers from FDM Monster", exc, self.api_key)) from exc
        except Exception as exc:
            raise FdmMonsterError(f"Failed to fetch printers from FDM Monster: {exc}") from exc

    async def queue_job(
        self,
        printer: Printer,
        gcode_path: Path,
        job: PrintJob,
        *,
        start_immediately: Optional[bool] = None,
    ) -> tuple[str, str]:
        if not gcode_path.exists():
            raise FdmMonsterError("Sliced G-code file missing on disk")
        trunc_err = detect_truncated_fdm_api_key(self.api_key)
        if trunc_err:
            raise FdmMonsterError(trunc_err)
        unique_name = f"printweb_j{job.id}_{uuid.uuid4().hex[:6]}_{gcode_path.name}"
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                if start_immediately is not None:
                    should_start = bool(start_immediately)
                else:
                    live_status = await self._fetch_live_printer_status(
                        client,
                        printer.fdm_monster_id,
                        fallback=printer.status,
                    )
                    should_start = live_status != PrinterStatus.PRINTING.value

                with gcode_path.open("rb") as fh:
                    files = {"file": (unique_name, fh, "application/octet-stream")}
                    upload_resp = await client.post(
                        f"{self.base_url}/api/v2/file-storage/upload",
                        headers=self._headers(),
                        files=files,
                    )
                upload_resp.raise_for_status()
                upload_payload = upload_resp.json()
                file_storage_id = upload_payload.get("fileStorageId") or upload_payload.get("id")
                if not file_storage_id:
                    raise FdmMonsterError("FDM Monster upload did not return fileStorageId")

                printer_q = quote(printer.fdm_monster_id, safe="")
                queue_resp = await client.post(
                    f"{self.base_url}/api/v2/print-queue/{printer_q}/from-file",
                    headers=self._headers(),
                    json={"fileStorageId": file_storage_id, "addToQueue": not should_start},
                )
                queue_resp.raise_for_status()
                payload = queue_resp.json()
                job_obj = payload.get("job") if isinstance(payload.get("job"), dict) else payload
                raw_remote_id = job_obj.get("id") if job_obj.get("id") is not None else payload.get("jobId")
                if raw_remote_id is None or str(raw_remote_id).strip() == "":
                    raise FdmMonsterError("FDM Monster did not return a remote job ID")
                remote_num_id = str(raw_remote_id).strip()
                remote_id = f"{printer.fdm_monster_id}:{remote_num_id}"
                raw_status = str(job_obj.get("status", "QUEUED")).upper()
                status_val = JobStatus.PRINTING.value if raw_status == "PRINTING" else JobStatus.QUEUED.value
                if should_start:
                    remote_job_q = quote(remote_num_id, safe="")
                    submit_resp = await client.post(
                        f"{self.base_url}/api/v2/print-queue/{printer_q}/submit/{remote_job_q}",
                        headers=self._headers(),
                    )
                    submit_resp.raise_for_status()
                    return remote_id, JobStatus.PRINTING.value
                return remote_id, status_val
        except httpx.HTTPStatusError as exc:
            raise FdmMonsterError(_format_fdm_http_error("submit job to FDM Monster", exc, self.api_key)) from exc
        except FdmMonsterError:
            raise
        except Exception as exc:
            raise FdmMonsterError(f"Failed to submit job to FDM Monster: {exc}") from exc

    _TERMINAL_REMOTE_STATUSES = frozenset(
        {"CANCELLED", "CANCELED", "COMPLETED", "SUCCESS", "FINISHED", "DONE", "FAILED", "ERROR"}
    )

    async def _best_effort_set_cancelled(
        self,
        client: httpx.AsyncClient,
        job_q: str,
        job_id: str,
    ) -> None:
        """Mark job cancelled in FDM Monster DB when permitted; ignore 400/403/404."""
        try:
            resp = await client.post(
                f"{self.base_url}/api/v2/print-jobs/{job_q}/set-cancelled",
                headers=self._headers(),
            )
            if resp.status_code >= 400 and resp.status_code not in (400, 403, 404):
                logger.debug(
                    "Best-effort set-cancelled returned HTTP %s for job %s",
                    resp.status_code,
                    job_id,
                )
        except Exception as exc:
            logger.debug("Best-effort set-cancelled failed for job %s: %s", job_id, exc)

    async def _is_job_in_remote_queue(
        self,
        client: httpx.AsyncClient,
        printer_q: str,
        job_id: str,
    ) -> bool:
        """Check whether `job_id` is currently listed in FDM Monster's printer queue."""
        try:
            q_resp = await client.get(
                f"{self.base_url}/api/v2/print-queue/{printer_q}",
                headers=self._headers(),
            )
            if q_resp.status_code != 200:
                return False
            q_data = q_resp.json()
            if isinstance(q_data, list):
                items = q_data
            elif isinstance(q_data, dict):
                items = q_data.get("queue") or q_data.get("items") or q_data.get("jobs") or []
            else:
                return False
            target = str(job_id)
            for item in items:
                if not isinstance(item, dict):
                    continue
                raw_id = item.get("id") if item.get("id") is not None else item.get("jobId")
                if raw_id is not None and str(raw_id) == target:
                    return True
        except Exception as exc:
            logger.debug("Queue lookup failed for job %s: %s", job_id, exc)
        return False

    async def cancel_job(
        self,
        fdm_monster_job_id: str,
        *,
        job_status: Optional[str] = None,
        printer_fdm_id: Optional[str] = None,
    ) -> None:
        trunc_err = detect_truncated_fdm_api_key(self.api_key)
        if trunc_err:
            raise FdmMonsterError(trunc_err)
        parsed_printer_id, job_id = self._split_remote_job_id(fdm_monster_job_id)
        printer_id = parsed_printer_id or (printer_fdm_id or None)
        printer_q = quote(printer_id, safe="") if printer_id else None
        job_q = quote(job_id, safe="")
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                is_printing = False
                in_queue = False

                try:
                    job_resp = await client.get(
                        f"{self.base_url}/api/v2/print-jobs/{job_q}",
                        headers=self._headers(),
                    )
                    if job_resp.status_code == 200:
                        raw_status = str(job_resp.json().get("status", "")).upper()
                        if raw_status in self._TERMINAL_REMOTE_STATUSES:
                            return
                        if raw_status in ("PRINTING", "PAUSED"):
                            is_printing = True
                        elif raw_status in ("QUEUED", "PENDING"):
                            in_queue = True
                    elif job_resp.status_code not in (403, 404):
                        logger.debug(
                            "Remote job lookup returned HTTP %s for %s during cancel",
                            job_resp.status_code,
                            job_id,
                        )
                except Exception as exc:
                    logger.debug("Best-effort job lookup failed for %s: %s", job_id, exc)

                if job_status == JobStatus.PRINTING.value:
                    is_printing = True

                if not is_printing and not in_queue and printer_q:
                    in_queue = await self._is_job_in_remote_queue(client, printer_q, job_id)

                if is_printing:
                    if not printer_q:
                        raise FdmMonsterError(
                            "Cannot cancel printing job on FDM Monster: missing printer ID"
                        )
                    stop_resp = await client.post(
                        f"{self.base_url}/api/v2/printer/{printer_q}/job/cancel",
                        headers=self._headers(),
                    )
                    stop_resp.raise_for_status()
                    await self._best_effort_set_cancelled(client, job_q, job_id)
                    return

                if in_queue:
                    if not printer_q:
                        raise FdmMonsterError(
                            "Cannot remove queued job on FDM Monster: missing printer ID"
                        )
                    del_resp = await client.delete(
                        f"{self.base_url}/api/v2/print-queue/{printer_q}/{job_q}",
                        headers=self._headers(),
                    )
                    del_resp.raise_for_status()
                    await self._best_effort_set_cancelled(client, job_q, job_id)
                    return

                if printer_id and printer_q:
                    live_status = await self._fetch_live_printer_status(
                        client,
                        printer_id,
                        fallback=PrinterStatus.IDLE.value,
                    )
                    if live_status == PrinterStatus.PRINTING.value:
                        stop_resp = await client.post(
                            f"{self.base_url}/api/v2/printer/{printer_q}/job/cancel",
                            headers=self._headers(),
                        )
                        stop_resp.raise_for_status()
                        await self._best_effort_set_cancelled(client, job_q, job_id)
                        return

                    del_resp = await client.delete(
                        f"{self.base_url}/api/v2/print-queue/{printer_q}/{job_q}",
                        headers=self._headers(),
                    )
                    if del_resp.status_code != 404:
                        del_resp.raise_for_status()
                    await self._best_effort_set_cancelled(client, job_q, job_id)
                    return

                set_resp = await client.post(
                    f"{self.base_url}/api/v2/print-jobs/{job_q}/set-cancelled",
                    headers=self._headers(),
                )
                set_resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise FdmMonsterError(_format_fdm_http_error("cancel job on FDM Monster", exc, self.api_key)) from exc
        except FdmMonsterError:
            raise
        except Exception as exc:
            raise FdmMonsterError(f"Failed to cancel job on FDM Monster: {exc}") from exc

    async def get_job_status(self, fdm_monster_job_id: str) -> Optional[str]:
        _, job_id = self._split_remote_job_id(fdm_monster_job_id)
        job_q = quote(job_id, safe="")
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    f"{self.base_url}/api/v2/print-jobs/{job_q}",
                    headers=self._headers(),
                )
                if resp.status_code in (403, 404):
                    return None
                resp.raise_for_status()
                raw = str(resp.json().get("status", "")).upper()
                mapping = {
                    "PENDING": JobStatus.QUEUED.value,
                    "QUEUED": JobStatus.QUEUED.value,
                    "PRINTING": JobStatus.PRINTING.value,
                    "PAUSED": JobStatus.PRINTING.value,
                    "COMPLETED": JobStatus.COMPLETED.value,
                    "SUCCESS": JobStatus.COMPLETED.value,
                    "FINISHED": JobStatus.COMPLETED.value,
                    "DONE": JobStatus.COMPLETED.value,
                    "CANCELLED": JobStatus.CANCELLED.value,
                    "CANCELED": JobStatus.CANCELLED.value,
                    "FAILED": JobStatus.FAILED.value,
                    "ERROR": JobStatus.FAILED.value,
                }
                return mapping.get(raw)
        except Exception as exc:
            logger.warning("FDM Monster status check failed for %s: %s", fdm_monster_job_id, exc)
            return None


def get_fdm_adapter(sys_settings: SystemSettings) -> MockFdmMonsterAdapter | LiveFdmMonsterAdapter:
    from app.config import settings

    if not settings.dev_seed or sys_settings.fdm_monster_mode == "live":
        return LiveFdmMonsterAdapter(
            base_url=sys_settings.fdm_monster_url,
            api_key=sys_settings.fdm_monster_api_key,
        )
    return MockFdmMonsterAdapter()


async def poll_fdm_monster_once(db: Session) -> int:
    """Sync active QUEUED/PRINTING jobs and printer statuses from FDM Monster adapter.

    When a job transitions to COMPLETED, CANCELLED, or FAILED, setting its terminal
    status automatically releases its estimated_grams from the student's active budget.
    """
    sys_settings = db.get(SystemSettings, 1)
    if sys_settings is None:
        return 0

    adapter = get_fdm_adapter(sys_settings)
    updated_count = 0

    active_jobs = list(
        db.scalars(
            select(PrintJob)
            .where(
                PrintJob.status.in_([JobStatus.QUEUED.value, JobStatus.PRINTING.value])
            )
            .options(
                selectinload(PrintJob.user),
                selectinload(PrintJob.printer),
                selectinload(PrintJob.slot).selectinload(PrinterSlot.filament),
                selectinload(PrintJob.filament),
            )
        )
    )
    newly_completed_jobs: list[PrintJob] = []
    for job in active_jobs:
        if not job.fdm_monster_job_id:
            continue
        remote_status = await adapter.get_job_status(job.fdm_monster_job_id)
        if remote_status and remote_status != job.status:
            job.status = remote_status
            if remote_status in (
                JobStatus.COMPLETED.value,
                JobStatus.CANCELLED.value,
                JobStatus.FAILED.value,
            ):
                job.completed_at = utcnow()
            if remote_status == JobStatus.COMPLETED.value:
                newly_completed_jobs.append(job)
            updated_count += 1

    try:
        remote_printers = await adapter.list_printers()
        remote_by_id = {rp.fdm_monster_id: rp for rp in remote_printers}
        for printer in db.scalars(select(Printer)):
            rp = remote_by_id.get(printer.fdm_monster_id)
            if rp:
                printer.status = rp.status
                printer.queue_count = rp.queue_count
    except FdmMonsterError as exc:
        logger.debug("Skipping printer status sync: %s", exc)

    db.commit()

    for completed_job in newly_completed_jobs:
        await notify_job_completed(completed_job)

    return updated_count
