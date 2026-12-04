"""Environment-backed configuration for the Print-Web remote slicer node."""

from __future__ import annotations

import os
import shutil
import socket
from pathlib import Path
from typing import Literal, Optional

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_ORCA_CLI_PATH = "/usr/local/bin/orca-slicer-headless"


def detect_orca_cli_path(preferred_path: Optional[str] = None) -> Optional[str]:
    """Detect an installed OrcaSlicer CLI executable across Linux/Docker, Windows, and macOS."""
    candidates: list[Path] = []
    if preferred_path:
        pref = preferred_path.strip()
        if pref:
            pref_path = Path(pref)
            if pref_path.is_file():
                return str(pref_path)
            resolved = shutil.which(pref)
            if resolved:
                return resolved

    env_path = os.environ.get("ORCA_CLI_PATH", "").strip()
    if env_path:
        candidates.append(Path(env_path))

    for binary_name in ("orca-slicer-headless", "orca-slicer", "OrcaSlicer"):
        found = shutil.which(binary_name)
        if found:
            return found

    candidates.extend(
        [
            Path("/usr/local/bin/orca-slicer-headless"),
            Path("/usr/local/bin/orca-slicer"),
            Path("/usr/bin/orca-slicer"),
            Path("/opt/orcaslicer/AppRun"),
            Path("/opt/OrcaSlicer/AppRun"),
            Path("/opt/orcaslicer-builtin/AppRun"),
            Path("/opt/orcaslicer-builtin/bin/orca-slicer"),
            Path("/app/bin/orca-slicer"),
            Path(r"C:\Program Files\OrcaSlicer\orca-slicer.exe"),
            Path(r"C:\Program Files (x86)\OrcaSlicer\orca-slicer.exe"),
            Path.home() / "AppData" / "Local" / "Programs" / "OrcaSlicer" / "orca-slicer.exe",
            Path("/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"),
        ]
    )

    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


class SlicerNodeSettings(BaseSettings):
    """Configuration for the standalone remote OrcaSlicer node service."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    slicer_node_name: str = Field(default_factory=socket.gethostname)
    slicer_node_api_token: str = ""
    slicer_node_allow_unauthenticated: bool = False
    slicer_node_mode: Literal["orcaslicer", "mock"] = "orcaslicer"
    slicer_node_require_orca: Optional[bool] = None
    orca_cli_path: str = DEFAULT_ORCA_CLI_PATH
    slicer_node_max_concurrency: int = 2
    slicer_node_default_timeout: int = 180
    slicer_node_max_upload_mb: int = 200
    slicer_node_port: int = 8090

    # Optional self-registration with Print-Web coordinator server
    print_web_server_url: str = ""
    slicer_node_enrollment_token: str = ""
    slicer_node_advertise_url: str = ""
    slicer_node_priority: int = 100
    slicer_node_heartbeat_seconds: int = 30
    slicer_node_token_file: Optional[str] = None

    @field_validator("slicer_node_name", mode="before")
    @classmethod
    def _normalize_node_name(cls, value: object) -> str:
        text = str(value or "").strip()
        return text or socket.gethostname()

    @field_validator("slicer_node_mode", mode="before")
    @classmethod
    def _normalize_mode(cls, value: object) -> str:
        text = str(value or "orcaslicer").strip().lower()
        if text not in ("orcaslicer", "mock"):
            raise ValueError("SLICER_NODE_MODE must be 'orcaslicer' or 'mock'")
        return text

    @field_validator("orca_cli_path", mode="before")
    @classmethod
    def _normalize_cli_path(cls, value: object) -> str:
        text = str(value or "").strip()
        return text or DEFAULT_ORCA_CLI_PATH

    @field_validator("slicer_node_max_concurrency", mode="after")
    @classmethod
    def _clamp_concurrency(cls, value: int) -> int:
        return max(1, min(16, int(value)))

    @field_validator("slicer_node_default_timeout", mode="after")
    @classmethod
    def _clamp_timeout(cls, value: int) -> int:
        return max(10, min(600, int(value)))

    @field_validator("slicer_node_max_upload_mb", mode="after")
    @classmethod
    def _clamp_upload_mb(cls, value: int) -> int:
        return max(1, min(1024, int(value)))

    @field_validator("slicer_node_port", mode="after")
    @classmethod
    def _clamp_port(cls, value: int) -> int:
        return max(1, min(65535, int(value)))

    @field_validator("slicer_node_priority", mode="after")
    @classmethod
    def _clamp_priority(cls, value: int) -> int:
        return max(1, min(10000, int(value)))

    @field_validator("slicer_node_heartbeat_seconds", mode="after")
    @classmethod
    def _clamp_heartbeat(cls, value: int) -> int:
        return max(5, min(300, int(value)))

    @model_validator(mode="after")
    def _resolve_defaults(self) -> SlicerNodeSettings:
        if self.slicer_node_require_orca is None:
            self.slicer_node_require_orca = self.slicer_node_mode == "orcaslicer"
        return self

    @property
    def enrollment_configured(self) -> bool:
        """True when all three self-registration parameters are non-empty."""
        return bool(
            self.print_web_server_url.strip()
            and self.slicer_node_enrollment_token.strip()
            and self.slicer_node_advertise_url.strip()
        )

    @property
    def require_orca(self) -> bool:
        return bool(self.slicer_node_require_orca)

    @property
    def max_upload_bytes(self) -> int:
        return self.slicer_node_max_upload_mb * 1024 * 1024

    def resolve_orca_cli_path(self) -> Optional[str]:
        """Resolve the OrcaSlicer CLI path, falling back to auto-detection for the default path."""
        configured = (self.orca_cli_path or "").strip()
        if configured and configured != DEFAULT_ORCA_CLI_PATH:
            return configured
        if configured and Path(configured).is_file():
            return configured
        return detect_orca_cli_path(configured) or (configured or None)
