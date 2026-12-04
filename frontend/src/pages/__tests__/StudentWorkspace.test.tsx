import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useEffect } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import type {
  MeshTransformState,
  PlateBoundsSummary,
  PlatePartItem,
  PreviewStatusState,
  WorkspaceMode,
} from '../../components/BuildPlate3D';
import { AuthProvider } from '../../context/AuthContext';
import { I18nProvider } from '../../i18n';
import type { JobDetail, JobPart, Printer, UserSummary } from '../../types/api';
import { StudentWorkspace } from '../StudentWorkspace';

type CapturedBuildPlateProps = {
  onDropFiles?: (files: File[]) => void;
  onArrange?: (opts: { spacingMm: number; allowRotation: boolean }) => void;
  onClonePart?: (partId: number, count: number) => void;
  onDeletePart?: (partId: number) => void;
  onReorientPart?: (partId: number) => void;
  onReSlice?: () => void;
  extruderColors?: Record<number, string>;
};

const capturedBuildPlateProps: CapturedBuildPlateProps[] = [];

vi.mock('../../components/BuildPlate3D', () => ({
  BuildPlate3D: (props: {
    jobId: number | null;
    parts: PlatePartItem[];
    selectedPartId: number | null;
    onSelectPart: (partId: number | null) => void;
    onPartTransformChange: (partId: number, next: MeshTransformState) => void;
    onPlateBoundsChange?: (summary: PlateBoundsSummary) => void;
    onDropFiles?: (files: File[]) => void;
    onArrange?: (opts: { spacingMm: number; allowRotation: boolean }) => void;
    onClonePart?: (partId: number, count: number) => void;
    onDeletePart?: (partId: number) => void;
    onReorientPart?: (partId: number) => void;
    onReSlice?: () => void;
    extruderColors?: Record<number, string>;
    workspaceMode?: WorkspaceMode;
    onWorkspaceModeChange?: (mode: WorkspaceMode) => void;
    canPreview?: boolean;
    sliceVersion?: number;
    sliceStale?: boolean;
    onPreviewStateChange?: (state: PreviewStatusState) => void;
  }) => {
    capturedBuildPlateProps.push({
      onDropFiles: props.onDropFiles,
      onArrange: props.onArrange,
      onClonePart: props.onClonePart,
      onDeletePart: props.onDeletePart,
      onReorientPart: props.onReorientPart,
      onReSlice: props.onReSlice,
      extruderColors: props.extruderColors,
    });
    const { jobId, sliceVersion, onPreviewStateChange } = props;
    useEffect(() => {
      if (jobId && sliceVersion && sliceVersion > 0) {
        onPreviewStateChange?.({ loading: false, ready: true, error: null, layerCount: 12 });
      }
    }, [jobId, sliceVersion, onPreviewStateChange]);

    return (
      <div
        data-testid="mock-build-plate"
        data-mode={props.workspaceMode}
        data-part-count={props.parts.length}
        data-slice-stale={String(Boolean(props.sliceStale))}
        data-slice-version={String(props.sliceVersion ?? 0)}
        data-part-versions={props.parts.map((p) => `${p.id}:${p.meshVersion}`).join(',')}
        data-extruder-colors={JSON.stringify(props.extruderColors ?? {})}
      >
        <button
          type="button"
          role="tab"
          aria-selected={props.workspaceMode === 'prepare'}
          onClick={() => props.onWorkspaceModeChange?.('prepare')}
        >
          Prepare
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={props.workspaceMode === 'preview'}
          aria-disabled={!props.canPreview}
          onClick={() => {
            if (props.canPreview) props.onWorkspaceModeChange?.('preview');
          }}
        >
          Preview
        </button>
        <button
          type="button"
          onClick={() => {
            const targetId = props.selectedPartId ?? props.parts[0]?.id;
            if (targetId != null) {
              props.onPartTransformChange(targetId, {
                posX: 12,
                posY: 0,
                quatX: 0,
                quatY: 0,
                quatZ: 0,
                quatW: 1,
                scale: 1,
              });
            }
          }}
        >
          Nudge part
        </button>
        <button
          type="button"
          onClick={() => props.onArrange?.({ spacingMm: 6, allowRotation: true })}
        >
          Arrange all
        </button>
        <button
          type="button"
          onClick={() =>
            props.onPlateBoundsChange?.({
              selectedBounds: { widthMm: 20, depthMm: 20, heightMm: 20, outOfBounds: false },
              plateBounds: { widthMm: 40, depthMm: 20, heightMm: 20, outOfBounds: false },
              outOfBoundsPartIds: [],
              overlappingPartIds: props.parts.map((p) => p.id),
            })
          }
        >
          Simulate overlap
        </button>
        <button
          type="button"
          onClick={() =>
            props.onPlateBoundsChange?.({
              selectedBounds: { widthMm: 320, depthMm: 20, heightMm: 20, outOfBounds: true },
              plateBounds: { widthMm: 320, depthMm: 20, heightMm: 20, outOfBounds: true },
              outOfBoundsPartIds: props.parts.slice(0, 1).map((p) => p.id),
              overlappingPartIds: [],
            })
          }
        >
          Simulate OOB
        </button>
      </div>
    );
  },
}));

const STUDENT_USER: UserSummary = {
  id: 1,
  da: '2345678',
  name: 'Alex Student',
  role: 'student',
  is_active: true,
  effective_max_active_grams: 100,
  active_grams_used: 0,
  available_grams: 100,
  enforce_duration_limit: true,
  effective_max_print_minutes: 360,
};

const PRINTERS: Printer[] = [
  {
    id: 1,
    name: 'Voron 2.4',
    fdm_monster_id: 'klipper-voron-1',
    printer_type: 'klipper',
    status: 'idle',
    queue_count: 0,
    bed_x_mm: 300,
    bed_y_mm: 300,
    bed_z_mm: 300,
    mmu_slots_count: 1,
    has_mmu: false,
    slots: [
      {
        id: 10,
        slot_index: 1,
        label: 'Slot 1',
        filament_id: 1,
        filament_name: 'PLA Cyan',
        material: 'PLA',
        color_hex: '#00A7D9',
        is_loaded: true,
      },
    ],
  },
  {
    id: 2,
    name: 'Prusa MK4S MMU3',
    fdm_monster_id: 'prusa-mmu-1',
    printer_type: 'prusalink',
    status: 'idle',
    queue_count: 0,
    bed_x_mm: 250,
    bed_y_mm: 210,
    bed_z_mm: 220,
    mmu_slots_count: 3,
    has_mmu: true,
    slots: [
      {
        id: 21,
        slot_index: 1,
        label: 'Slot 1',
        filament_id: 1,
        filament_name: 'PLA Cyan',
        material: 'PLA',
        color_hex: '#00A7D9',
        is_loaded: true,
      },
      {
        id: 22,
        slot_index: 2,
        label: 'Slot 2',
        filament_id: 2,
        filament_name: 'PLA Red',
        material: 'PLA',
        color_hex: '#EF4444',
        is_loaded: true,
      },
      {
        id: 23,
        slot_index: 3,
        label: 'Slot 3',
        filament_id: 3,
        filament_name: 'PETG Black',
        material: 'PETG',
        color_hex: '#111827',
        is_loaded: true,
      },
    ],
  },
];

function makePart(
  id: number,
  filename: string,
  slotId = 10,
  slotIndex = 1,
  posX = 0,
  posY = 0
): JobPart {
  return {
    id,
    sort_order: id,
    name: filename.replace(/\.stl$/i, ''),
    original_filename: filename,
    mesh_url: `/api/jobs/77/parts/${id}/mesh`,
    slot_id: slotId,
    slot_index: slotIndex,
    slot_label: `Slot ${slotIndex}`,
    filament_id: 1,
    filament_name: 'PLA Cyan',
    filament_material: 'PLA',
    filament_color_hex: '#00A7D9',
    pos_x_mm: posX,
    pos_y_mm: posY,
    quat_x: 0,
    quat_y: 0,
    quat_z: 0,
    quat_w: 1,
    scale: 1,
  };
}

const BASE_JOB: JobDetail = {
  id: 77,
  printer_id: 1,
  printer_name: 'Voron 2.4',
  slot_id: 10,
  original_filename: 'bracket.stl',
  status: 'DRAFT',
  pos_x_mm: 0,
  pos_y_mm: 0,
  quat_x: 0,
  quat_y: 0,
  quat_z: 0,
  quat_w: 1,
  scale: 1,
  part_count: 1,
  parts: [makePart(101, 'bracket.stl', 10, 1, 0, 0)],
};

const SLICED_JOB: JobDetail = {
  ...BASE_JOB,
  status: 'SLICED',
  estimated_grams: 18.4,
  estimated_minutes: 42,
  layer_count: 12,
  supports_enabled: true,
  gcode_filename: 'bracket.gcode',
  gcode_url: '/api/jobs/77/gcode',
  budget_check: {
    within_grams: true,
    within_duration: true,
    can_auto_submit: true,
    exceeds_grams_by: 0,
    exceeds_minutes_by: 0,
  },
};

function renderWorkspace() {
  return render(
    <I18nProvider>
      <AuthProvider>
        <StudentWorkspace onNavigateMyPrints={vi.fn()} />
      </AuthProvider>
    </I18nProvider>
  );
}

describe('StudentWorkspace Prepare / Preview & Multi-STL plate flows', () => {
  beforeEach(() => {
    capturedBuildPlateProps.length = 0;
    localStorage.clear();
    localStorage.setItem('printweb_lang', 'en');
    localStorage.setItem('printweb_token', 'fake-token');
    vi.restoreAllMocks();

    vi.spyOn(api, 'getAuthMode').mockResolvedValue({
      dev_mode: true,
      slicer_mode: 'mock',
      fdm_mode: 'mock',
      institution: '3D Print Lab',
    });
    vi.spyOn(api, 'getMe').mockResolvedValue(STUDENT_USER);
    vi.spyOn(api, 'getPrinters').mockResolvedValue(PRINTERS);
    vi.spyOn(api, 'getSamples').mockResolvedValue([
      { id: 'tilted-bracket.stl', name: 'Tilted Bracket', description: 'Sample' },
    ]);
    vi.spyOn(api, 'downloadSampleStl').mockResolvedValue(
      new File(['solid x'], 'tilted-bracket.stl', { type: 'model/stl' })
    );
    vi.spyOn(api, 'uploadJobs').mockResolvedValue(BASE_JOB);
    vi.spyOn(api, 'sliceJob').mockResolvedValue(SLICED_JOB);
    vi.spyOn(api, 'submitJob').mockResolvedValue({ ...SLICED_JOB, status: 'QUEUED' });
  });

  it('auto-switches to Preview after slicing, allows switching back and forth, and gates Send to printer', async () => {
    const user = userEvent.setup();
    renderWorkspace();

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^Load$/i })).toBeEnabled();
    });

    await user.click(screen.getByRole('button', { name: /^Load$/i }));

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Slice model/i })).toBeInTheDocument();
    });
    expect(screen.getByRole('tab', { name: /^Prepare$/i })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: /^Preview$/i })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.queryByRole('button', { name: /Send to printer/i })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Slice model/i }));

    await waitFor(() => {
      expect(screen.getByRole('tab', { name: /^Preview$/i })).toHaveAttribute('aria-selected', 'true');
      expect(screen.getByRole('button', { name: /Send to printer/i })).toBeEnabled();
    });

    await user.click(screen.getByRole('tab', { name: /^Prepare$/i }));
    expect(screen.getByRole('tab', { name: /^Prepare$/i })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: /^Preview$/i })).toHaveAttribute('aria-disabled', 'false');
    expect(screen.queryByRole('button', { name: /Send to printer/i })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /View preview/i })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /View preview/i }));
    expect(screen.getByRole('tab', { name: /^Preview$/i })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('button', { name: /Send to printer/i })).toBeEnabled();

    await user.click(screen.getByRole('tab', { name: /^Prepare$/i }));
    await user.click(screen.getByRole('button', { name: /Nudge part/i }));
    expect(screen.getByRole('button', { name: /Slice model/i })).toBeInTheDocument();

    await user.click(screen.getByRole('tab', { name: /^Preview$/i }));
    expect(screen.queryByRole('button', { name: /Send to printer/i })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Slice model/i }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Send to printer/i })).toBeEnabled();
    });
    await user.click(screen.getByRole('button', { name: /Send to printer/i }));

    await waitFor(() => {
      expect(api.submitJob).toHaveBeenCalledWith(77);
      expect(screen.getByText(/Print job added to the queue/i)).toBeInTheDocument();
    });
  });

  it('uploads multiple STL files, filters non-STLs with dismissible warning, and appends to active plate', async () => {
    const user = userEvent.setup();
    const twoPartJob: JobDetail = {
      ...BASE_JOB,
      original_filename: 'cube.stl (+1)',
      part_count: 2,
      parts: [makePart(201, 'cube.stl', 10, 1, -20, 0), makePart(202, 'gear.stl', 10, 1, 20, 0)],
    };
    const threePartJob: JobDetail = {
      ...twoPartJob,
      original_filename: 'cube.stl (+2)',
      part_count: 3,
      parts: [
        makePart(201, 'cube.stl', 10, 1, -25, 0),
        makePart(202, 'gear.stl', 10, 1, 0, 0),
        makePart(203, 'cap.stl', 10, 1, 25, 0),
      ],
    };

    const uploadSpy = vi.spyOn(api, 'uploadJobs').mockResolvedValue(twoPartJob);
    const addPartsSpy = vi.spyOn(api, 'addJobParts').mockResolvedValue(threePartJob);

    const { container } = renderWorkspace();
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^Load$/i })).toBeEnabled();
    });

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input).toHaveAttribute('multiple');

    const fileCube = new File(['solid a'], 'cube.stl', { type: 'model/stl' });
    const fileGear = new File(['solid b'], 'gear.stl', { type: 'model/stl' });
    const fileNote = new File(['readme'], 'notes.txt', { type: 'text/plain' });

    fireEvent.change(input, { target: { files: [fileCube, fileNote, fileGear] } });

    await waitFor(() => {
      expect(uploadSpy).toHaveBeenCalledWith(
        [fileCube, fileGear],
        1,
        10,
        expect.objectContaining({ autoArrange: true })
      );
      expect(screen.getByText(/Objects on plate/i)).toBeInTheDocument();
    });

    expect(screen.getByText(/Skipped non-STL files: notes\.txt/i)).toBeInTheDocument();
    expect(screen.getByText('cube.stl')).toBeInTheDocument();
    expect(screen.getByText('gear.stl')).toBeInTheDocument();
    expect(screen.getByTestId('mock-build-plate')).toHaveAttribute('data-part-count', '2');

    // Dismiss the warning banner
    await user.click(screen.getByRole('button', { name: /^Close$/i }));
    expect(screen.queryByText(/Skipped non-STL files/i)).not.toBeInTheDocument();

    // Uploading another STL while draft exists appends via addJobParts
    const fileCap = new File(['solid c'], 'cap.stl', { type: 'model/stl' });
    fireEvent.change(input, { target: { files: [fileCap] } });

    await waitFor(() => {
      expect(addPartsSpy).toHaveBeenCalledWith(
        77,
        [fileCap],
        expect.objectContaining({ slotId: 10, autoArrange: true })
      );
      expect(screen.getByText('cap.stl')).toBeInTheDocument();
    });
    expect(screen.getByTestId('mock-build-plate')).toHaveAttribute('data-part-count', '3');
  });

  it('supports per-object MMU slot selection, multicolor prime-tower badge, and mixed-material warning', async () => {
    const user = userEvent.setup();
    const mmuJob: JobDetail = {
      ...BASE_JOB,
      printer_id: 2,
      printer_name: 'Prusa MK4S MMU3',
      slot_id: 21,
      original_filename: 'left.stl (+1)',
      part_count: 2,
      parts: [
        makePart(301, 'left.stl', 21, 1, -20, 0),
        makePart(302, 'right.stl', 21, 1, 20, 0),
      ],
    };

    vi.spyOn(api, 'uploadJobs').mockResolvedValue(mmuJob);

    const { container } = renderWorkspace();
    await waitFor(() => {
      expect(screen.getByText('Prusa MK4S MMU3')).toBeInTheDocument();
    });

    // Switch to MMU printer
    await user.click(screen.getByRole('button', { name: /Prusa MK4S MMU3/i }));

    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const f1 = new File(['solid 1'], 'left.stl', { type: 'model/stl' });
    const f2 = new File(['solid 2'], 'right.stl', { type: 'model/stl' });
    fireEvent.change(input, { target: { files: [f1, f2] } });

    await waitFor(() => {
      expect(screen.getByLabelText(/Filament — right\.stl/i)).toBeInTheDocument();
    });

    expect(screen.queryByText(/Prime tower auto-enabled/i)).not.toBeInTheDocument();

    // Assign right.stl to Slot 2 (PLA Red) -> multicolor, same material
    const rightSlotSelect = screen.getByLabelText(/Filament — right\.stl/i);
    await user.selectOptions(rightSlotSelect, '22');

    expect(screen.getByText(/Prime tower auto-enabled/i)).toBeInTheDocument();
    expect(screen.queryByText(/Mixed materials selected/i)).not.toBeInTheDocument();
    expect(screen.getByTestId('mock-build-plate').getAttribute('data-extruder-colors')).toContain(
      '"1":"#EF4444"'
    );

    // Assign right.stl to Slot 3 (PETG Black) -> mixed-material warning appears, slicing not blocked
    await user.selectOptions(rightSlotSelect, '23');
    expect(screen.getByText(/Mixed materials selected \(PLA \+ PETG\)/i)).toBeInTheDocument();

    // Non-blocking overlap also does not disable Slice
    await user.click(screen.getByRole('button', { name: /Simulate overlap/i }));
    const sliceBtn = screen.getByRole('button', { name: /Slice model/i });
    expect(sliceBtn).toBeEnabled();

    await user.click(sliceBtn);
    await waitFor(() => {
      expect(api.sliceJob).toHaveBeenCalledWith(
        77,
        expect.objectContaining({
          printer_id: 2,
          parts: expect.arrayContaining([
            expect.objectContaining({ part_id: 301, slot_id: 21 }),
            expect.objectContaining({ part_id: 302, slot_id: 23 }),
          ]),
        })
      );
    });
  });

  it('supports clone, arrange, delete part, and clear plate', async () => {
    const user = userEvent.setup();
    const clonedJob: JobDetail = {
      ...BASE_JOB,
      original_filename: 'bracket.stl (+1)',
      part_count: 2,
      parts: [
        makePart(101, 'bracket.stl', 10, 1, -15, 0),
        makePart(102, 'bracket.stl', 10, 1, 15, 0),
      ],
    };
    const arrangedJob: JobDetail = {
      ...clonedJob,
      parts: [
        makePart(101, 'bracket.stl', 10, 1, -22, 0),
        makePart(102, 'bracket.stl', 10, 1, 22, 0),
      ],
    };

    const cloneSpy = vi.spyOn(api, 'cloneJobPart').mockResolvedValue(clonedJob);
    const arrangeSpy = vi.spyOn(api, 'arrangeJob').mockResolvedValue(arrangedJob);
    const deletePartSpy = vi
      .spyOn(api, 'deleteJobPart')
      .mockResolvedValue({ deleted_job: false, job: BASE_JOB });
    const clearSpy = vi.spyOn(api, 'deleteJobDraft').mockResolvedValue({ deleted: true, job_id: 77 });

    renderWorkspace();
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^Load$/i })).toBeEnabled();
    });

    await user.click(screen.getByRole('button', { name: /^Load$/i }));
    await waitFor(() => {
      expect(screen.getByText(/Objects on plate/i)).toBeInTheDocument();
    });

    // Clone (+1)
    await user.click(screen.getByRole('button', { name: /Clone this part bracket\.stl/i }));
    await waitFor(() => {
      expect(cloneSpy).toHaveBeenCalledWith(
        77,
        101,
        expect.objectContaining({ count: 1, auto_arrange: true })
      );
      expect(screen.getByTestId('mock-build-plate')).toHaveAttribute('data-part-count', '2');
    });

    // Arrange
    await user.click(screen.getByRole('button', { name: /Arrange all/i }));
    await waitFor(() => {
      expect(arrangeSpy).toHaveBeenCalledWith(
        77,
        expect.objectContaining({ spacing_mm: 6, allow_rotation: true })
      );
    });

    // Delete second part
    const deleteButtons = screen.getAllByRole('button', { name: /Remove from plate/i });
    expect(deleteButtons).toHaveLength(2);
    await user.click(deleteButtons[1]);
    await waitFor(() => {
      expect(deletePartSpy).toHaveBeenCalledWith(77, 102);
      expect(screen.getByTestId('mock-build-plate')).toHaveAttribute('data-part-count', '1');
    });

    // Clear plate
    await user.click(screen.getByRole('button', { name: /Clear plate/i }));
    await waitFor(() => {
      expect(clearSpy).toHaveBeenCalledWith(77);
      expect(screen.queryByText(/Objects on plate/i)).not.toBeInTheDocument();
    });
  });

  it('restores multi-part sliced draft, remaps slots on printer switch, blocks Slice only when out of bounds, and locks mutations while slicing', async () => {
    const user = userEvent.setup();
    const slicedTwoPartDraft: JobDetail = {
      ...BASE_JOB,
      printer_id: 2,
      printer_name: 'Prusa MK4S MMU3',
      slot_id: 21,
      status: 'SLICED',
      original_filename: 'left.stl (+1)',
      part_count: 2,
      estimated_grams: 22.5,
      estimated_minutes: 55,
      layer_count: 14,
      supports_enabled: true,
      gcode_filename: 'plate.gcode',
      parts: [
        makePart(401, 'left.stl', 21, 1, -20, 0),
        makePart(402, 'right.stl', 22, 2, 20, 0),
      ],
    };

    render(
      <I18nProvider>
        <AuthProvider>
          <StudentWorkspace onNavigateMyPrints={vi.fn()} draftToLoad={slicedTwoPartDraft} />
        </AuthProvider>
      </I18nProvider>
    );

    await waitFor(() => {
      expect(screen.getByText('left.stl')).toBeInTheDocument();
      expect(screen.getByText('right.stl')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Voron 2\.4.*Klipper/i })).toBeInTheDocument();
    });

    // Restored SLICED draft preserves printer 2 (MMU) and enables Preview tab
    expect(screen.getByLabelText(/Filament — right\.stl/i)).toHaveValue('22');
    expect(screen.getByRole('tab', { name: /^Preview$/i })).toHaveAttribute('aria-disabled', 'false');
    expect(screen.getByRole('button', { name: /View preview/i })).toBeInTheDocument();

    // Switch printer to Voron 2.4 (slot_id 10, single slot) -> remaps both parts to slot 10 and marks slice stale
    await user.click(screen.getByRole('button', { name: /Voron 2\.4.*Klipper/i }));
    expect(screen.getByRole('button', { name: /Slice model/i })).toBeEnabled();

    // Out-of-bounds blocks Slice, then returning to valid bounds re-enables Slice
    await user.click(screen.getByRole('button', { name: /Simulate OOB/i }));
    expect(screen.getByRole('button', { name: /Slice model/i })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: /Simulate overlap/i }));
    expect(screen.getByRole('button', { name: /Slice model/i })).toBeEnabled();

    // When slicing returns SLICING_QUEUED, plate mutations are disabled
    vi.spyOn(api, 'sliceJob').mockResolvedValueOnce({
      ...slicedTwoPartDraft,
      printer_id: 1,
      slot_id: 10,
      status: 'SLICING_QUEUED',
      slice_queue_position: 2,
    });
    await user.click(screen.getByRole('button', { name: /Slice model/i }));

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Queued \(#2\)/i })).toBeDisabled();
    });
    expect(screen.getByRole('button', { name: /Clear plate/i })).toBeDisabled();
    expect(screen.getAllByRole('button', { name: /Clone this part/i })[0]).toBeDisabled();
    expect(screen.getAllByRole('button', { name: /Remove from plate/i })[0]).toBeDisabled();
  });

  it('keeps extruderColors and BuildPlate3D callbacks stable on transform updates and mounts ApprovalModal lazily', async () => {
    const user = userEvent.setup();
    vi.spyOn(api, 'getPublicTeachers').mockResolvedValue([{ id: 9, name: 'Prof. Ada' }]);

    const origShowModal = HTMLDialogElement.prototype.showModal;
    const origClose = HTMLDialogElement.prototype.close;
    HTMLDialogElement.prototype.showModal = function showModalMock() {
      this.setAttribute('open', '');
    };
    HTMLDialogElement.prototype.close = function closeMock() {
      this.removeAttribute('open');
      this.dispatchEvent(new Event('close'));
    };

    try {
      const { container } = renderWorkspace();

      await waitFor(() => {
        expect(screen.getByRole('button', { name: /^Load$/i })).toBeEnabled();
      });

      // ApprovalModal should not be mounted while closed
      expect(container.querySelector('dialog')).toBeNull();

      await user.click(screen.getByRole('button', { name: /^Load$/i }));
      await waitFor(() => {
        expect(screen.getByRole('button', { name: /Slice model/i })).toBeInTheDocument();
      });

      const beforeTransform = capturedBuildPlateProps[capturedBuildPlateProps.length - 1];
      const countBefore = capturedBuildPlateProps.length;

      await user.click(screen.getByRole('button', { name: /Nudge part/i }));
      await waitFor(() => {
        expect(capturedBuildPlateProps.length).toBeGreaterThan(countBefore);
      });

      const afterTransform = capturedBuildPlateProps[capturedBuildPlateProps.length - 1];
      expect(afterTransform.extruderColors).toBe(beforeTransform.extruderColors);
      expect(afterTransform.onDropFiles).toBe(beforeTransform.onDropFiles);
      expect(afterTransform.onArrange).toBe(beforeTransform.onArrange);
      expect(afterTransform.onClonePart).toBe(beforeTransform.onClonePart);
      expect(afterTransform.onDeletePart).toBe(beforeTransform.onDeletePart);
      expect(afterTransform.onReorientPart).toBe(beforeTransform.onReorientPart);
      expect(afterTransform.onReSlice).toBe(beforeTransform.onReSlice);

      // Slice an over-budget job and open ApprovalModal
      vi.spyOn(api, 'sliceJob').mockResolvedValueOnce({
        ...SLICED_JOB,
        estimated_grams: 120,
        budget_check: {
          within_grams: false,
          within_duration: true,
          can_auto_submit: false,
          exceeds_grams_by: 20,
          exceeds_minutes_by: 0,
        },
      });
      await user.click(screen.getByRole('button', { name: /Slice model/i }));
      await waitFor(() => {
        expect(screen.getByRole('button', { name: /Request approval/i })).toBeEnabled();
      });

      expect(container.querySelector('dialog')).toBeNull();
      await user.click(screen.getByRole('button', { name: /Request approval/i }));

      await waitFor(() => {
        expect(container.querySelector('dialog')).not.toBeNull();
        expect(screen.getByRole('heading', { name: /Request approval/i })).toBeInTheDocument();
      });
    } finally {
      HTMLDialogElement.prototype.showModal = origShowModal;
      HTMLDialogElement.prototype.close = origClose;
    }
  });

  it('keeps sliceStale true across SLICING_QUEUED -> SLICE_FAILED on a previously sliced job, clears it only on SLICED, and bumps meshVersion on reorient', async () => {
    const user = userEvent.setup();
    renderWorkspace();

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^Load$/i })).toBeEnabled();
    });

    await user.click(screen.getByRole('button', { name: /^Load$/i }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Slice model/i })).toBeEnabled();
    });

    const plate = screen.getByTestId('mock-build-plate');
    expect(plate).toHaveAttribute('data-part-versions', '101:1');

    // Initial slice succeeds
    await user.click(screen.getByRole('button', { name: /Slice model/i }));
    await waitFor(() => {
      expect(plate).toHaveAttribute('data-slice-stale', 'false');
      expect(plate).toHaveAttribute('data-slice-version', '1');
    });

    // Nudge part -> marks slice stale
    await user.click(screen.getByRole('button', { name: /Nudge part/i }));
    expect(plate).toHaveAttribute('data-slice-stale', 'true');

    // Re-slice returns SLICING_QUEUED, then polling transitions to SLICE_FAILED while keeping old gcode_filename
    vi.spyOn(api, 'sliceJob').mockResolvedValueOnce({
      ...SLICED_JOB,
      status: 'SLICING_QUEUED',
      slice_queue_position: 1,
    });
    vi.spyOn(api, 'getJob').mockResolvedValueOnce({
      ...SLICED_JOB,
      status: 'SLICE_FAILED',
      slice_error: 'Mock slicer failure',
    });

    await user.click(screen.getByRole('button', { name: /Slice model/i }));

    // While SLICING_QUEUED, sliceStale must NOT be cleared prematurely
    await waitFor(() => {
      expect(screen.getByRole('button', { name: /Queued \(#1\)/i })).toBeDisabled();
    });
    expect(plate).toHaveAttribute('data-slice-stale', 'true');

    // After polling returns SLICE_FAILED, sliceStale remains true so Outdated notice stays visible
    await waitFor(
      () => {
        expect(screen.getByText('Mock slicer failure')).toBeInTheDocument();
      },
      { timeout: 2500 }
    );
    expect(plate).toHaveAttribute('data-slice-stale', 'true');
    expect(screen.getByText(/Placement changed: slice again to refresh the estimate/i)).toBeInTheDocument();

    // Retry slice -> SLICING_QUEUED -> SLICED clears sliceStale and bumps sliceVersion
    vi.spyOn(api, 'sliceJob').mockResolvedValueOnce({
      ...SLICED_JOB,
      status: 'SLICING_QUEUED',
      slice_queue_position: 1,
    });
    vi.spyOn(api, 'getJob').mockResolvedValueOnce({
      ...SLICED_JOB,
      status: 'SLICED',
    });

    await user.click(screen.getByRole('button', { name: /Retry slice/i }));
    await waitFor(
      () => {
        expect(plate).toHaveAttribute('data-slice-stale', 'false');
        expect(plate).toHaveAttribute('data-slice-version', '2');
        expect(plate).toHaveAttribute('data-mode', 'preview');
      },
      { timeout: 2500 }
    );

    // Reorienting part bumps its meshVersion so BuildPlate3D re-fetches the STL mesh
    const reorientSpy = vi.spyOn(api, 'reorientJobPart').mockResolvedValueOnce(BASE_JOB);
    act(() => {
      capturedBuildPlateProps[capturedBuildPlateProps.length - 1].onReorientPart?.(101);
    });
    await waitFor(() => {
      expect(reorientSpy).toHaveBeenCalledWith(77, 101);
      expect(plate).toHaveAttribute('data-part-versions', '101:2');
    });
  });
});
