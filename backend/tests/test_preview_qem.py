"""Tests for QEM preview mesh decimation and fallback behavior (Issue #18)."""

from __future__ import annotations

import inspect
import logging
import sys
from pathlib import Path

import numpy as np
import pytest
import trimesh

from app.services.slicer import generate_preview_stl, run_auto_orient_with_preview


def test_preview_defaults_are_400k_and_200k() -> None:
    gen_sig = inspect.signature(generate_preview_stl)
    assert gen_sig.parameters["max_faces"].default == 400000
    assert gen_sig.parameters["target_faces"].default == 200000

    orient_sig = inspect.signature(run_auto_orient_with_preview)
    assert orient_sig.parameters["max_faces"].default == 400000
    assert orient_sig.parameters["target_faces"].default == 200000


def test_meshes_at_or_below_400k_faces_skip_preview(tmp_path: Path) -> None:
    # 134,680 faces (> old 120k threshold, <= new 400k threshold)
    mesh = trimesh.creation.uv_sphere(radius=15.0, count=[260, 260])
    assert 120_000 < len(mesh.faces) <= 400_000

    oriented_path = tmp_path / "oriented_134k.stl"
    preview_path = tmp_path / "preview_134k.stl"
    mesh.export(str(oriented_path), file_type="stl")

    created = generate_preview_stl(oriented_path, preview_path)
    assert created is False
    assert not preview_path.exists()

    # Also verify run_auto_orient_with_preview skips preview <= 400k faces
    _, has_preview = run_auto_orient_with_preview(oriented_path, tmp_path / "reoriented.stl", preview_path)
    assert has_preview is False
    assert not preview_path.exists()


def test_qem_decimation_preserves_watertight_topology_and_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sphere = trimesh.creation.icosphere(subdivisions=5, radius=20.0)
    assert len(sphere.faces) == 20_480
    assert sphere.is_watertight

    oriented_path = tmp_path / "icosphere.stl"
    preview_path = tmp_path / "icosphere_preview.stl"
    sphere.export(str(oriented_path), file_type="stl")

    with caplog.at_level(logging.INFO, logger="app.services.slicer"):
        created = generate_preview_stl(
            oriented_path,
            preview_path,
            max_faces=10_000,
            target_faces=5_000,
        )

    assert created is True
    assert preview_path.is_file()

    # Weld STL vertices on load (STL format stores 3 separate vertices per triangle)
    decimated = trimesh.load(str(preview_path), file_type="stl", force="mesh", process=True)
    assert 4_000 <= len(decimated.faces) <= 6_000
    assert decimated.is_watertight is True
    assert decimated.is_winding_consistent is True
    np.testing.assert_allclose(decimated.bounds, sphere.bounds, atol=0.05)

    # Verify structured metrics logging
    preview_logs = [rec.getMessage() for rec in caplog.records if "generate_preview_stl:" in rec.getMessage()]
    assert len(preview_logs) == 1
    msg = preview_logs[0]
    assert "orig_faces=20480" in msg
    assert f"preview_faces={len(decimated.faces)}" in msg
    assert "method=qem" in msg
    assert "elapsed_ms=" in msg


def test_fallback_to_grid_when_fast_simplification_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import fast_simplification

    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("simulated qem failure")

    monkeypatch.setattr(fast_simplification, "simplify", _boom)

    sphere = trimesh.creation.icosphere(subdivisions=5, radius=20.0)
    oriented_path = tmp_path / "sphere_err.stl"
    preview_path = tmp_path / "sphere_err_preview.stl"
    sphere.export(str(oriented_path), file_type="stl")

    with caplog.at_level(logging.INFO, logger="app.services.slicer"):
        created = generate_preview_stl(
            oriented_path,
            preview_path,
            max_faces=10_000,
            target_faces=5_000,
        )

    assert created is True
    assert preview_path.is_file()
    fallback_mesh = trimesh.load(str(preview_path), file_type="stl", force="mesh", process=False)
    assert 0 < len(fallback_mesh.faces) <= 10_000
    np.testing.assert_allclose(fallback_mesh.bounds, sphere.bounds, atol=1e-4)

    preview_logs = [rec.getMessage() for rec in caplog.records if "generate_preview_stl:" in rec.getMessage()]
    assert len(preview_logs) == 1
    assert "method=grid_fallback" in preview_logs[0]


def test_fallback_to_grid_when_fast_simplification_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setitem(sys.modules, "fast_simplification", None)

    sphere = trimesh.creation.icosphere(subdivisions=5, radius=20.0)
    oriented_path = tmp_path / "sphere_missing.stl"
    preview_path = tmp_path / "sphere_missing_preview.stl"
    sphere.export(str(oriented_path), file_type="stl")

    with caplog.at_level(logging.INFO, logger="app.services.slicer"):
        created = generate_preview_stl(
            oriented_path,
            preview_path,
            max_faces=10_000,
            target_faces=5_000,
        )

    assert created is True
    assert preview_path.is_file()
    fallback_mesh = trimesh.load(str(preview_path), file_type="stl", force="mesh", process=False)
    assert 0 < len(fallback_mesh.faces) <= 10_000

    preview_logs = [rec.getMessage() for rec in caplog.records if "generate_preview_stl:" in rec.getMessage()]
    assert len(preview_logs) == 1
    assert "method=grid_fallback" in preview_logs[0]
