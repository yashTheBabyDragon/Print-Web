"""OrcaSlicer CLI validation, probing, and bounded subprocess execution."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Optional

from app.config import detect_orca_cli_path

logger = logging.getLogger(__name__)

ALLOWED_ORCA_CLI_BASENAMES: frozenset[str] = frozenset(
    {
        "orca-slicer",
        "orca-slicer.exe",
        "orca-slicer-headless",
        "orcaslicer",
        "orcaslicer.exe",
    }
)

_MAX_EXTRACTED_GCODE_BYTES = 512 * 1024 * 1024  # 512 MiB zip-bomb guard
_MAX_STDERR_SNIPPET_CHARS = 500


class SlicerNodeError(Exception):
    """Structured error mapped to HTTP status and error code."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class InvalidSliceInputError(SlicerNodeError):
    def __init__(self, message: str) -> None:
        super().__init__(422, "INVALID_INPUT", message)


class NodeBusyError(SlicerNodeError):
    def __init__(self, message: str = "Slicer node is busy at maximum concurrency") -> None:
        super().__init__(503, "NODE_BUSY", message)


class OrcaUnavailableError(SlicerNodeError):
    def __init__(self, message: str = "OrcaSlicer CLI is unavailable on this node") -> None:
        super().__init__(503, "ORCA_UNAVAILABLE", message)


class SliceTimeoutError(SlicerNodeError):
    def __init__(self, message: str) -> None:
        super().__init__(504, "SLICE_TIMEOUT", message)


class SliceExecutionError(SlicerNodeError):
    def __init__(self, message: str) -> None:
        super().__init__(500, "SLICE_FAILED", message)


def validate_orca_cli_path(cli_path: str) -> str:
    """Ensure cli_path points to an allowlisted OrcaSlicer binary name."""
    cleaned = (cli_path or "").strip()
    if not cleaned or any(ch in cleaned for ch in ("\x00", "\r", "\n")):
        raise ValueError("Invalid OrcaSlicer executable path")

    normalized = cleaned.replace("\\", "/")
    basename = normalized.rsplit("/", 1)[-1].lower()
    if basename in ALLOWED_ORCA_CLI_BASENAMES:
        return cleaned
    if basename == "apprun" and "orca" in normalized.lower():
        return cleaned

    raise ValueError(
        f"Executable '{cleaned}' is not an allowed OrcaSlicer binary "
        f"(allowed: {', '.join(sorted(ALLOWED_ORCA_CLI_BASENAMES))}, or AppRun under an Orca path)"
    )


def _resolve_executable(validated_path: str) -> Optional[str]:
    if "/" in validated_path or "\\" in validated_path:
        cand = Path(validated_path)
        return str(cand) if cand.is_file() else None
    resolved = shutil.which(validated_path)
    if resolved is None and Path(validated_path).is_file():
        return validated_path
    return resolved


def probe_orcaslicer(cli_path: Optional[str] = None) -> tuple[bool, Optional[str], str]:
    """Probe an OrcaSlicer CLI binary with --help (timeout 15s) and report availability/version."""
    raw_path = (cli_path or "").strip() or detect_orca_cli_path() or ""
    if not raw_path:
        return False, None, "OrcaSlicer binary not found"

    try:
        validated = validate_orca_cli_path(raw_path)
    except ValueError as exc:
        return False, None, str(exc)

    resolved = _resolve_executable(validated)
    if not resolved:
        return False, None, f"OrcaSlicer binary not found at '{validated}'"

    try:
        proc = subprocess.run(
            [resolved, "--help"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except FileNotFoundError:
        return False, None, f"OrcaSlicer binary not found at '{resolved}'"
    except subprocess.TimeoutExpired:
        return False, None, f"OrcaSlicer probe timed out after 15s ('{resolved}')"
    except OSError as exc:
        return False, None, f"Failed to execute OrcaSlicer '{resolved}': {exc}"

    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    version: Optional[str] = None
    ver_match = re.search(
        r"(?:OrcaSlicer|orca-slicer)[^\r\n]*?\bv?(\d+\.\d+\.\d+(?:[-+._a-zA-Z0-9]*)?)",
        combined,
        re.IGNORECASE,
    )
    if not ver_match:
        ver_match = re.search(
            r"\bversion[:\s]+v?(\d+\.\d+\.\d+(?:[-+._a-zA-Z0-9]*)?)",
            combined,
            re.IGNORECASE,
        )
    if ver_match:
        version = ver_match.group(1)

    if proc.returncode != 0:
        err_text = (proc.stderr or proc.stdout or "").strip()
        snippet = err_text.splitlines()[0][:240] if err_text else ""
        detail = (
            f"OrcaSlicer exited with code {proc.returncode}: {snippet}"
            if snippet
            else f"OrcaSlicer exited with code {proc.returncode}"
        )
        return False, version, detail

    detail = f"OrcaSlicer CLI ready ({version})" if version else f"OrcaSlicer CLI ready ({resolved})"
    return True, version, detail


def sanitize_filename_stem(filename: str, fallback: str = "model") -> str:
    """Extract a safe ASCII/alphanumeric filename stem for temp files and response headers."""
    base = Path((filename or "").replace("\\", "/")).name
    for suffix in (".gcode.3mf", ".3mf", ".stl", ".gcode"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)]
            break
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._-")
    return cleaned[:80] or fallback


def _is_safe_zip_member(name: str) -> bool:
    if not name or "\x00" in name or name.startswith(("/", "\\")):
        return False
    parts = PurePosixPath(name.replace("\\", "/")).parts
    return ".." not in parts


def extract_gcode_from_output_dir(out_dir: Path, fallback_stem: str = "output") -> tuple[bytes, str]:
    """Extract produced G-code bytes and filename from *.gcode or *.gcode.3mf safely."""
    gcodes = sorted(p for p in out_dir.rglob("*.gcode") if p.is_file())
    if gcodes:
        data = gcodes[0].read_bytes()
        if data:
            return data, gcodes[0].name

    gcode_3mfs = sorted(p for p in out_dir.rglob("*.gcode.3mf") if p.is_file())
    for archive_path in gcode_3mfs:
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                infos = sorted(
                    (
                        info
                        for info in zf.infolist()
                        if not info.is_dir()
                        and info.filename.lower().endswith(".gcode")
                        and _is_safe_zip_member(info.filename)
                    ),
                    key=lambda item: item.filename,
                )
                for info in infos:
                    if info.file_size > _MAX_EXTRACTED_GCODE_BYTES:
                        raise SliceExecutionError("Extracted G-code archive entry exceeds safety size limit")
                    data = zf.read(info.filename)
                    if data:
                        member_name = Path(info.filename.replace("\\", "/")).name
                        safe_name = f"{sanitize_filename_stem(member_name, fallback_stem)}.gcode"
                        return data, safe_name
        except SlicerNodeError:
            raise
        except Exception as exc:
            logger.warning("Failed reading .gcode.3mf archive %s: %s", archive_path, exc)

    raise SliceExecutionError("OrcaSlicer completed without producing a .gcode or .gcode.3mf file")


def build_mock_gcode(model_filename: str) -> tuple[bytes, str]:
    """Generate deterministic synthetic G-code with standard OrcaSlicer metric comments."""
    stem = sanitize_filename_stem(model_filename, "model")
    content = (
        f"; generated by Print-Web Slicer Node (mock mode) for {stem}\n"
        "; total filament used [g] = 12.34\n"
        "; estimated printing time (normal mode) = 25m 0s\n"
        "; total layers count = 60\n"
        "G90\n"
        "M83\n"
        "G28\n"
        "G1 X10 Y10 E0.5\n"
        "M84\n"
    )
    return content.encode("utf-8"), f"{stem}.gcode"


class SlicerRunner:
    """Manages concurrency-bounded OrcaSlicer CLI or mock slicing executions."""

    def __init__(
        self,
        *,
        mode: str = "orcaslicer",
        cli_path: Optional[str] = None,
        max_concurrency: int = 2,
        require_orca: bool = True,
        acquire_timeout_seconds: float = 0.05,
    ) -> None:
        self.mode = mode
        self.cli_path = cli_path
        self.max_concurrency = max(1, min(16, int(max_concurrency)))
        self.require_orca = require_orca
        self.acquire_timeout_seconds = max(0.001, float(acquire_timeout_seconds))

        self._semaphore = asyncio.Semaphore(self.max_concurrency)
        self.active_slices: int = 0
        self.total_slices_completed: int = 0
        self.total_slices_failed: int = 0

        self.orca_ready: bool = False
        self.orca_version: Optional[str] = None
        self.orca_detail: str = "Not probed yet"

    def refresh_probe(self) -> None:
        """Probe OrcaSlicer availability (or mark ready in mock mode when Orca is not required)."""
        if self.mode == "mock" and not self.require_orca:
            self.orca_ready = True
            self.orca_version = "mock"
            self.orca_detail = "Running in mock slicer mode"
            return

        ok, version, detail = probe_orcaslicer(self.cli_path)
        self.orca_ready = ok
        self.orca_version = version
        self.orca_detail = detail

    def build_slice_command(
        self,
        *,
        cli_executable: str,
        model_path: Path,
        out_dir: Path,
        machine_profile_path: Optional[Path] = None,
        process_profile_path: Optional[Path] = None,
        filament_profile_paths: Optional[list[Path]] = None,
    ) -> list[str]:
        cmd = [cli_executable, "--allow-newer-file", "--orient", "0", "--arrange", "0"]
        settings_files = [
            str(p) for p in (machine_profile_path, process_profile_path) if p is not None
        ]
        if settings_files:
            cmd.extend(["--load-settings", ";".join(settings_files)])
        if filament_profile_paths:
            cmd.extend(["--load-filaments", ";".join(str(p) for p in filament_profile_paths)])
        cmd.extend(["--outputdir", str(out_dir), "--slice", "0", str(model_path)])
        return cmd

    def _run_orcaslicer_sync(
        self,
        *,
        model_bytes: bytes,
        model_filename: str,
        machine_profile_bytes: Optional[bytes],
        process_profile_bytes: Optional[bytes],
        filament_profiles_bytes: list[bytes],
        timeout_seconds: int,
    ) -> tuple[bytes, str]:
        raw_cli = (self.cli_path or "").strip() or detect_orca_cli_path() or ""
        if not raw_cli:
            raise OrcaUnavailableError("OrcaSlicer CLI path is not configured or detected")
        try:
            validated_cli = validate_orca_cli_path(raw_cli)
        except ValueError as exc:
            raise OrcaUnavailableError(str(exc)) from exc

        suffix = ".3mf" if model_filename.lower().endswith(".3mf") else ".stl"
        stem = sanitize_filename_stem(model_filename, "model")

        with tempfile.TemporaryDirectory(prefix="pwsn_slice_") as tmp_dir_str:
            work_dir = Path(tmp_dir_str)
            out_dir = work_dir / "out"
            out_dir.mkdir(parents=True, exist_ok=True)

            model_path = work_dir / f"{stem}{suffix}"
            model_path.write_bytes(model_bytes)

            machine_path: Optional[Path] = None
            if machine_profile_bytes is not None:
                machine_path = work_dir / "machine.json"
                machine_path.write_bytes(machine_profile_bytes)

            process_path: Optional[Path] = None
            if process_profile_bytes is not None:
                process_path = work_dir / "process.json"
                process_path.write_bytes(process_profile_bytes)

            filament_paths: list[Path] = []
            for idx, raw_fil in enumerate(filament_profiles_bytes):
                fil_path = work_dir / f"filament_{idx}.json"
                fil_path.write_bytes(raw_fil)
                filament_paths.append(fil_path)

            cmd = self.build_slice_command(
                cli_executable=validated_cli,
                model_path=model_path,
                out_dir=out_dir,
                machine_profile_path=machine_path,
                process_profile_path=process_path,
                filament_profile_paths=filament_paths or None,
            )

            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(work_dir),
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
            except FileNotFoundError as exc:
                raise OrcaUnavailableError(f"OrcaSlicer executable not found: {validated_cli}") from exc
            except subprocess.TimeoutExpired as exc:
                raise SliceTimeoutError(f"OrcaSlicer timed out after {timeout_seconds}s") from exc
            except OSError as exc:
                raise SliceExecutionError(f"Failed to launch OrcaSlicer: {exc}") from exc

            if proc.returncode != 0:
                err_output = (proc.stderr or proc.stdout or "").strip()
                snippet = err_output[:_MAX_STDERR_SNIPPET_CHARS]
                msg = (
                    f"OrcaSlicer exited with code {proc.returncode}: {snippet}"
                    if snippet
                    else f"OrcaSlicer exited with code {proc.returncode}"
                )
                raise SliceExecutionError(msg)

            return extract_gcode_from_output_dir(out_dir, fallback_stem=stem)

    async def slice_model(
        self,
        *,
        model_bytes: bytes,
        model_filename: str,
        machine_profile_bytes: Optional[bytes] = None,
        process_profile_bytes: Optional[bytes] = None,
        filament_profiles_bytes: Optional[list[bytes]] = None,
        timeout_seconds: int = 180,
    ) -> tuple[bytes, str, int]:
        """Execute a single slice job under the concurrency semaphore."""
        if not model_bytes:
            raise InvalidSliceInputError("Uploaded model file is empty")

        if self.mode != "mock" and not self.orca_ready:
            raise OrcaUnavailableError(self.orca_detail)

        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self.acquire_timeout_seconds)
        except TimeoutError as exc:
            raise NodeBusyError() from exc

        started = time.monotonic()
        self.active_slices += 1
        try:
            if self.mode == "mock":
                gcode_bytes, gcode_filename = await asyncio.to_thread(build_mock_gcode, model_filename)
            else:
                gcode_bytes, gcode_filename = await asyncio.to_thread(
                    self._run_orcaslicer_sync,
                    model_bytes=model_bytes,
                    model_filename=model_filename,
                    machine_profile_bytes=machine_profile_bytes,
                    process_profile_bytes=process_profile_bytes,
                    filament_profiles_bytes=list(filament_profiles_bytes or []),
                    timeout_seconds=timeout_seconds,
                )
            duration_ms = max(1, int(round((time.monotonic() - started) * 1000)))
            self.total_slices_completed += 1
            return gcode_bytes, gcode_filename, duration_ms
        except SlicerNodeError:
            self.total_slices_failed += 1
            raise
        except Exception as exc:
            self.total_slices_failed += 1
            raise SliceExecutionError(f"Unexpected slicer error: {exc}") from exc
        finally:
            self.active_slices = max(0, self.active_slices - 1)
            self._semaphore.release()
