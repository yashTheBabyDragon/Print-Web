import { describe, expect, it } from 'vitest';
import { computeOverlappingPartIds, mergeBounds3D } from '../arrange';

describe('computeOverlappingPartIds', () => {
  it('returns empty array for fewer than 2 parts or well-separated parts', () => {
    expect(computeOverlappingPartIds([])).toEqual([]);
    expect(
      computeOverlappingPartIds([{ id: 1, minX: -10, maxX: 10, minY: -10, maxY: 10 }])
    ).toEqual([]);
    expect(
      computeOverlappingPartIds([
        { id: 1, minX: -30, maxX: -10, minY: -10, maxY: 10 },
        { id: 2, minX: 10, maxX: 30, minY: -10, maxY: 10 },
      ])
    ).toEqual([]);
  });

  it('ignores edge-touching or sub-epsilon floating-point grazes', () => {
    expect(
      computeOverlappingPartIds(
        [
          { id: 1, minX: 0, maxX: 20, minY: 0, maxY: 20 },
          { id: 2, minX: 19.97, maxX: 40, minY: 0, maxY: 20 },
        ],
        0.05
      )
    ).toEqual([]);
  });

  it('detects overlapping pairs and sorts unique IDs', () => {
    expect(
      computeOverlappingPartIds([
        { id: 12, minX: -10, maxX: 10, minY: -10, maxY: 10 },
        { id: 5, minX: 5, maxX: 25, minY: 5, maxY: 25 },
        { id: 9, minX: 40, maxX: 60, minY: 40, maxY: 60 },
      ])
    ).toEqual([5, 12]);
  });
});

describe('mergeBounds3D', () => {
  it('returns zero bounds for empty list', () => {
    expect(mergeBounds3D([])).toEqual({
      widthMm: 0,
      depthMm: 0,
      heightMm: 0,
      minX: 0,
      maxX: 0,
      minY: 0,
      maxY: 0,
      minZ: 0,
      maxZ: 0,
      outOfBounds: false,
    });
  });

  it('merges multiple part boxes into union dimensions and checks bed bounds', () => {
    const merged = mergeBounds3D(
      [
        { minX: -20, maxX: 0, minY: -15, maxY: 15, minZ: 0, maxZ: 10, outOfBounds: false },
        { minX: 10, maxX: 35, minY: -5, maxY: 25, minZ: 0, maxZ: 28, outOfBounds: false },
      ],
      { bedX: 250, bedY: 220, bedZ: 250 }
    );

    expect(merged.widthMm).toBe(55);
    expect(merged.depthMm).toBe(40);
    expect(merged.heightMm).toBe(28);
    expect(merged.outOfBounds).toBe(false);

    const oob = mergeBounds3D(
      [
        { minX: -20, maxX: 0, minY: -15, maxY: 15, minZ: 0, maxZ: 10 },
        { minX: 110, maxX: 140, minY: -5, maxY: 25, minZ: 0, maxZ: 28 },
      ],
      { bedX: 250, bedY: 220, bedZ: 250 }
    );
    expect(oob.outOfBounds).toBe(true);
  });
});
