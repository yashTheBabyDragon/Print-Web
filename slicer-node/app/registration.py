"""Self-registration and periodic heartbeat client for Print-Web coordinator."""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from pathlib import Path
from typing import Callable, Optional

import httpx

from app import __version__
from app.config import SlicerNodeSettings
from app.slicer_runner import SlicerRunner

logger = logging.getLogger(__name__)


def ensure_node_api_token(settings: SlicerNodeSettings) -> str:
    """Return configured API token or load/generate+persist a `pwsn_...` token."""
    existing = settings.slicer_node_api_token.strip()
    if existing:
        settings.slicer_node_api_token = existing
        return existing

    token_file_raw = (settings.slicer_node_token_file or "").strip()
    token_path = Path(token_file_raw) if token_file_raw else None

    if token_path is not None:
        try:
            if token_path.is_file():
                persisted = token_path.read_text(encoding="utf-8").strip()
                if persisted:
                    settings.slicer_node_api_token = persisted
                    return persisted
        except OSError as exc:
            logger.warning("Could not read slicer node token file %s: %s", token_path, exc)

    generated = f"pwsn_{secrets.token_urlsafe(32)}"
    settings.slicer_node_api_token = generated

    if token_path is not None:
        try:
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(generated, encoding="utf-8")
            if os.name == "posix":
                os.chmod(token_path, 0o600)
        except OSError as exc:
            logger.warning("Could not persist slicer node token file %s: %s", token_path, exc)

    return generated


class RegistrationManager:
    """Background self-registration and heartbeat loop."""

    def __init__(
        self,
        settings: SlicerNodeSettings,
        runner: SlicerRunner,
        *,
        client_factory: Optional[Callable[[], httpx.AsyncClient]] = None,
        initial_backoff_seconds: float = 2.0,
        max_backoff_seconds: float = 30.0,
    ) -> None:
        self.settings = settings
        self.runner = runner
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=15.0))
        self._initial_backoff = max(0.05, float(initial_backoff_seconds))
        self._max_backoff = max(self._initial_backoff, float(max_backoff_seconds))

        self.node_id: Optional[int] = None
        self.heartbeat_interval_seconds: int = settings.slicer_node_heartbeat_seconds
        self.is_enabled: bool = True

        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None

    def _server_base_url(self) -> str:
        return self.settings.print_web_server_url.strip().rstrip("/")

    async def register_once(self, client: httpx.AsyncClient) -> dict:
        """Send one registration request to the Print-Web coordinator."""
        api_token = ensure_node_api_token(self.settings)
        url = f"{self._server_base_url()}/api/slicer-nodes/register"
        payload = {
            "name": self.settings.slicer_node_name,
            "base_url": self.settings.slicer_node_advertise_url.strip().rstrip("/"),
            "api_token": api_token,
            "max_concurrency": self.runner.max_concurrency,
            "priority": self.settings.slicer_node_priority,
            "orca_version": self.runner.orca_version,
            "node_version": __version__,
        }
        headers = {"Authorization": f"Bearer {self.settings.slicer_node_enrollment_token.strip()}"}
        resp = await client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        self.node_id = int(data["node_id"])
        server_interval = data.get("heartbeat_interval_seconds")
        if isinstance(server_interval, int) and server_interval >= 5:
            self.heartbeat_interval_seconds = server_interval
        else:
            self.heartbeat_interval_seconds = self.settings.slicer_node_heartbeat_seconds
        return data

    async def send_heartbeat(self, client: httpx.AsyncClient) -> dict:
        """Send one heartbeat update for the registered node."""
        if self.node_id is None:
            raise RuntimeError("Cannot send heartbeat before node registration")
        api_token = ensure_node_api_token(self.settings)
        url = f"{self._server_base_url()}/api/slicer-nodes/{self.node_id}/heartbeat"
        payload = {
            "status": "online" if self.runner.orca_ready else "degraded",
            "orca_version": self.runner.orca_version,
            "node_version": __version__,
            "active_slices": self.runner.active_slices,
            "max_concurrency": self.runner.max_concurrency,
        }
        headers = {"Authorization": f"Bearer {api_token}"}
        resp = await client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        if "is_enabled" in data:
            self.is_enabled = bool(data["is_enabled"])
        return data

    async def _sleep_or_stop(self, seconds: float) -> bool:
        """Wait for `seconds` or return True immediately if stop was requested."""
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
            return True
        except TimeoutError:
            return False

    async def run_loop(self) -> None:
        """Register with exponential backoff, then emit periodic heartbeats."""
        backoff = self._initial_backoff
        async with self._client_factory() as client:
            while not self._stop_event.is_set():
                if self.node_id is None:
                    try:
                        await self.register_once(client)
                        logger.info(
                            "Registered slicer node '%s' (node_id=%s) with %s",
                            self.settings.slicer_node_name,
                            self.node_id,
                            self._server_base_url(),
                        )
                        backoff = self._initial_backoff
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Slicer node registration failed (%s); retrying in %.1fs",
                            exc,
                            backoff,
                        )
                        if await self._sleep_or_stop(backoff):
                            break
                        backoff = min(self._max_backoff, backoff * 2.0)
                        continue

                if await self._sleep_or_stop(float(self.heartbeat_interval_seconds)):
                    break

                try:
                    await self.send_heartbeat(client)
                except asyncio.CancelledError:
                    raise
                except httpx.HTTPStatusError as exc:
                    status_code = exc.response.status_code if exc.response is not None else 0
                    logger.warning("Heartbeat returned HTTP %s: %s", status_code, exc)
                    if status_code in (401, 404):
                        self.node_id = None
                except Exception as exc:
                    logger.warning("Heartbeat request failed: %s", exc)

    def start(self) -> None:
        """Ensure node token synchronously and start background registration/heartbeat loop."""
        if not self.settings.enrollment_configured:
            return
        ensure_node_api_token(self.settings)
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self.run_loop(), name="slicer-node-registration")

    async def stop(self) -> None:
        """Stop background registration/heartbeat task cleanly."""
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
