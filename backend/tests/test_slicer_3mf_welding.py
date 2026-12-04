"""Regression tests for Issue #17: 3MF vertex welding, chunked XML streaming, and OrcaSlicer warning logs."""

from __future__ import annotations

import io
import json
import logging
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import numpy as np
import pytest
import trimesh

from app.models import Filament, OrcaProfile, Printer, PrinterSlot
from app.services.slicer import MockTrimeshSlicer, OrcaSlicerCliAdapter, PlatePartSliceSpec


_MODEL_NS = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"


def _binary_stl_unwelded(mesh: trimesh.Trimesh) -> tuple[bytes, trimesh.Trimesh]:
    """Export mesh to binary STL and reload with process=False (triangle soup)."""
    buf = io.BytesIO()
    mesh.export(buf, file_type="stl")
    raw_bytes = buf.getvalue()
    unwelded = trimesh.load(io.BytesIO(raw_bytes), file_type="stl", force="mesh", process=False)
    assert isinstance(unwelded, trimesh.Trimesh)
    return raw_bytes, unwelded


def _parse_3mf_objects(three_mf_path: Path) -> tuple[set[str], list[tuple[np.ndarray, np.ndarray]], ET.Element, str]:
    """Extract archive names, parsed object (verts, faces) arrays, model root, and settings XML."""
    with zipfile.ZipFile(three_mf_path, "r") as zf:
        names = set(zf.namelist())
        model_root = ET.fromstring(zf.read("3D/3dmodel.model"))
        settings_xml = zf.read("Metadata/model_settings.config").decode("utf-8")

    objects: list[tuple[np.ndarray, np.ndarray]] = []
    for obj_el in model_root.findall(f".//{_MODEL_NS}object"):
        verts = [
            [float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])]
            for v in obj_el.findall(f".//{_MODEL_NS}vertex")
        ]
        faces = [
            [int(t.attrib["v1"]), int(t.attrib["v2"]), int(t.attrib["v3"])]
            for t in obj_el.findall(f".//{_MODEL_NS}triangle")
        ]
        objects.append((np.asarray(verts, dtype=np.float64), np.asarray(faces, dtype=np.int64)))
    return names, objects, model_root, settings_xml


@pytest.mark.parametrize(
    "source_mesh",
    [
        trimesh.creation.box(extents=[24.0, 18.0, 12.0]),
        trimesh.creation.icosphere(subdivisions=4, radius=15.0),
    ],
    ids=["box", "icosphere_subdiv4"],
)
def test_package_plate_3mf_welds_unwelded_stl_and_preserves_watertightness(
    tmp_path: Path, source_mesh: trimesh.Trimesh
):
    _, raw_mesh = _binary_stl_unwelded(source_mesh)
    face_count = len(raw_mesh.faces)
    assert len(raw_mesh.vertices) == 3 * face_count
    assert not raw_mesh.is_watertight

    orig_verts = raw_mesh.vertices.copy()
    orig_faces = raw_mesh.faces.copy()

    adapter = OrcaSlicerCliAdapter(cli_path="/opt/orca/orca-slicer")
    out_3mf = tmp_path / "welded_single.3mf"
    adapter._package_plate_3mf(
        [(raw_mesh, 2)],
        out_3mf,
        is_multicolor=False,
        bed_offset_xy=(125.0, 105.0),
    )

    # Caller mesh arrays must never be mutated
    assert np.array_equal(raw_mesh.vertices, orig_verts)
    assert np.array_equal(raw_mesh.faces, orig_faces)

    names, objects, _, settings_xml = _parse_3mf_objects(out_3mf)
    assert names == {
        "[Content_Types].xml",
        "_rels/.rels",
        "3D/3dmodel.model",
        "Metadata/model_settings.config",
    }
    assert len(objects) == 1

    xml_verts, xml_faces = objects[0]
    assert len(xml_faces) == face_count
    assert len(xml_verts) < 3 * face_count
    assert len(xml_verts) == len(source_mesh.vertices)

    reconstructed = trimesh.Trimesh(vertices=xml_verts, faces=xml_faces, process=False)
    assert reconstructed.is_watertight
    open_boundaries = trimesh.grouping.group_rows(reconstructed.edges_sorted, require_count=1)
    assert len(open_boundaries) == 0

    # Bed offset translation applied cleanly
    center_xy = 0.5 * (xml_verts.min(axis=0)[:2] + xml_verts.max(axis=0)[:2])
    assert center_xy[0] == pytest.approx(125.0, abs=1e-3)
    assert center_xy[1] == pytest.approx(105.0, abs=1e-3)

    assert 'key="extruder" value="2"' in settings_xml
    assert 'key="enable_prime_tower" value="0"' in settings_xml


def test_package_plate_3mf_strips_degenerate_triangles_and_streams_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # Mesh with a near-zero sliver triangle whose 2 vertices collapse on merge
    verts = np.array(
        [
            [0.0, 0.0, 0.0],
            [10.0, 0.0, 0.0],
            [0.0, 10.0, 0.0],
            [0.0, 0.0, 10.0],
            [0.0, 0.0, 1e-11],
        ],
        dtype=np.float64,
    )
    faces = np.array(
        [
            [0, 2, 1],
            [0, 1, 3],
            [1, 2, 3],
            [2, 0, 3],
            [0, 1, 4],  # collapses to repeated index (0, 1, 0) after merge
        ],
        dtype=np.int64,
    )
    sliver_mesh = trimesh.Trimesh(vertices=verts, faces=faces, process=False)

    # Second mesh exercises multi-chunk streaming (> chunk size vertices and faces)
    _, sphere_raw = _binary_stl_unwelded(trimesh.creation.icosphere(subdivisions=4, radius=12.0))
    monkeypatch.setattr(OrcaSlicerCliAdapter, "_XML_STREAM_CHUNK_SIZE", 500)

    adapter = OrcaSlicerCliAdapter(cli_path="/opt/orca/orca-slicer")
    out_3mf = tmp_path / "mmu_plate.3mf"
    adapter._package_plate_3mf(
        [(sliver_mesh, 1), (sphere_raw, 4)],
        out_3mf,
        is_multicolor=True,
        bed_offset_xy=(0.0, 0.0),
    )

    names, objects, model_root, settings_xml = _parse_3mf_objects(out_3mf)
    assert "[Content_Types].xml" in names
    assert "_rels/.rels" in names
    assert "3D/3dmodel.model" in names
    assert "Metadata/model_settings.config" in names
    assert len(objects) == 2

    # Degenerate sliver face stripped, tetrahedron remains watertight
    tet_verts, tet_faces = objects[0]
    assert len(tet_verts) == 4
    assert len(tet_faces) == 4
    assert np.all(tet_faces[:, 0] != tet_faces[:, 1])
    assert np.all(tet_faces[:, 1] != tet_faces[:, 2])
    assert np.all(tet_faces[:, 2] != tet_faces[:, 0])
    assert trimesh.Trimesh(vertices=tet_verts, faces=tet_faces, process=False).is_watertight

    # Chunked sphere remains welded and watertight
    sph_verts, sph_faces = objects[1]
    assert len(sph_verts) == 2562
    assert len(sph_faces) == 5120
    sph_recon = trimesh.Trimesh(vertices=sph_verts, faces=sph_faces, process=False)
    assert sph_recon.is_watertight
    assert len(trimesh.grouping.group_rows(sph_recon.edges_sorted, require_count=1)) == 0

    build_items = model_root.findall(f".//{_MODEL_NS}build/{_MODEL_NS}item")
    assert [(el.attrib["objectid"], el.attrib["printable"]) for el in build_items] == [
        ("1", "1"),
        ("2", "1"),
    ]
    assert 'key="extruder" value="1"' in settings_xml
    assert 'key="extruder" value="4"' in settings_xml
    assert 'key="enable_prime_tower" value="1"' in settings_xml


def test_apply_transform_keeps_process_false_for_fast_bounds(tmp_path: Path):
    stl_bytes, _ = _binary_stl_unwelded(trimesh.creation.box(extents=[10.0, 10.0, 10.0]))
    stl_path = tmp_path / "box.stl"
    stl_path.write_bytes(stl_bytes)

    geom = MockTrimeshSlicer()
    transformed, bounds = geom.apply_transform(
        oriented_stl_path=stl_path,
        pos_x_mm=5.0,
        pos_y_mm=-3.0,
        quat_x=0.0,
        quat_y=0.0,
        quat_z=0.0,
        quat_w=1.0,
        scale=1.0,
    )
    assert len(transformed.vertices) == 3 * len(transformed.faces)
    assert not transformed.is_watertight
    assert bounds.min_z == pytest.approx(0.0, abs=1e-4)


def _make_test_printer_and_slots(tmp_path: Path) -> tuple[Printer, PrinterSlot, PrinterSlot, OrcaProfile, OrcaProfile, OrcaProfile]:
    machine_json = tmp_path / "machine.json"
    machine_json.write_text(
        json.dumps(
            {
                "type": "machine",
                "from": "User",
                "name": "Voron MMU",
                "printable_area": ["0x0", "300x0", "300x300", "0x300"],
                "nozzle_diameter": ["0.4"],
            }
        ),
        encoding="utf-8",
    )
    process_json = tmp_path / "process.json"
    process_json.write_text(json.dumps({"type": "process", "from": "User", "layer_height": "0.20"}), encoding="utf-8")
    fil_json = tmp_path / "fil.json"
    fil_json.write_text(json.dumps({"type": "filament", "from": "User", "name": "PLA"}), encoding="utf-8")

    machine_p = OrcaProfile(name="Voron MMU", kind="machine", filename="machine.json", file_path=str(machine_json))
    process_p = OrcaProfile(name="Standard", kind="process", filename="process.json", file_path=str(process_json))
    fil_p = OrcaProfile(name="PLA", kind="filament", filename="fil.json", file_path=str(fil_json))

    printer = Printer(
        name="Voron",
        display_name="Voron MMU",
        fdm_monster_id="klipper-voron-mmu",
        printer_type="klipper",
        bed_x_mm=300.0,
        bed_y_mm=300.0,
        bed_z_mm=300.0,
        mmu_slots_count=4,
        machine_profile=machine_p,
        process_profile=process_p,
    )
    slot1 = PrinterSlot(
        slot_index=1,
        label="Slot 1",
        is_loaded=True,
        filament=Filament(name="Red", material="PLA", color_hex="#FF0000", filament_profile=fil_p),
    )
    slot2 = PrinterSlot(
        slot_index=2,
        label="Slot 2",
        is_loaded=True,
        filament=Filament(name="Blue", material="PLA", color_hex="#0000FF", filament_profile=fil_p),
    )
    return printer, slot1, slot2, machine_p, process_p, fil_p


def test_slice_mesh_and_slice_plate_log_nonempty_output_on_rc_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    adapter = OrcaSlicerCliAdapter(cli_path="/opt/orca/orca-slicer")
    stl_bytes, _ = _binary_stl_unwelded(trimesh.creation.box(extents=[20.0, 20.0, 15.0]))
    stl_a = tmp_path / "a.stl"
    stl_b = tmp_path / "b.stl"
    stl_a.write_bytes(stl_bytes)
    stl_b.write_bytes(stl_bytes)

    printer, slot1, slot2, machine_p, process_p, fil_p = _make_test_printer_and_slots(tmp_path)

    massive_stdout = "Warning: open edges repaired\n" + ("X" * 3000)
    stderr_msg = "Warning: object floating slightly above plate"

    def fake_run(cmd, capture_output, text, timeout, check):
        out_dir = Path(cmd[cmd.index("--outputdir") + 1])
        (out_dir / "plate.gcode").write_text(
            "; total filament used [g] = 10.00\n; estimated printing time (normal mode) = 20m 0s\n; total layer number: 50\nG28\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=massive_stdout, stderr=stderr_msg)

    monkeypatch.setattr("app.services.slicer.subprocess.run", fake_run)

    with caplog.at_level(logging.WARNING, logger="app.services.slicer"):
        adapter.slice_mesh(
            oriented_stl_path=stl_a,
            output_gcode_path=tmp_path / "single.gcode",
            printer=printer,
            slot=slot1,
            machine_profile=machine_p,
            process_profile=process_p,
            filament_profile=fil_p,
        )

    mesh_warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert any("OrcaSlicer slice_mesh stdout:" in m and "... [truncated]" in m for m in mesh_warnings)
    assert any("OrcaSlicer slice_mesh stderr:" in m and stderr_msg in m for m in mesh_warnings)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.services.slicer"):
        adapter.slice_plate(
            parts=[
                PlatePartSliceSpec(oriented_stl_path=stl_a, slot=slot1, pos_x_mm=-25.0, pos_y_mm=0.0),
                PlatePartSliceSpec(oriented_stl_path=stl_b, slot=slot2, pos_x_mm=25.0, pos_y_mm=0.0),
            ],
            output_gcode_path=tmp_path / "plate.gcode",
            printer=printer,
        )

    plate_warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert any("OrcaSlicer slice_plate stdout:" in m and "... [truncated]" in m for m in plate_warnings)
    assert any("OrcaSlicer slice_plate stderr:" in m and stderr_msg in m for m in plate_warnings)
