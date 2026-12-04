import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../client';

describe('API client cache-control bypass for mutable job endpoints', () => {
  const fetchSpy = vi.fn();

  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem('printweb_token', 'test-jwt');
    fetchSpy.mockReset();
    vi.stubGlobal('fetch', fetchSpy);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('uses cache: no-store for gcode text and supports optional cache-bust query param', async () => {
    fetchSpy.mockImplementation(async () => new Response('G1 X10 Y10\n', { status: 200 }));

    const text1 = await api.fetchJobGcodeText(42);
    expect(text1).toBe('G1 X10 Y10\n');
    expect(fetchSpy).toHaveBeenNthCalledWith(
      1,
      '/api/jobs/42/gcode',
      expect.objectContaining({ cache: 'no-store' })
    );

    const text2 = await api.fetchJobGcodeText(42, 3);
    expect(text2).toBe('G1 X10 Y10\n');
    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/api/jobs/42/gcode?v=3',
      expect.objectContaining({ cache: 'no-store' })
    );
  });

  it('uses cache: no-store for part mesh, job mesh, and job STL buffers', async () => {
    const buf = new ArrayBuffer(8);
    fetchSpy.mockImplementation(async () => new Response(buf, { status: 200 }));

    await api.fetchPartMeshBuffer('/api/jobs/42/parts/9/mesh');
    expect(fetchSpy).toHaveBeenNthCalledWith(
      1,
      '/api/jobs/42/parts/9/mesh',
      expect.objectContaining({ cache: 'no-store' })
    );

    await api.fetchPartMeshBuffer('/api/jobs/42/parts/9/mesh?full=true', 2);
    expect(fetchSpy).toHaveBeenNthCalledWith(
      2,
      '/api/jobs/42/parts/9/mesh?full=true&v=2',
      expect.objectContaining({ cache: 'no-store' })
    );

    await api.fetchJobMeshBuffer(42, 5);
    expect(fetchSpy).toHaveBeenNthCalledWith(
      3,
      '/api/jobs/42/mesh?v=5',
      expect.objectContaining({ cache: 'no-store' })
    );

    await api.fetchJobStlBuffer(42);
    expect(fetchSpy).toHaveBeenNthCalledWith(
      4,
      '/api/jobs/42/stl',
      expect.objectContaining({ cache: 'no-store' })
    );
  });
});
