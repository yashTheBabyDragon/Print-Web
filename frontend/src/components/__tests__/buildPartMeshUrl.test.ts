import { describe, expect, it } from 'vitest';
import { buildPartMeshUrl } from '../BuildPlate3D';

describe('buildPartMeshUrl', () => {
  it('returns the original mesh URL when fullMesh is false', () => {
    expect(buildPartMeshUrl('/api/jobs/7/parts/12/mesh', false)).toBe('/api/jobs/7/parts/12/mesh');
    expect(buildPartMeshUrl('/api/jobs/7/parts/12/mesh?v=4', false)).toBe(
      '/api/jobs/7/parts/12/mesh?v=4'
    );
  });

  it('appends full=true cleanly with or without existing query params', () => {
    expect(buildPartMeshUrl('/api/jobs/7/parts/12/mesh', true)).toBe(
      '/api/jobs/7/parts/12/mesh?full=true'
    );
    expect(buildPartMeshUrl('/api/jobs/7/parts/12/mesh?v=4', true)).toBe(
      '/api/jobs/7/parts/12/mesh?v=4&full=true'
    );
    expect(buildPartMeshUrl('/api/jobs/7/parts/12/mesh?full=false&v=4', true)).toBe(
      '/api/jobs/7/parts/12/mesh?full=true&v=4'
    );
  });
});
