"""Deterministic 2D MaxRects Best-Short-Side-Fit build-plate auto-arrangement."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class ArrangePartInput:
    """2D footprint dimensions of a single part before placement."""

    part_id: int
    size_x_mm: float
    size_y_mm: float
    sort_order: int = 0


@dataclass(frozen=True)
class ArrangePartPlacement:
    """Computed bed center placement and optional +90 deg Z rotation flag."""

    part_id: int
    pos_x_mm: float
    pos_y_mm: float
    rotated_90: bool
    overflow: bool


def rotate_quat_z_90(
    quat_x: float,
    quat_y: float,
    quat_z: float,
    quat_w: float,
) -> tuple[float, float, float, float]:
    """Left-multiply quaternion (x, y, z, w) by a +90 deg rotation around the +Z axis."""
    s = math.sqrt(0.5)  # sin(45 deg) == cos(45 deg)
    # q_z90 = (x=0, y=0, z=s, w=s)
    nx = s * quat_x - s * quat_y
    ny = s * quat_y + s * quat_x
    nz = s * quat_z + s * quat_w
    nw = s * quat_w - s * quat_z
    norm = math.sqrt(nx * nx + ny * ny + nz * nz + nw * nw)
    if norm > 1e-8:
        nx /= norm
        ny /= norm
        nz /= norm
        nw /= norm
    return (round(nx, 6), round(ny, 6), round(nz, 6), round(nw, 6))


def _rects_intersect(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw - 1e-6 and ax + aw > bx + 1e-6 and ay < by + bh - 1e-6 and ay + ah > by + 1e-6


def _is_contained(inner: tuple[float, float, float, float], outer: tuple[float, float, float, float]) -> bool:
    ix, iy, iw, ih = inner
    ox, oy, ow, oh = outer
    return (
        ix >= ox - 1e-6
        and iy >= oy - 1e-6
        and ix + iw <= ox + ow + 1e-6
        and iy + ih <= oy + oh + 1e-6
    )


def _split_free_rects(
    free_rects: list[tuple[float, float, float, float]],
    placed: tuple[float, float, float, float],
) -> list[tuple[float, float, float, float]]:
    px, py, pw, ph = placed
    next_rects: list[tuple[float, float, float, float]] = []

    for fx, fy, fw, fh in free_rects:
        if not _rects_intersect((fx, fy, fw, fh), placed):
            next_rects.append((fx, fy, fw, fh))
            continue

        # Left split
        if px > fx + 1e-5:
            next_rects.append((fx, fy, px - fx, fh))
        # Right split
        if px + pw < fx + fw - 1e-5:
            next_rects.append((px + pw, fy, (fx + fw) - (px + pw), fh))
        # Bottom split
        if py > fy + 1e-5:
            next_rects.append((fx, fy, fw, py - fy))
        # Top split
        if py + ph < fy + fh - 1e-5:
            next_rects.append((fx, py + ph, fw, (fy + fh) - (py + ph)))

    # Prune rects strictly contained within another free rect
    pruned: list[tuple[float, float, float, float]] = []
    for i, r in enumerate(next_rects):
        if r[2] <= 1e-5 or r[3] <= 1e-5:
            continue
        contained = False
        for j, other in enumerate(next_rects):
            if i != j and _is_contained(r, other):
                if not (_is_contained(other, r) and j > i):
                    contained = True
                    break
        if not contained:
            pruned.append(r)
    return pruned


def _pack_with_margin(
    ordered: list[ArrangePartInput],
    *,
    bed_w: float,
    bed_h: float,
    spacing: float,
    allow_rotation: bool,
    margin_mm: float,
) -> tuple[list[tuple[int, float, float, float, float, bool]], list[ArrangePartInput]]:
    """Run one MaxRects BSSF pass inside [bed_w - 2*margin, bed_h - 2*margin]."""
    usable_w = max(1.0, bed_w - 2.0 * margin_mm)
    usable_h = max(1.0, bed_h - 2.0 * margin_mm)
    bin_w = usable_w + spacing
    bin_h = usable_h + spacing
    free_rects: list[tuple[float, float, float, float]] = [(0.0, 0.0, bin_w, bin_h)]

    fitted: list[tuple[int, float, float, float, float, bool]] = []
    overflow_items: list[ArrangePartInput] = []

    for p in ordered:
        w = max(0.5, float(p.size_x_mm))
        h = max(0.5, float(p.size_y_mm))
        pw = w + spacing
        ph = h + spacing

        best_score: tuple[float, float, float, float, int] | None = None
        best_choice: tuple[float, float, float, float, float, float, bool] | None = None

        for fx, fy, fw, fh in free_rects:
            # 0 deg orientation
            if pw <= fw + 1e-5 and ph <= fh + 1e-5:
                rem_x = abs(fw - pw)
                rem_y = abs(fh - ph)
                score = (min(rem_x, rem_y), max(rem_x, rem_y), fy, fx, 0)
                if best_score is None or score < best_score:
                    best_score = score
                    best_choice = (fx, fy, pw, ph, w, h, False)

            # 90 deg Z-rotation
            if allow_rotation and abs(w - h) > 1e-4:
                if ph <= fw + 1e-5 and pw <= fh + 1e-5:
                    rem_x = abs(fw - ph)
                    rem_y = abs(fh - pw)
                    score = (min(rem_x, rem_y), max(rem_x, rem_y), fy, fx, 1)
                    if best_score is None or score < best_score:
                        best_score = score
                        best_choice = (fx, fy, ph, pw, h, w, True)

        if best_choice is None:
            overflow_items.append(p)
            continue

        bx, by, bpw, bph, actual_w, actual_h, rotated_90 = best_choice
        fitted.append((p.part_id, bx, by, actual_w, actual_h, rotated_90))
        free_rects = _split_free_rects(free_rects, (bx, by, bpw, bph))

    return fitted, overflow_items


def arrange_parts_2d(
    parts: list[ArrangePartInput],
    *,
    bed_x_mm: float,
    bed_y_mm: float,
    spacing_mm: float = 6.0,
    allow_rotation: bool = True,
    bed_margin_mm: float = 8.0,
) -> list[ArrangePartPlacement]:
    """Pack parts deterministically via MaxRects BSSF centered around (0, 0).

    Preserves a preferred bed-edge margin (default 8 mm) so skirts and organic
    tree supports stay cleanly inside the printable area, falling back to
    zero-margin packing only when doing so fits more parts onto the bed.
    Parts that do not fit inside the bed are placed in a clean non-overlapping
    row just outside the +Y edge of the bed rather than being dropped or stacked.
    """
    if not parts:
        return []

    spacing = max(0.0, float(spacing_mm))
    bed_w = max(1.0, float(bed_x_mm))
    bed_h = max(1.0, float(bed_y_mm))

    # Single part stays centered at (0, 0); rotate 90 deg only if it only fits rotated
    if len(parts) == 1:
        p = parts[0]
        w = max(0.5, float(p.size_x_mm))
        h = max(0.5, float(p.size_y_mm))
        fits_normal = w <= bed_w + 0.05 and h <= bed_h + 0.05
        fits_rot = allow_rotation and (h <= bed_w + 0.05 and w <= bed_h + 0.05)
        rotated = (not fits_normal) and fits_rot
        overflow = not (fits_normal or fits_rot)
        return [
            ArrangePartPlacement(
                part_id=p.part_id,
                pos_x_mm=0.0,
                pos_y_mm=0.0,
                rotated_90=rotated,
                overflow=overflow,
            )
        ]

    ordered = sorted(
        parts,
        key=lambda p: (
            -max(float(p.size_x_mm), float(p.size_y_mm)),
            -(float(p.size_x_mm) * float(p.size_y_mm)),
            p.sort_order,
            p.part_id,
        ),
    )

    preferred_margin = max(0.0, min(float(bed_margin_mm), 0.15 * min(bed_w, bed_h)))
    fitted, overflow_items = _pack_with_margin(
        ordered,
        bed_w=bed_w,
        bed_h=bed_h,
        spacing=spacing,
        allow_rotation=allow_rotation,
        margin_mm=preferred_margin,
    )
    if overflow_items and preferred_margin > 0.0:
        tight_fitted, tight_overflow = _pack_with_margin(
            ordered,
            bed_w=bed_w,
            bed_h=bed_h,
            spacing=spacing,
            allow_rotation=allow_rotation,
            margin_mm=0.0,
        )
        if len(tight_fitted) > len(fitted):
            fitted, overflow_items = tight_fitted, tight_overflow

    placements_by_id: dict[int, ArrangePartPlacement] = {}

    if fitted:
        min_x = min(x for _, x, _, _, _, _ in fitted)
        max_x = max(x + w for _, x, _, w, _, _ in fitted)
        min_y = min(y for _, _, y, _, _, _ in fitted)
        max_y = max(y + h for _, _, y, _, h, _ in fitted)
        cx_group = 0.5 * (min_x + max_x)
        cy_group = 0.5 * (min_y + max_y)

        for part_id, x, y, w, h, rotated_90 in fitted:
            center_x = round((x + 0.5 * w) - cx_group, 3)
            center_y = round((y + 0.5 * h) - cy_group, 3)
            placements_by_id[part_id] = ArrangePartPlacement(
                part_id=part_id,
                pos_x_mm=center_x,
                pos_y_mm=center_y,
                rotated_90=rotated_90,
                overflow=False,
            )

    if overflow_items:
        row_gap = max(spacing, 8.0)
        cursor_x = -0.5 * bed_w
        cursor_y = 0.5 * bed_h + row_gap
        row_height = 0.0
        for p in overflow_items:
            w = max(0.5, float(p.size_x_mm))
            h = max(0.5, float(p.size_y_mm))
            if cursor_x > -0.5 * bed_w and (cursor_x + w) > (0.5 * bed_w + 1e-5):
                cursor_x = -0.5 * bed_w
                cursor_y += row_height + row_gap
                row_height = 0.0
            placements_by_id[p.part_id] = ArrangePartPlacement(
                part_id=p.part_id,
                pos_x_mm=round(cursor_x + 0.5 * w, 3),
                pos_y_mm=round(cursor_y + 0.5 * h, 3),
                rotated_90=False,
                overflow=True,
            )
            cursor_x += w + row_gap
            row_height = max(row_height, h)

    return [placements_by_id[p.part_id] for p in parts]
