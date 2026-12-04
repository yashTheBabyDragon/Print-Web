"""Remote OrcaSlicer node validation, probing, health polling, and load-balanced dispatch."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import database
from app.models import SlicerNode, SystemSettings, utcnow
from app.schemas import SlicerNodeTestOut

logger = logging.getLogger(__name__)


class RemoteSlicerUnavailableError(Exception):
    """Raised when no remote slicer node could successfully complete a slice."""


class RemoteSlicerInputError(Exception):
    """Raised when a remote slicer node rejects inputs as invalid (HTTP 422)."""


@dataclass(frozen=True)
class RemoteSliceDispatchResult:
    node_id: int
    node_name: str
    orca_version: Optional[str] = None
    gcode_filename: Optional[str] = None


@dataclass(frozen=True)
class _NodeSnapshot:
    id: int
    name: str
    base_url: str
    api_token: str
    max_concurrency: int
    priority: int
    status: str
    active_slices: int


def validate_slicer_node_url(url: str) -> str:
    """Validate an admin-configured HTTP(S) base URL for a remote slicer node.

    Allows private/LAN/Docker/Kubernetes addresses because remote slicer nodes
    are admin-managed internal services, while rejecting non-HTTP schemes,
    missing hosts, control characters, query/fragment parts, and userinfo.
    """
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("Slicer node URL is required")
    if len(cleaned) > 255:
        raise ValueError("Slicer node URL must be 255 characters or fewer")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Slicer node URL contains invalid control characters")

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise ValueError("Slicer node URL must start with http:// or https:// and include a valid host")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError("Slicer node URL must not contain embedded credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Slicer node URL must not contain query parameters or fragments")

    return cleaned.rstrip("/")


def generate_node_token() -> str:
    """Generate a high-entropy bearer token for a remote slicer node."""
    return f"pwsn_{secrets.token_urlsafe(36)}"


def generate_enrollment_token() -> str:
    """Generate a high-entropy pre-shared enrollment token for auto-registration."""
    return f"pwse_{secrets.token_urlsafe(32)}"


def hash_slicer_token(raw: str) -> str:
    """Return the SHA-256 hex digest of a slicer node or enrollment token."""
    return hashlib.sha256(raw.strip().encode("utf-8")).hexdigest()


def mask_slicer_token(raw: str) -> str:
    """Mask a raw slicer token for safe display in admin GET responses."""
    token = (raw or "").strip()
    if not token:
        return ""
    if len(token) <= 12:
        return "*" * len(token)
    if token.startswith(("pwsn_", "pwse_")):
        return f"{token[:9]}...{token[-4:]}"
    return f"{token[:4]}...{token[-4:]}"


async def probe_slicer_node(
    base_url: str,
    api_token: str,
    timeout: float = 8.0,
) -> SlicerNodeTestOut:
    """Probe a remote slicer node's authenticated status endpoint (and /health on auth errors)."""
    clean_url = (base_url or "").strip().rstrip("/")
    if not clean_url:
        return SlicerNodeTestOut(
            ok=False,
            status="offline",
            orca_ready=False,
            detail="Node base URL is empty",
        )

    headers = {"Authorization": f"Bearer {api_token}"} if api_token else {}
    t0 = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{clean_url}/api/v1/status", headers=headers)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            if resp.status_code in (401, 403):
                orca_ready = False
                orca_version: Optional[str] = None
                node_version: Optional[str] = None
                active_slices = 0
                max_concurrency = 0
                try:
                    health_resp = await client.get(f"{clean_url}/health")
                    if health_resp.status_code in (200, 503):
                        hdata = health_resp.json()
                        if isinstance(hdata, dict):
                            orca_ready = bool(hdata.get("orca_ready", False))
                            orca_version = hdata.get("orca_version")
                            node_version = hdata.get("version")
                            active_slices = int(hdata.get("active_slices", 0) or 0)
                            max_concurrency = int(hdata.get("max_concurrency", 0) or 0)
                except Exception:
                    pass
                return SlicerNodeTestOut(
                    ok=False,
                    status="offline",
                    orca_ready=orca_ready,
                    orca_version=orca_version,
                    node_version=node_version,
                    active_slices=active_slices,
                    max_concurrency=max_concurrency,
                    latency_ms=latency_ms,
                    detail="Authentication failed: invalid API token",
                )

            if resp.status_code >= 400:
                return SlicerNodeTestOut(
                    ok=False,
                    status="offline",
                    orca_ready=False,
                    latency_ms=latency_ms,
                    detail=f"Node returned HTTP {resp.status_code}",
                )

            data = resp.json()
            if not isinstance(data, dict):
                return SlicerNodeTestOut(
                    ok=False,
                    status="offline",
                    orca_ready=False,
                    latency_ms=latency_ms,
                    detail="Node returned invalid status JSON",
                )

            orca_ready = bool(data.get("orca_ready", False))
            orca_version = data.get("orca_version")
            node_version = data.get("version")
            active_slices = int(data.get("active_slices", 0) or 0)
            max_concurrency = int(data.get("max_concurrency", 0) or 0)
            raw_status = str(data.get("status", "ok")).lower()

            if orca_ready and raw_status == "ok":
                ver_note = f" (OrcaSlicer {orca_version})" if orca_version else ""
                return SlicerNodeTestOut(
                    ok=True,
                    status="online",
                    orca_ready=True,
                    orca_version=orca_version,
                    node_version=node_version,
                    active_slices=active_slices,
                    max_concurrency=max_concurrency,
                    latency_ms=latency_ms,
                    detail=f"Node online{ver_note}",
                )

            return SlicerNodeTestOut(
                ok=False,
                status="degraded",
                orca_ready=orca_ready,
                orca_version=orca_version,
                node_version=node_version,
                active_slices=active_slices,
                max_concurrency=max_concurrency,
                latency_ms=latency_ms,
                detail="Node reachable, but OrcaSlicer is not ready",
            )
    except httpx.TimeoutException:
        return SlicerNodeTestOut(
            ok=False,
            status="offline",
            orca_ready=False,
            detail=f"Connection timed out after {timeout:.0f}s",
        )
    except Exception as exc:
        return SlicerNodeTestOut(
            ok=False,
            status="offline",
            orca_ready=False,
            detail=f"Unreachable: {exc}",
        )


async def poll_slicer_nodes_once(db: Session) -> int:
    """Poll all enabled SlicerNode records concurrently and persist their health status."""
    nodes = list(
        db.scalars(
            select(SlicerNode)
            .where(SlicerNode.is_enabled == True)  # noqa: E712
            .order_by(SlicerNode.id.asc())
        )
    )
    if not nodes:
        return 0

    results = await asyncio.gather(
        *(probe_slicer_node(n.base_url, n.api_token, timeout=5.0) for n in nodes),
        return_exceptions=True,
    )

    now = utcnow()
    for node, res in zip(nodes, results):
        if isinstance(res, BaseException):
            node.status = "offline"
            node.last_error = str(res)[:1000]
            node.active_slices = 0
            continue

        if res.ok:
            node.status = "online"
            node.last_seen_at = now
            node.last_error = None
            node.orca_version = res.orca_version
            node.node_version = res.node_version
            node.active_slices = res.active_slices
        elif res.status == "degraded":
            node.status = "degraded"
            node.last_seen_at = now
            node.last_error = res.detail
            node.orca_version = res.orca_version
            node.node_version = res.node_version
            node.active_slices = res.active_slices
        else:
            node.status = "offline"
            node.last_error = res.detail
            node.active_slices = 0

    db.commit()
    return len(nodes)


def compute_remote_concurrency_bonus(db: Session) -> int:
    """Compute extra slice queue worker slots from active remote nodes (0 when local-only)."""
    sys_settings = db.get(SystemSettings, 1)
    mode = getattr(sys_settings, "remote_slicing_mode", "local") if sys_settings else "local"
    if (mode or "local") == "local":
        return 0

    nodes = list(
        db.scalars(
            select(SlicerNode).where(
                SlicerNode.is_enabled == True,  # noqa: E712
                SlicerNode.status != "offline",
            )
        )
    )
    total = sum(max(1, int(n.max_concurrency or 1)) for n in nodes)
    return min(16, max(0, total))


def _extract_error_detail(resp: httpx.Response) -> tuple[str, str]:
    """Extract (code, message) from a remote slicer-node error response."""
    code = f"HTTP_{resp.status_code}"
    message = f"Remote slicer returned HTTP {resp.status_code}"
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            detail = payload.get("detail")
            if isinstance(detail, dict):
                code = str(detail.get("code") or code)
                message = str(detail.get("message") or message)
            elif isinstance(detail, str) and detail.strip():
                message = detail.strip()
    except Exception:
        text_body = (resp.text or "").strip()
        if text_body:
            message = text_body[:300]
    return code, message


class RemoteSlicerDispatcher:
    """Thread-safe load-balancing dispatcher with failover across registered slicer nodes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[int, int] = {}

    def inflight_count(self, node_id: int) -> int:
        with self._lock:
            return self._inflight.get(node_id, 0)

    @staticmethod
    def _candidate_sort_key(node: _NodeSnapshot, inflight_count: int) -> tuple[Any, ...]:
        is_offline = 1 if node.status == "offline" else 0
        max_conc = max(1, int(node.max_concurrency or 1))
        effective_inflight = max(inflight_count, int(node.active_slices or 0))
        at_capacity = 1 if effective_inflight >= max_conc else 0
        load_ratio = effective_inflight / float(max_conc)
        status_rank = {"online": 0, "unknown": 1, "degraded": 2, "offline": 3}.get(node.status, 3)
        return (
            is_offline,
            at_capacity,
            load_ratio,
            int(node.priority),
            inflight_count,
            status_rank,
            node.id,
        )

    def _load_candidates(self, db: Optional[Session]) -> list[_NodeSnapshot]:
        def _query(session: Session) -> list[_NodeSnapshot]:
            rows = list(
                session.scalars(
                    select(SlicerNode)
                    .where(SlicerNode.is_enabled == True)  # noqa: E712
                    .order_by(SlicerNode.priority.asc(), SlicerNode.id.asc())
                )
            )
            return [
                _NodeSnapshot(
                    id=n.id,
                    name=n.name,
                    base_url=n.base_url,
                    api_token=n.api_token,
                    max_concurrency=max(1, int(n.max_concurrency or 1)),
                    priority=int(n.priority),
                    status=str(n.status or "unknown"),
                    active_slices=max(0, int(n.active_slices or 0)),
                )
                for n in rows
            ]

        if db is not None:
            return _query(db)
        with database.SessionLocal() as session:
            return _query(session)

    def _persist_node_outcome(
        self,
        node_id: int,
        *,
        status_val: Optional[str] = None,
        last_error: Optional[str] = None,
        seen: bool = False,
        orca_version: Optional[str] = None,
    ) -> None:
        try:
            with database.SessionLocal() as session:
                node = session.get(SlicerNode, node_id)
                if node is None:
                    return
                if status_val is not None:
                    node.status = status_val
                node.last_error = last_error[:1000] if last_error else None
                if seen:
                    node.last_seen_at = utcnow()
                if orca_version:
                    node.orca_version = orca_version
                session.commit()
        except Exception as exc:
            logger.debug("Failed persisting outcome for slicer node %s: %s", node_id, exc)

    def _make_client(self, timeout_seconds: int) -> httpx.Client:
        timeout = httpx.Timeout(float(timeout_seconds) + 15.0, connect=5.0)
        return httpx.Client(timeout=timeout)

    def dispatch_slice(
        self,
        *,
        model_path: Path,
        output_gcode_path: Path,
        machine_profile_path: Optional[Path] = None,
        process_profile_path: Optional[Path] = None,
        filament_profile_paths: Optional[list[Path]] = None,
        timeout_seconds: int = 180,
        db: Optional[Session] = None,
    ) -> RemoteSliceDispatchResult:
        """Dispatch a slice job to the best available remote slicer node with automatic failover."""
        snapshots = self._load_candidates(db)
        if not snapshots:
            raise RemoteSlicerUnavailableError("No enabled remote slicer nodes are configured")

        clamped_timeout = max(10, min(600, int(timeout_seconds)))
        tried_ids: set[int] = set()
        errors: list[str] = []

        while True:
            chosen: Optional[_NodeSnapshot] = None
            with self._lock:
                remaining = [s for s in snapshots if s.id not in tried_ids]
                if not remaining:
                    break
                chosen = min(
                    remaining,
                    key=lambda s: self._candidate_sort_key(s, self._inflight.get(s.id, 0)),
                )
                tried_ids.add(chosen.id)
                self._inflight[chosen.id] = self._inflight.get(chosen.id, 0) + 1

            try:
                result = self._attempt_node_slice(
                    node=chosen,
                    model_path=model_path,
                    output_gcode_path=output_gcode_path,
                    machine_profile_path=machine_profile_path,
                    process_profile_path=process_profile_path,
                    filament_profile_paths=filament_profile_paths,
                    timeout_seconds=clamped_timeout,
                )
                return result
            except RemoteSlicerInputError:
                raise
            except Exception as exc:
                errors.append(f"{chosen.name}: {exc}")
                logger.warning("Remote slice attempt failed on node '%s': %s", chosen.name, exc)
            finally:
                with self._lock:
                    cur = self._inflight.get(chosen.id, 0)
                    if cur <= 1:
                        self._inflight.pop(chosen.id, None)
                    else:
                        self._inflight[chosen.id] = cur - 1

        raise RemoteSlicerUnavailableError("; ".join(errors) or "All remote slicer nodes failed")

    def _attempt_node_slice(
        self,
        *,
        node: _NodeSnapshot,
        model_path: Path,
        output_gcode_path: Path,
        machine_profile_path: Optional[Path],
        process_profile_path: Optional[Path],
        filament_profile_paths: Optional[list[Path]],
        timeout_seconds: int,
    ) -> RemoteSliceDispatchResult:
        url = f"{node.base_url.rstrip('/')}/api/v1/slice"
        headers = {"Authorization": f"Bearer {node.api_token}"} if node.api_token else {}
        data = {"timeout_seconds": str(timeout_seconds)}

        with contextlib.ExitStack() as stack:
            files: list[tuple[str, tuple[str, Any, str]]] = []
            model_fh = stack.enter_context(model_path.open("rb"))
            model_ct = "application/vnd.ms-package.3dmanufacturing-3dmodel" if model_path.suffix.lower() == ".3mf" else "application/octet-stream"
            files.append(("model", (model_path.name, model_fh, model_ct)))

            if machine_profile_path is not None and machine_profile_path.exists():
                m_fh = stack.enter_context(machine_profile_path.open("rb"))
                files.append(("machine_profile", (machine_profile_path.name, m_fh, "application/json")))

            if process_profile_path is not None and process_profile_path.exists():
                p_fh = stack.enter_context(process_profile_path.open("rb"))
                files.append(("process_profile", (process_profile_path.name, p_fh, "application/json")))

            for f_path in filament_profile_paths or []:
                if f_path is not None and f_path.exists():
                    f_fh = stack.enter_context(f_path.open("rb"))
                    files.append(("filament_profiles", (f_path.name, f_fh, "application/json")))

            try:
                with self._make_client(timeout_seconds) as client:
                    with client.stream("POST", url, files=files, data=data, headers=headers) as resp:
                        if resp.status_code == 200:
                            output_gcode_path.parent.mkdir(parents=True, exist_ok=True)
                            tmp_path: Optional[Path] = None
                            bytes_written = 0
                            try:
                                with tempfile.NamedTemporaryFile(
                                    mode="wb",
                                    dir=output_gcode_path.parent,
                                    prefix=f".{output_gcode_path.stem}_",
                                    suffix=".tmp",
                                    delete=False,
                                ) as tmp_file:
                                    tmp_path = Path(tmp_file.name)
                                    for chunk in resp.iter_bytes(chunk_size=65536):
                                        if chunk:
                                            tmp_file.write(chunk)
                                            bytes_written += len(chunk)
                                if bytes_written == 0:
                                    raise RemoteSlicerUnavailableError("Node returned empty G-code response")
                                os.replace(tmp_path, output_gcode_path)
                            except BaseException:
                                if tmp_path is not None:
                                    tmp_path.unlink(missing_ok=True)
                                raise

                            orca_ver = resp.headers.get("X-Orca-Version") or None
                            gcode_name = resp.headers.get("X-Gcode-Filename") or output_gcode_path.name
                            self._persist_node_outcome(
                                node.id,
                                status_val="online",
                                last_error=None,
                                seen=True,
                                orca_version=orca_ver,
                            )
                            return RemoteSliceDispatchResult(
                                node_id=node.id,
                                node_name=node.name,
                                orca_version=orca_ver,
                                gcode_filename=gcode_name,
                            )

                        resp.read()
                        err_code, err_msg = _extract_error_detail(resp)
                        if resp.status_code == 422:
                            raise RemoteSlicerInputError(err_msg)
                        if resp.status_code in (401, 403):
                            self._persist_node_outcome(
                                node.id,
                                status_val="offline",
                                last_error=f"Authentication failed (HTTP {resp.status_code})",
                            )
                            raise RemoteSlicerUnavailableError(f"Authentication failed (HTTP {resp.status_code})")
                        if resp.status_code == 503 and err_code == "ORCA_UNAVAILABLE":
                            self._persist_node_outcome(
                                node.id,
                                status_val="degraded",
                                last_error=err_msg,
                                seen=True,
                            )
                            raise RemoteSlicerUnavailableError(err_msg)

                        self._persist_node_outcome(
                            node.id,
                            last_error=err_msg,
                            seen=True,
                        )
                        raise RemoteSlicerUnavailableError(err_msg)
            except RemoteSlicerInputError:
                raise
            except RemoteSlicerUnavailableError:
                raise
            except httpx.TimeoutException as exc:
                status_val = "offline" if isinstance(exc, httpx.ConnectTimeout) else None
                self._persist_node_outcome(node.id, status_val=status_val, last_error=str(exc))
                raise RemoteSlicerUnavailableError(f"Timed out: {exc}") from exc
            except httpx.RequestError as exc:
                self._persist_node_outcome(node.id, status_val="offline", last_error=str(exc))
                raise RemoteSlicerUnavailableError(f"Connection error: {exc}") from exc


remote_dispatcher = RemoteSlicerDispatcher()
