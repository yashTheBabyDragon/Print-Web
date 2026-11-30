export interface PartBox2D {
  id: number;
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
}

export interface PartBounds3D {
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  minZ: number;
  maxZ: number;
  outOfBounds?: boolean;
}

export interface MergedBounds3D {
  widthMm: number;
  depthMm: number;
  heightMm: number;
  minX: number;
  maxX: number;
  minY: number;
  maxY: number;
  minZ: number;
  maxZ: number;
  outOfBounds: boolean;
}

export interface BedBoundsConstraint {
  bedX: number;
  bedY: number;
  bedZ: number;
  epsilon?: number;
}

/**
 * Returns sorted unique IDs of parts whose XY axis-aligned bounding boxes overlap
 * by strictly more than `epsilon` mm on both X and Y axes.
 */
export function computeOverlappingPartIds(boxes: PartBox2D[], epsilon = 0.05): number[] {
  if (boxes.length < 2) return [];
  const tol = Math.max(0, epsilon);
  const overlapping = new Set<number>();

  for (let i = 0; i < boxes.length; i++) {
    const a = boxes[i];
    if (a.maxX - a.minX <= tol || a.maxY - a.minY <= tol) continue;

    for (let j = i + 1; j < boxes.length; j++) {
      const b = boxes[j];
      if (b.maxX - b.minX <= tol || b.maxY - b.minY <= tol) continue;

      const overlapX = Math.min(a.maxX, b.maxX) - Math.max(a.minX, b.minX);
      if (overlapX <= tol) continue;

      const overlapY = Math.min(a.maxY, b.maxY) - Math.max(a.minY, b.minY);
      if (overlapY <= tol) continue;

      overlapping.add(a.id);
      overlapping.add(b.id);
    }
  }

  return Array.from(overlapping).sort((a, b) => a - b);
}

/**
 * Computes the union 3D bounding box and dimensions across all part boxes.
 * `outOfBounds` is true if any individual part is flagged out of bounds or if
 * the union exceeds the optional bed constraints.
 */
export function mergeBounds3D(
  boxes: ReadonlyArray<PartBounds3D>,
  bed?: BedBoundsConstraint
): MergedBounds3D {
  if (boxes.length === 0) {
    return {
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
    };
  }

  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  let minZ = Infinity;
  let maxZ = -Infinity;
  let anyOob = false;

  for (let i = 0; i < boxes.length; i++) {
    const b = boxes[i];
    if (b.minX < minX) minX = b.minX;
    if (b.maxX > maxX) maxX = b.maxX;
    if (b.minY < minY) minY = b.minY;
    if (b.maxY > maxY) maxY = b.maxY;
    if (b.minZ < minZ) minZ = b.minZ;
    if (b.maxZ > maxZ) maxZ = b.maxZ;
    if (b.outOfBounds) anyOob = true;
  }

  if (bed) {
    const eps = bed.epsilon ?? 0.05;
    const halfX = bed.bedX / 2;
    const halfY = bed.bedY / 2;
    if (
      minX < -halfX - eps ||
      maxX > halfX + eps ||
      minY < -halfY - eps ||
      maxY > halfY + eps ||
      minZ < -eps ||
      maxZ > bed.bedZ + eps
    ) {
      anyOob = true;
    }
  }

  return {
    widthMm: Math.max(0, maxX - minX),
    depthMm: Math.max(0, maxY - minY),
    heightMm: Math.max(0, maxZ - minZ),
    minX,
    maxX,
    minY,
    maxY,
    minZ,
    maxZ,
    outOfBounds: anyOob,
  };
}
