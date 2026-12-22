import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Copy,
  FileUp,
  Layers,
  Loader2,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { ApiError, api } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { formatMinutes, useI18n } from '../i18n';
import type {
  BedCheckBlockedErrorDetail,
  JobDetail,
  JobStatus,
  PartTransformSync,
  Printer,
  PrinterSlot,
  SampleModel,
  StudentTeacher,
} from '../types/api';
import { translateApiError } from '../utils/errors';
import { ApprovalModal } from '../components/ApprovalModal';
import { BedCheckBlockedModal } from '../components/BedCheckBlockedModal';
import {
  BuildPlate3D,
  type MeshTransformState,
  type PlateBoundsSummary,
  type PlatePartItem,
  type PreviewStatusState,
  type WorkspaceMode,
} from '../components/BuildPlate3D';
import { PrinterSelector } from '../components/PrinterSelector';

export interface DeletedDraftSignal {
  target: number | 'all';
  seq: number;
}

interface StudentWorkspaceProps {
  onNavigateMyPrints: () => void;
  isVisible?: boolean;
  draftToLoad?: JobDetail | null;
  onDraftLoaded?: () => void;
  deletedDraftSignal?: DeletedDraftSignal | null;
}

interface LocalPlatePart {
  id: number;
  sortOrder: number;
  name: string;
  originalFilename: string;
  meshUrl: string;
  meshVersion: number;
  slotId: number;
  transform: MeshTransformState;
}

const IDENTITY_TRANSFORM: MeshTransformState = {
  posX: 0,
  posY: 0,
  quatX: 0,
  quatY: 0,
  quatZ: 0,
  quatW: 1,
  scale: 1,
};

const EMPTY_BOUNDS_SUMMARY: PlateBoundsSummary = {
  selectedBounds: { widthMm: 0, depthMm: 0, heightMm: 0, outOfBounds: false },
  plateBounds: { widthMm: 0, depthMm: 0, heightMm: 0, outOfBounds: false },
  outOfBoundsPartIds: [],
  overlappingPartIds: [],
};

const EDITABLE_JOB_STATUSES: JobStatus[] = ['DRAFT', 'SLICED', 'SLICE_FAILED', 'REJECTED'];

const EMPTY_TEACHERS: StudentTeacher[] = [];

function jobToPlateParts(
  jobData: JobDetail,
  fallbackSlotId: number,
  prevParts?: LocalPlatePart[],
  bumpedPartId?: number,
  bumpAll = false
): LocalPlatePart[] {
  const prevVersionMap = new Map<number, number>();
  if (prevParts) {
    for (const p of prevParts) {
      prevVersionMap.set(p.id, p.meshVersion);
    }
  }

  if (jobData.parts && jobData.parts.length > 0) {
    return jobData.parts.map((p) => {
      const prevVer = prevVersionMap.get(p.id) ?? 0;
      const meshVersion =
        bumpAll || p.id === bumpedPartId ? prevVer + 1 : Math.max(1, prevVer);
      return {
        id: p.id,
        sortOrder: p.sort_order,
        name: p.name || p.original_filename,
        originalFilename: p.original_filename,
        meshUrl: p.mesh_url || `/api/jobs/${jobData.id}/parts/${p.id}/mesh`,
        meshVersion,
        slotId: p.slot_id || jobData.slot_id || fallbackSlotId,
        transform: {
          posX: p.pos_x_mm ?? 0,
          posY: p.pos_y_mm ?? 0,
          quatX: p.quat_x ?? 0,
          quatY: p.quat_y ?? 0,
          quatZ: p.quat_z ?? 0,
          quatW: p.quat_w ?? 1,
          scale: p.scale ?? 1,
        },
      };
    });
  }

  const prevVer = prevVersionMap.get(jobData.id) ?? 0;
  const fallbackName = jobData.original_filename || jobData.filename || `model-${jobData.id}.stl`;
  return [
    {
      id: jobData.id,
      sortOrder: 0,
      name: fallbackName.replace(/\.stl$/i, ''),
      originalFilename: fallbackName,
      meshUrl: `/api/jobs/${jobData.id}/mesh`,
      meshVersion: bumpAll || jobData.id === bumpedPartId ? prevVer + 1 : Math.max(1, prevVer),
      slotId: jobData.slot_id || fallbackSlotId,
      transform: {
        posX: jobData.pos_x_mm ?? 0,
        posY: jobData.pos_y_mm ?? 0,
        quatX: jobData.quat_x ?? 0,
        quatY: jobData.quat_y ?? 0,
        quatZ: jobData.quat_z ?? 0,
        quatW: jobData.quat_w ?? 1,
        scale: jobData.scale ?? 1,
      },
    },
  ];
}

function toPartSyncPayload(parts: LocalPlatePart[]): PartTransformSync[] {
  return parts.map((p) => ({
    part_id: p.id,
    slot_id: p.slotId,
    pos_x_mm: p.transform.posX,
    pos_y_mm: p.transform.posY,
    quat_x: p.transform.quatX,
    quat_y: p.transform.quatY,
    quat_z: p.transform.quatZ,
    quat_w: p.transform.quatW,
    scale: p.transform.scale,
  }));
}

export function StudentWorkspace({
  onNavigateMyPrints,
  isVisible = true,
  draftToLoad = null,
  onDraftLoaded,
  deletedDraftSignal = null,
}: StudentWorkspaceProps) {
  const { user, refreshUser } = useAuth();
  const { lang, t } = useI18n();

  const [printers, setPrinters] = useState<Printer[]>([]);
  const [samples, setSamples] = useState<SampleModel[]>([]);
  const [selectedPrinterId, setSelectedPrinterId] = useState<number | null>(null);
  const selectedPrinterIdRef = useRef<number | null>(selectedPrinterId);
  selectedPrinterIdRef.current = selectedPrinterId;
  const [selectedSlotId, setSelectedSlotId] = useState<number | null>(null);
  const selectedSlotIdRef = useRef<number | null>(selectedSlotId);
  selectedSlotIdRef.current = selectedSlotId;
  const [selectedSampleId, setSelectedSampleId] = useState<string>('');

  const [job, setJob] = useState<JobDetail | null>(null);
  const jobRef = useRef<JobDetail | null>(null);
  jobRef.current = job;

  const [plateParts, setPlateParts] = useState<LocalPlatePart[]>([]);
  const platePartsRef = useRef<LocalPlatePart[]>([]);
  platePartsRef.current = plateParts;
  const [selectedPartId, setSelectedPartId] = useState<number | null>(null);
  const selectedPartIdRef = useRef<number | null>(selectedPartId);
  selectedPartIdRef.current = selectedPartId;

  const [supportsEnabled, setSupportsEnabled] = useState(true);
  const [boundsSummary, setBoundsSummary] = useState<PlateBoundsSummary>(EMPTY_BOUNDS_SUMMARY);
  const [sliceStale, setSliceStale] = useState(false);
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>('prepare');
  const [sliceVersion, setSliceVersion] = useState(0);
  const [previewState, setPreviewState] = useState<PreviewStatusState>({
    loading: false,
    ready: false,
    error: null,
    layerCount: 0,
  });

  const [loadingInit, setLoadingInit] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [reorienting, setReorienting] = useState(false);
  const [arranging, setArranging] = useState(false);
  const [cloning, setCloning] = useState(false);
  const [deletingPartId, setDeletingPartId] = useState<number | null>(null);
  const [clearingPlate, setClearingPlate] = useState(false);
  const [slicing, setSlicing] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [downloadingGcode, setDownloadingGcode] = useState(false);
  const [dragOver, setDragOver] = useState(false);

  const [skippedFilesWarning, setSkippedFilesWarning] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [approvalModalOpen, setApprovalModalOpen] = useState(false);
  const [bedCheckBlocked, setBedCheckBlocked] = useState<BedCheckBlockedErrorDetail | null>(null);
  const [mobilePrinterOpen, setMobilePrinterOpen] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const resetPlateWorkspace = useCallback(() => {
    setJob(null);
    setPlateParts([]);
    setSelectedPartId(null);
    setSupportsEnabled(true);
    setSliceStale(false);
    setWorkspaceMode('prepare');
    setSliceVersion(0);
    setPreviewState({ loading: false, ready: false, error: null, layerCount: 0 });
    setBoundsSummary(EMPTY_BOUNDS_SUMMARY);
    setSkippedFilesWarning(null);
    setError(null);
    setSuccessMsg(null);
  }, []);

  const loadPrintersAndSamples = useCallback(async () => {
    try {
      const [printerList, sampleList] = await Promise.all([
        api.getPrinters(),
        api.getSamples().catch(() => [] as SampleModel[]),
      ]);
      setPrinters(printerList);
      setSamples(sampleList);
      if (sampleList.length > 0 && !selectedSampleId) {
        setSelectedSampleId(sampleList[0].id);
      }

      if (printerList.length > 0) {
        const currentPrinterId = selectedPrinterIdRef.current;
        const currentSlotId = selectedSlotIdRef.current;
        const firstPrinter =
          printerList.find((p) => p.id === currentPrinterId) ?? printerList[0];
        setSelectedPrinterId(firstPrinter.id);
        const validSlot =
          firstPrinter.slots.find((s) => s.id === currentSlotId && s.is_loaded && s.filament_id) ??
          firstPrinter.slots.find((s) => s.is_loaded && s.filament_id) ??
          firstPrinter.slots[0];
        setSelectedSlotId(validSlot ? validSlot.id : null);
      }
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setLoadingInit(false);
    }
  }, [selectedSampleId, t]);

  useEffect(() => {
    loadPrintersAndSamples();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const prevVisibleRef = useRef(isVisible);
  useEffect(() => {
    if (isVisible && !prevVisibleRef.current) {
      api.getPrinters().then(setPrinters).catch(() => {});
    }
    prevVisibleRef.current = isVisible;
  }, [isVisible]);

  // Load a saved draft selected from My Prints into the active 3D workspace
  useEffect(() => {
    if (!draftToLoad) return;
    setError(null);
    setSuccessMsg(null);
    setSkippedFilesWarning(null);
    setJob(draftToLoad);
    if (draftToLoad.printer_id) {
      setSelectedPrinterId(draftToLoad.printer_id);
    }
    if (draftToLoad.slot_id) {
      setSelectedSlotId(draftToLoad.slot_id);
    }
    setSupportsEnabled(draftToLoad.supports_enabled !== false);
    const nextParts = jobToPlateParts(
      draftToLoad,
      draftToLoad.slot_id || 0,
      platePartsRef.current,
      undefined,
      true
    );
    setPlateParts(nextParts);
    setSelectedPartId(nextParts[0]?.id ?? null);
    const isSliced = draftToLoad.status === 'SLICED';
    setSliceStale(!isSliced);
    setWorkspaceMode('prepare');
    setSliceVersion((v) => (isSliced && draftToLoad.gcode_filename ? v + 1 : 0));
    setPreviewState({ loading: false, ready: false, error: null, layerCount: 0 });
    setMobilePrinterOpen(false);
    onDraftLoaded?.();
  }, [draftToLoad, onDraftLoaded]);

  // Poll queued/active slicing jobs every 600ms until SLICED or SLICE_FAILED
  useEffect(() => {
    const jobId = job?.id;
    const status = job?.status;
    if (!jobId || (status !== 'SLICING_QUEUED' && status !== 'SLICING')) {
      return;
    }

    let active = true;
    const poll = async () => {
      try {
        const latest = await api.getJob(jobId);
        if (!active || jobRef.current?.id !== latest.id) return;
        setJob(latest);
        if (latest.status === 'SLICED') {
          setSliceStale(false);
          setSliceVersion((v) => v + 1);
          setWorkspaceMode('preview');
        } else if (latest.status === 'SLICE_FAILED') {
          if (latest.gcode_filename) {
            setSliceStale(true);
          }
          setError(latest.slice_error || t.workspace.sliceFailedFallback);
        }
      } catch {
        // Ignore transient polling errors; next tick will retry
      }
    };

    const timer = window.setInterval(() => {
      void poll();
    }, 600);

    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [job?.id, job?.status, t]);

  // Reset active workspace if the currently open draft was deleted or cleared from My Prints
  useEffect(() => {
    if (!deletedDraftSignal) return;
    const currentJob = jobRef.current;
    if (!currentJob) return;
    const isCurrentDraft =
      currentJob.status === 'DRAFT' ||
      currentJob.status === 'SLICED' ||
      currentJob.status === 'SLICE_FAILED';
    const shouldReset =
      (deletedDraftSignal.target === 'all' && isCurrentDraft) ||
      (typeof deletedDraftSignal.target === 'number' &&
        currentJob.id === deletedDraftSignal.target);
    if (!shouldReset) return;
    resetPlateWorkspace();
  }, [deletedDraftSignal, resetPlateWorkspace]);

  const activePrinter = useMemo(
    () => printers.find((p) => p.id === selectedPrinterId) ?? printers[0] ?? null,
    [printers, selectedPrinterId]
  );

  const activeSlot = useMemo(
    () => activePrinter?.slots.find((s) => s.id === selectedSlotId) ?? null,
    [activePrinter, selectedSlotId]
  );

  const isAlreadySubmitted =
    job != null &&
    ['PENDING_APPROVAL', 'QUEUED', 'PRINTING', 'COMPLETED'].includes(job.status);

  const isSlicingActive =
    slicing || job?.status === 'SLICING_QUEUED' || job?.status === 'SLICING';

  const isPlateBusy =
    isSlicingActive ||
    uploading ||
    arranging ||
    cloning ||
    reorienting ||
    clearingPlate ||
    deletingPartId !== null;

  const handleSelectPrinter = (printer: Printer) => {
    if (isSlicingActive) return;
    const prevPrinter = activePrinter;
    setSelectedPrinterId(printer.id);
    const loadedSlots = printer.slots.filter((s) => s.is_loaded && s.filament_id != null);
    const fallbackSlot = loadedSlots[0] ?? printer.slots[0] ?? null;
    setSelectedSlotId(fallbackSlot ? fallbackSlot.id : null);

    if (job && fallbackSlot) {
      setPlateParts((prev) =>
        prev.map((part) => {
          const oldSlot = prevPrinter?.slots.find((s) => s.id === part.slotId);
          const matchingNew = oldSlot
            ? loadedSlots.find((s) => s.slot_index === oldSlot.slot_index)
            : undefined;
          return {
            ...part,
            slotId: (matchingNew ?? fallbackSlot).id,
          };
        })
      );
      setSliceStale(true);
    }
    setSuccessMsg(null);
  };

  const handleSelectSlot = (slotId: number) => {
    if (isSlicingActive) return;
    setSelectedSlotId(slotId);
    if (job && (!activePrinter?.has_mmu || platePartsRef.current.length <= 1)) {
      setPlateParts((prev) => prev.map((part) => ({ ...part, slotId })));
      setSliceStale(true);
    }
    setSuccessMsg(null);
  };

  const handlePartSlotChange = (partId: number, slotId: number) => {
    if (isSlicingActive || isAlreadySubmitted) return;
    setPlateParts((prev) =>
      prev.map((part) => (part.id === partId ? { ...part, slotId } : part))
    );
    setSliceStale(true);
    setSuccessMsg(null);
  };

  const syncAfterPlateMutation = useCallback(
    (
      updatedJob: JobDetail,
      options?: {
        preferredSelectedPartId?: number | null;
        selectLast?: boolean;
        bumpedPartId?: number;
        bumpAll?: boolean;
      }
    ) => {
      const prevParts = platePartsRef.current;
      const nextParts = jobToPlateParts(
        updatedJob,
        selectedSlotId ?? updatedJob.slot_id ?? 0,
        prevParts,
        options?.bumpedPartId,
        options?.bumpAll
      );
      setJob(updatedJob);
      setPlateParts(nextParts);
      if (options?.selectLast && nextParts.length > 0) {
        setSelectedPartId(nextParts[nextParts.length - 1].id);
      } else if (
        options?.preferredSelectedPartId != null &&
        nextParts.some((p) => p.id === options.preferredSelectedPartId)
      ) {
        setSelectedPartId(options.preferredSelectedPartId);
      } else {
        setSelectedPartId(nextParts[0]?.id ?? null);
      }
      setSliceStale(true);
      setMobilePrinterOpen(false);
      setWorkspaceMode('prepare');
      setSliceVersion(0);
      setPreviewState({ loading: false, ready: false, error: null, layerCount: 0 });
    },
    [selectedSlotId]
  );

  const handleUploadFiles = useCallback(
    async (rawFiles: File[]) => {
      if (isSlicingActive || uploading || rawFiles.length === 0) return;

      const validStls = rawFiles.filter((f) => f.name.toLowerCase().endsWith('.stl'));
      const skippedFiles = rawFiles.filter((f) => !f.name.toLowerCase().endsWith('.stl'));

      if (skippedFiles.length > 0) {
        setSkippedFilesWarning(skippedFiles.map((f) => f.name));
      } else {
        setSkippedFilesWarning(null);
      }

      if (validStls.length === 0) {
        setError(t.errors.uploadStlOnly);
        return;
      }

      if (!activePrinter || !selectedSlotId) {
        setError(t.workspace.noLoadedSlot);
        return;
      }

      const currentJob = jobRef.current;
      const canAppend = currentJob != null && EDITABLE_JOB_STATUSES.includes(currentJob.status);

      setError(null);
      setSuccessMsg(null);
      setUploading(true);
      try {
        if (canAppend) {
          const updated = await api.addJobParts(currentJob.id, validStls, {
            slotId: selectedSlotId,
            autoArrange: true,
            spacingMm: 6,
          });
          syncAfterPlateMutation(updated, { selectLast: true });
        } else {
          const created = await api.uploadJobs(validStls, activePrinter.id, selectedSlotId, {
            autoArrange: true,
            spacingMm: 6,
          });
          setSupportsEnabled(true);
          syncAfterPlateMutation(created, { bumpAll: true });
        }
      } catch (err) {
        setError(translateApiError(err, t));
      } finally {
        setUploading(false);
      }
    },
    [activePrinter, isSlicingActive, selectedSlotId, syncAfterPlateMutation, t, uploading]
  );

  const handleLoadSample = async () => {
    if (!selectedSampleId || isSlicingActive || uploading) return;
    setError(null);
    setSuccessMsg(null);
    setUploading(true);
    try {
      const file = await api.downloadSampleStl(selectedSampleId);
      await handleUploadFiles([file]);
    } catch (err) {
      setError(translateApiError(err, t));
      setUploading(false);
    }
  };

  const handleReorientPart = useCallback(
    async (partId: number) => {
      const currentJob = jobRef.current;
      if (!currentJob || isSlicingActive || isAlreadySubmitted) return;
      setError(null);
      setReorienting(true);
      try {
        const updated =
          currentJob.parts && currentJob.parts.length > 0
            ? await api.reorientJobPart(currentJob.id, partId)
            : await api.reorientJob(currentJob.id);
        syncAfterPlateMutation(updated, {
          preferredSelectedPartId: partId,
          bumpedPartId: partId,
        });
      } catch (err) {
        setError(translateApiError(err, t));
      } finally {
        setReorienting(false);
      }
    },
    [isAlreadySubmitted, isSlicingActive, syncAfterPlateMutation, t]
  );

  const handleArrange = useCallback(
    async (opts: { spacingMm: number; allowRotation: boolean }) => {
      const currentJob = jobRef.current;
      if (!currentJob || isSlicingActive || isAlreadySubmitted) return;
      setError(null);
      setSuccessMsg(null);
      setArranging(true);
      try {
        const updated = await api.arrangeJob(currentJob.id, {
          printer_id: activePrinter?.id,
          spacing_mm: opts.spacingMm,
          allow_rotation: opts.allowRotation,
          parts: toPartSyncPayload(platePartsRef.current),
        });
        syncAfterPlateMutation(updated, {
          preferredSelectedPartId: selectedPartIdRef.current,
        });
      } catch (err) {
        setError(translateApiError(err, t));
      } finally {
        setArranging(false);
      }
    },
    [activePrinter?.id, isAlreadySubmitted, isSlicingActive, syncAfterPlateMutation, t]
  );

  const handleClonePart = useCallback(
    async (partId: number, count: number) => {
      const currentJob = jobRef.current;
      if (!currentJob || isSlicingActive || isAlreadySubmitted) return;
      setError(null);
      setSuccessMsg(null);
      setCloning(true);
      try {
        const updated = await api.cloneJobPart(currentJob.id, partId, {
          count,
          auto_arrange: true,
          spacing_mm: 6,
          parts: toPartSyncPayload(platePartsRef.current),
        });
        syncAfterPlateMutation(updated, { selectLast: true });
      } catch (err) {
        setError(translateApiError(err, t));
      } finally {
        setCloning(false);
      }
    },
    [isAlreadySubmitted, isSlicingActive, syncAfterPlateMutation, t]
  );

  const handleDeletePart = useCallback(
    async (partId: number) => {
      const currentJob = jobRef.current;
      if (!currentJob || isSlicingActive || isAlreadySubmitted) return;
      setError(null);
      setSuccessMsg(null);
      setDeletingPartId(partId);
      try {
        const res = await api.deleteJobPart(currentJob.id, partId);
        if (res.deleted_job || !res.job) {
          resetPlateWorkspace();
        } else {
          const remainingPreferred =
            selectedPartIdRef.current === partId ? null : selectedPartIdRef.current;
          syncAfterPlateMutation(res.job, {
            preferredSelectedPartId: remainingPreferred,
          });
        }
      } catch (err) {
        setError(translateApiError(err, t));
      } finally {
        setDeletingPartId(null);
      }
    },
    [isAlreadySubmitted, isSlicingActive, resetPlateWorkspace, syncAfterPlateMutation, t]
  );

  const handleClearPlate = async () => {
    if (!job || isSlicingActive) return;
    setError(null);
    setSuccessMsg(null);
    if (isAlreadySubmitted) {
      resetPlateWorkspace();
      return;
    }
    setClearingPlate(true);
    try {
      await api.deleteJobDraft(job.id);
      resetPlateWorkspace();
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setClearingPlate(false);
    }
  };

  const handlePartTransformChange = useCallback(
    (partId: number, next: MeshTransformState) => {
      if (isSlicingActive || isAlreadySubmitted) return;
      setPlateParts((prev) =>
        prev.map((part) => (part.id === partId ? { ...part, transform: next } : part))
      );
      setSliceStale(true);
      setSuccessMsg(null);
    },
    [isAlreadySubmitted, isSlicingActive]
  );

  const handleSlice = useCallback(async () => {
    const currentJob = jobRef.current;
    const currentParts = platePartsRef.current;
    if (!currentJob || !activePrinter || !selectedSlotId || currentParts.length === 0) return;
    const primaryPart = currentParts[0];
    const primaryTransform = primaryPart?.transform ?? IDENTITY_TRANSFORM;
    const primarySlotId = primaryPart?.slotId || selectedSlotId;
    setError(null);
    setSuccessMsg(null);
    setSlicing(true);
    try {
      const sliced = await api.sliceJob(currentJob.id, {
        printer_id: activePrinter.id,
        slot_id: primarySlotId,
        pos_x_mm: primaryTransform.posX,
        pos_y_mm: primaryTransform.posY,
        quat_x: primaryTransform.quatX,
        quat_y: primaryTransform.quatY,
        quat_z: primaryTransform.quatZ,
        quat_w: primaryTransform.quatW,
        scale: primaryTransform.scale,
        supports_enabled: supportsEnabled,
        parts: toPartSyncPayload(currentParts),
      });
      setJob(sliced);
      if (sliced.status === 'SLICED') {
        setSliceStale(false);
        setSliceVersion((v) => v + 1);
        setWorkspaceMode('preview');
      } else if (sliced.status === 'SLICE_FAILED') {
        if (sliced.gcode_filename) {
          setSliceStale(true);
        }
        setError(sliced.slice_error || t.workspace.sliceFailedFallback);
      }
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setSlicing(false);
    }
  }, [activePrinter, selectedSlotId, supportsEnabled, t]);

  const handleDropFiles = useCallback(
    (files: File[]) => {
      void handleUploadFiles(files);
    },
    [handleUploadFiles]
  );

  const handleArrangePlate = useCallback(
    (opts: { spacingMm: number; allowRotation: boolean }) => {
      void handleArrange(opts);
    },
    [handleArrange]
  );

  const handleClonePlatePart = useCallback(
    (partId: number, count: number) => {
      void handleClonePart(partId, count);
    },
    [handleClonePart]
  );

  const handleDeletePlatePart = useCallback(
    (partId: number) => {
      void handleDeletePart(partId);
    },
    [handleDeletePart]
  );

  const handleReorientPlatePart = useCallback(
    (partId: number) => {
      void handleReorientPart(partId);
    },
    [handleReorientPart]
  );

  const handleDownloadGcode = async () => {
    if (!job) return;
    setError(null);
    setDownloadingGcode(true);
    try {
      const text = await api.fetchJobGcodeText(job.id);
      const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = job.gcode_filename || `print-${job.id}.gcode`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setDownloadingGcode(false);
    }
  };

  const handleSubmit = async (overrideBedCheck = false) => {
    if (!job) return;
    const forceOverride = overrideBedCheck === true;
    setError(null);
    setSubmitting(true);
    try {
      const submitted = forceOverride
        ? await api.submitJob(job.id, { overrideBedCheck: true })
        : await api.submitJob(job.id);
      setBedCheckBlocked(null);
      setJob(submitted);
      setSuccessMsg(
        submitted.status === 'PRINTING'
          ? t.workspace.submitStartedSuccess
          : t.workspace.submitSuccess
      );
      await refreshUser();
      await loadPrintersAndSamples();
    } catch (err) {
      if (
        err instanceof ApiError &&
        (err.code === 'BED_NOT_CLEAR' || err.code === 'BED_CHECK_UNAVAILABLE') &&
        err.detail
      ) {
        setBedCheckBlocked(err.detail as unknown as BedCheckBlockedErrorDetail);
        await loadPrintersAndSamples();
      } else {
        setError(translateApiError(err, t));
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleRequestApproval = async (note: string, teacherId: number | null) => {
    if (!job) return;
    setError(null);
    setSubmitting(true);
    try {
      const updated = await api.requestApproval(job.id, note, teacherId);
      setJob(updated);
      setApprovalModalOpen(false);
      setSuccessMsg(t.workspace.approvalSuccess);
      await refreshUser();
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setSubmitting(false);
    }
  };

  const loadedPrinterSlots = useMemo(
    () => (activePrinter?.slots ?? []).filter((s) => s.is_loaded && s.filament_id != null),
    [activePrinter]
  );

  const buildPlateParts: PlatePartItem[] = useMemo(() => {
    return plateParts.map((part) => {
      const slot =
        activePrinter?.slots.find((s) => s.id === part.slotId) ?? activeSlot ?? null;
      return {
        id: part.id,
        name: part.name,
        originalFilename: part.originalFilename,
        meshUrl: part.meshUrl,
        meshVersion: part.meshVersion,
        slotId: slot?.id ?? part.slotId,
        slotIndex: slot?.slot_index ?? 1,
        filamentColor: slot?.color_hex ?? '#00A7D9',
        transform: part.transform,
      };
    });
  }, [activePrinter, activeSlot, plateParts]);

  const partSlotKey = plateParts.map((p) => p.slotId).join(',');

  const extruderColors = useMemo(() => {
    const map: Record<number, string> = {};
    if (activePrinter) {
      for (const slot of activePrinter.slots) {
        if (slot.is_loaded && slot.color_hex) {
          map[Math.max(0, slot.slot_index - 1)] = slot.color_hex;
        }
      }
      if (partSlotKey) {
        for (const rawId of partSlotKey.split(',')) {
          const slot = activePrinter.slots.find((s) => s.id === Number(rawId));
          if (slot?.color_hex) {
            map[Math.max(0, slot.slot_index - 1)] = slot.color_hex;
          }
        }
      }
    }
    return map;
  }, [activePrinter, partSlotKey]);

  const usedSlotDetails = useMemo(() => {
    if (!activePrinter || plateParts.length === 0) return [] as PrinterSlot[];
    const seen = new Set<number>();
    const list: PrinterSlot[] = [];
    for (const part of plateParts) {
      const slot = activePrinter.slots.find((s) => s.id === part.slotId);
      if (slot && !seen.has(slot.id)) {
        seen.add(slot.id);
        list.push(slot);
      }
    }
    return list.sort((a, b) => a.slot_index - b.slot_index);
  }, [activePrinter, plateParts]);

  const isMulticolorPlate = usedSlotDetails.length >= 2;

  const distinctMaterials = useMemo(() => {
    const mats = new Set<string>();
    for (const slot of usedSlotDetails) {
      const mat = slot.material?.trim().toUpperCase();
      if (mat) mats.add(mat);
    }
    return Array.from(mats);
  }, [usedSlotDetails]);

  const hasMixedMaterials = distinctMaterials.length >= 2;

  const sliceButtonLabel = (() => {
    if (job?.status === 'SLICING_QUEUED') {
      return job.slice_queue_position != null && job.slice_queue_position > 0
        ? t.workspace.slicingQueuedPos.replace('{pos}', String(job.slice_queue_position))
        : t.workspace.slicingQueued;
    }
    if (job?.status === 'SLICING' || slicing) {
      return t.workspace.slicingInProgress;
    }
    if (job?.status === 'SLICE_FAILED') {
      return t.workspace.retrySliceBtn;
    }
    return t.workspace.sliceBtn;
  })();

  const isSlicedAndFresh =
    job != null &&
    job.status === 'SLICED' &&
    !sliceStale &&
    !boundsSummary.plateBounds.outOfBounds;
  const isPrinterBusy = activePrinter?.status === 'printing';

  const estimatedGrams = job?.estimated_grams ?? 0;
  const availableGrams = user?.available_grams ?? 0;
  const remainingAfter = availableGrams - estimatedGrams;

  return (
    <div className="flex min-h-[calc(100dvh-3.5rem)] flex-col md:h-[calc(100dvh-3.5rem)] md:flex-row md:overflow-hidden">
      {/* Left Matte Studio Inspector (stacks below 3D stage on mobile, side-by-side on md+) */}
      <aside className="order-2 flex w-full shrink-0 flex-col border-t border-black/[0.08] bg-white dark:border-white/[0.08] dark:bg-[#15171C] md:order-1 md:w-[290px] md:border-r md:border-t-0 lg:w-[340px]">
        <div className="flex-1 space-y-4 overflow-y-auto p-3.5 sm:p-4 md:space-y-5 lg:p-5">
          {/* Printer & Filament Section (collapsible on mobile, always expanded on md+) */}
          <section className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <button
                type="button"
                onClick={() => setMobilePrinterOpen((prev) => !prev)}
                aria-expanded={mobilePrinterOpen}
                className="flex min-h-[44px] w-full items-center justify-between gap-2 rounded-xl px-1 text-left transition-colors active:bg-black/[0.04] dark:active:bg-white/[0.05] md:hidden"
              >
                <div className="min-w-0 flex-1">
                  <h2 className="text-xs font-semibold text-[#111318] dark:text-[#F4F5F7]">
                    {t.workspace.step1Title}
                  </h2>
                  {!mobilePrinterOpen && activePrinter && (
                    <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                      <span className="truncate font-medium text-[#111318] dark:text-[#F4F5F7]">
                        {activePrinter.name}
                      </span>
                      {activeSlot && (
                        <>
                          <span aria-hidden="true">·</span>
                          <span
                            className="inline-block h-2.5 w-2.5 shrink-0 rounded-full border border-black/15 dark:border-white/20"
                            style={{ backgroundColor: activeSlot.color_hex || '#00A7D9' }}
                          />
                          <span className="truncate">
                            {activeSlot.filament_name || activeSlot.label}
                          </span>
                        </>
                      )}
                    </div>
                  )}
                </div>
                <ChevronDown
                  aria-hidden="true"
                  className={`h-4 w-4 shrink-0 text-[#5B616E] transition-transform dark:text-[#9399A6] ${
                    mobilePrinterOpen ? 'rotate-180' : ''
                  }`}
                />
              </button>
              <h2 className="hidden text-xs font-semibold text-[#111318] dark:text-[#F4F5F7] md:block">
                {t.workspace.step1Title}
              </h2>
            </div>

            <div className={`${mobilePrinterOpen ? 'block' : 'hidden'} space-y-3 md:block`}>
              {loadingInit ? (
                <div className="flex items-center gap-2 py-4 text-xs text-[#5B616E] dark:text-[#9399A6]">
                  <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin text-[#00A7D9]" />
                  {t.common.loading}
                </div>
              ) : (
                <PrinterSelector
                  printers={printers}
                  selectedPrinterId={selectedPrinterId}
                  selectedSlotId={selectedSlotId}
                  onSelectPrinter={handleSelectPrinter}
                  onSelectSlot={handleSelectSlot}
                />
              )}
              {isPrinterBusy && (
                <div className="flex items-start gap-2 rounded-xl bg-amber-500/12 px-3 py-2 text-xs font-medium text-amber-800 dark:text-amber-300">
                  <AlertCircle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  <span>{t.workspace.printerBusyNotice}</span>
                </div>
              )}
            </div>
          </section>

          <div className="h-px bg-black/[0.07] dark:bg-white/[0.08]" />

          {/* STL Model Upload + Samples */}
          <section className="space-y-3">
            <h2 className="text-xs font-semibold text-[#111318] dark:text-[#F4F5F7]">
              {t.workspace.step2Title}
            </h2>

            <div
              role="button"
              tabIndex={isSlicingActive ? -1 : 0}
              aria-disabled={isSlicingActive}
              onDragOver={(e) => {
                e.preventDefault();
                if (!isSlicingActive) setDragOver(true);
              }}
              onDragLeave={() => setDragOver(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragOver(false);
                if (isSlicingActive) return;
                const dropped = Array.from(e.dataTransfer.files ?? []);
                if (dropped.length > 0) void handleUploadFiles(dropped);
              }}
              onClick={() => {
                if (!isSlicingActive) fileInputRef.current?.click();
              }}
              onKeyDown={(e) => {
                if (isSlicingActive) return;
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  fileInputRef.current?.click();
                }
              }}
              className={`rounded-xl border border-dashed px-4 py-4 text-center transition-colors focus:outline-none focus:ring-2 focus:ring-[#00A7D9]/40 ${
                isSlicingActive
                  ? 'cursor-not-allowed opacity-60 border-black/[0.12] bg-[#F6F7F9] dark:border-white/[0.1] dark:bg-[#0D0E11]'
                  : dragOver
                    ? 'cursor-pointer border-[#00A7D9] bg-[#00A7D9]/[0.07]'
                    : 'cursor-pointer border-black/[0.15] bg-[#F6F7F9] hover:border-[#00A7D9]/70 dark:border-white/[0.14] dark:bg-[#0D0E11]'
              }`}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".stl"
                multiple
                disabled={isSlicingActive}
                className="hidden"
                onChange={(e) => {
                  const chosen = Array.from(e.target.files ?? []);
                  if (chosen.length > 0) void handleUploadFiles(chosen);
                  e.target.value = '';
                }}
              />
              {uploading ? (
                <div className="flex items-center justify-center gap-2 py-1 text-xs font-medium text-[#5B616E] dark:text-[#9399A6]">
                  <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin text-[#00A7D9]" />
                  <span>{t.workspace.uploadingMesh}</span>
                </div>
              ) : (
                <div className="flex flex-col items-center gap-1">
                  <Upload aria-hidden="true" className="h-4 w-4 text-[#5B616E] dark:text-[#9399A6]" />
                  <p className="text-xs font-medium text-[#111318] dark:text-[#F4F5F7]">
                    {job && !isAlreadySubmitted
                      ? t.workspace.dropzoneAddMoreTitle
                      : t.workspace.dropzoneTitle}
                  </p>
                  <p className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                    {t.workspace.dropzoneSubtitle}
                  </p>
                  {job?.original_filename && (
                    <span className="mt-1 inline-flex max-w-full items-center gap-1.5 rounded-md bg-[#00A7D9]/12 px-2 py-0.5 font-mono text-[11px] font-medium text-[#007BA3] dark:text-[#38C6F4]">
                      <FileUp aria-hidden="true" className="h-3 w-3 shrink-0" />
                      <span className="truncate">{job.original_filename}</span>
                    </span>
                  )}
                </div>
              )}
            </div>

            {skippedFilesWarning && skippedFilesWarning.length > 0 && (
              <div
                role="status"
                className="flex items-start gap-2 rounded-xl border border-amber-500/25 bg-amber-500/12 px-3 py-2 text-xs text-amber-800 dark:text-amber-300"
              >
                <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span className="min-w-0 flex-1 break-words">
                  {t.workspace.skippedNonStlBanner.replace(
                    '{files}',
                    skippedFilesWarning.join(', ')
                  )}
                </span>
                <button
                  type="button"
                  aria-label={t.common.close}
                  onClick={() => setSkippedFilesWarning(null)}
                  className="inline-flex min-h-[24px] min-w-[24px] shrink-0 items-center justify-center rounded-md hover:bg-black/[0.06] dark:hover:bg-white/[0.08]"
                >
                  <X aria-hidden="true" className="h-3.5 w-3.5" />
                </button>
              </div>
            )}

            {samples.length > 0 && (
              <div className="space-y-1.5">
                <label
                  htmlFor="sample-model-select"
                  className="block text-[11px] font-medium text-[#5B616E] dark:text-[#9399A6]"
                >
                  {t.workspace.orLoadSample}
                </label>
                <div className="flex gap-2">
                  <select
                    id="sample-model-select"
                    value={selectedSampleId}
                    disabled={isSlicingActive}
                    onChange={(e) => setSelectedSampleId(e.target.value)}
                    className="studio-input min-h-[44px] min-w-0 flex-1 py-2 text-xs md:min-h-0 md:py-1.5"
                  >
                    {samples.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name}
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={uploading || isSlicingActive || !selectedSampleId || !selectedSlotId}
                    onClick={handleLoadSample}
                    className="btn-secondary min-h-[44px] shrink-0 px-3.5 py-2 text-xs md:min-h-0 md:px-3 md:py-1.5"
                  >
                    {t.workspace.loadSampleBtn}
                  </button>
                </div>
              </div>
            )}

            {job && (
              <p className="hidden text-[11px] leading-relaxed text-[#5B616E] dark:text-[#9399A6] md:block">
                {t.workspace.autoOrientHint}
              </p>
            )}
          </section>

          {/* Objects on plate panel */}
          {job && plateParts.length > 0 && (
            <>
              <div className="h-px bg-black/[0.07] dark:bg-white/[0.08]" />
              <section className="space-y-2.5" aria-label={t.workspace.objectsOnPlateTitle}>
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-2">
                    <h2 className="text-xs font-semibold text-[#111318] dark:text-[#F4F5F7]">
                      {t.workspace.objectsOnPlateTitle}
                    </h2>
                    <span className="rounded-full bg-black/[0.06] px-2 py-0.5 font-mono text-[11px] font-semibold tabular-nums text-[#111318] dark:bg-white/[0.09] dark:text-[#F4F5F7]">
                      {plateParts.length}
                    </span>
                  </div>
                  <button
                    type="button"
                    disabled={isPlateBusy}
                    onClick={() => void handleClearPlate()}
                    className="inline-flex min-h-[28px] shrink-0 items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium text-rose-600 transition-colors hover:bg-rose-500/10 disabled:opacity-45 dark:text-rose-400"
                  >
                    <Trash2 aria-hidden="true" className="h-3 w-3" />
                    <span>{t.workspace.clearPlateBtn}</span>
                  </button>
                </div>

                {isMulticolorPlate && (
                  <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-[#00A7D9]/25 bg-[#00A7D9]/[0.08] px-2.5 py-2 text-[11px] font-medium text-[#007BA3] dark:text-[#38C6F4]">
                    <Layers aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
                    <span>{t.workspace.multicolorPrimeTowerBadge}</span>
                    <span className="ml-auto inline-flex items-center gap-1">
                      {usedSlotDetails.map((slot) => (
                        <span
                          key={slot.id}
                          title={`${slot.label}: ${slot.filament_name || ''}`}
                          className="h-3 w-3 rounded-full border border-black/20 dark:border-white/25"
                          style={{ backgroundColor: slot.color_hex || '#00A7D9' }}
                        />
                      ))}
                    </span>
                  </div>
                )}

                {hasMixedMaterials && (
                  <div className="flex items-start gap-2 rounded-xl border border-amber-500/25 bg-amber-500/12 px-2.5 py-2 text-[11px] font-medium text-amber-800 dark:text-amber-300">
                    <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                    <span>
                      {t.workspace.mixedMaterialWarning.replace(
                        '{materials}',
                        distinctMaterials.join(' + ')
                      )}
                    </span>
                  </div>
                )}

                <ul className="space-y-1.5">
                  {plateParts.map((part) => {
                    const isSelected = part.id === selectedPartId;
                    const isOob = boundsSummary.outOfBoundsPartIds.includes(part.id);
                    const slot =
                      activePrinter?.slots.find((s) => s.id === part.slotId) ?? activeSlot;
                    const swatchColor = slot?.color_hex ?? '#00A7D9';
                    const hasUnloadedSelected =
                      slot != null && !loadedPrinterSlots.some((s) => s.id === slot.id);

                    return (
                      <li
                        key={part.id}
                        className={`rounded-xl border p-2 transition-colors ${
                          isSelected
                            ? 'border-[#00A7D9]/70 bg-[#00A7D9]/[0.08] dark:bg-[#00A7D9]/[0.12]'
                            : 'border-black/[0.07] bg-[#F6F7F9] hover:border-black/[0.14] dark:border-white/[0.08] dark:bg-[#0D0E11] dark:hover:border-white/[0.15]'
                        }`}
                      >
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => setSelectedPartId(part.id)}
                            aria-current={isSelected ? 'true' : undefined}
                            className="flex min-h-[28px] min-w-0 flex-1 items-center gap-2 text-left"
                          >
                            <span
                              aria-hidden="true"
                              className="h-3 w-3 shrink-0 rounded-full border border-black/15 dark:border-white/20"
                              style={{ backgroundColor: swatchColor }}
                            />
                            <span className="truncate text-xs font-medium text-[#111318] dark:text-[#F4F5F7]">
                              {part.originalFilename}
                            </span>
                            {isOob && (
                              <span
                                aria-label={t.workspace.outOfBoundsBanner}
                                className="h-2 w-2 shrink-0 rounded-full bg-rose-500"
                              />
                            )}
                          </button>

                          {!isAlreadySubmitted && (
                            <div className="flex shrink-0 items-center gap-1">
                              <button
                                type="button"
                                disabled={isPlateBusy}
                                onClick={() => void handleClonePart(part.id, 1)}
                                title={t.workspace.quickCloneTooltip}
                                aria-label={`${t.workspace.quickCloneTooltip} ${part.originalFilename}`}
                                className="inline-flex min-h-[26px] min-w-[28px] items-center justify-center gap-0.5 rounded-md border border-black/[0.08] bg-white px-1.5 font-mono text-[11px] font-semibold text-[#111318] transition-colors hover:bg-black/[0.04] disabled:opacity-45 dark:border-white/[0.1] dark:bg-[#15171C] dark:text-[#F4F5F7] dark:hover:bg-white/[0.07]"
                              >
                                <Copy aria-hidden="true" className="h-2.5 w-2.5" />
                                <span>{t.workspace.quickCloneBtn}</span>
                              </button>
                              <button
                                type="button"
                                disabled={isPlateBusy}
                                onClick={() => void handleDeletePart(part.id)}
                                title={t.workspace.deletePartTooltip}
                                aria-label={`${t.workspace.deletePartTooltip} ${part.originalFilename}`}
                                className="inline-flex min-h-[26px] min-w-[26px] items-center justify-center rounded-md text-[#5B616E] transition-colors hover:bg-rose-500/12 hover:text-rose-600 disabled:opacity-45 dark:text-[#9399A6] dark:hover:text-rose-400"
                              >
                                {deletingPartId === part.id ? (
                                  <Loader2 aria-hidden="true" className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                  <Trash2 aria-hidden="true" className="h-3.5 w-3.5" />
                                )}
                              </button>
                            </div>
                          )}
                        </div>

                        {activePrinter?.has_mmu && loadedPrinterSlots.length > 0 && (
                          <div className="mt-1.5 flex items-center gap-2 pl-5">
                            <select
                              aria-label={`${t.workspace.partSlotLabel} — ${part.originalFilename}`}
                              value={String(part.slotId)}
                              disabled={isSlicingActive || isAlreadySubmitted}
                              onChange={(e) =>
                                handlePartSlotChange(part.id, Number(e.target.value))
                              }
                              className="studio-input min-h-[28px] w-full py-1 text-[11px]"
                            >
                              {hasUnloadedSelected && slot && (
                                <option value={String(slot.id)}>
                                  {slot.label || `Slot ${slot.slot_index}`} —{' '}
                                  {slot.filament_name || t.workspace.emptySlot}
                                </option>
                              )}
                              {loadedPrinterSlots.map((s) => (
                                <option key={s.id} value={String(s.id)}>
                                  {s.label || `Slot ${s.slot_index}`} · {s.filament_name} (
                                  {s.material})
                                </option>
                              ))}
                            </select>
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              </section>
            </>
          )}
        </div>

        {/* Pinned Bottom Slice Summary & Action Footer */}
        {(job || error || successMsg) && (
          <div className="border-t border-black/[0.08] bg-[#F6F7F9] p-3.5 pb-[max(0.875rem,env(safe-area-inset-bottom))] dark:border-white/[0.08] dark:bg-[#0D0E11] sm:p-4">
            {error && (
              <div className="mb-3 flex items-center gap-2 rounded-xl bg-rose-500/10 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                <AlertCircle aria-hidden="true" className="h-3.5 w-3.5 shrink-0" />
                <span className="min-w-0 flex-1 break-words">{error}</span>
                <button
                  type="button"
                  onClick={() => setError(null)}
                  className="inline-flex min-h-[44px] shrink-0 items-center px-1.5 font-medium underline md:min-h-0 md:px-0"
                >
                  {t.common.close}
                </button>
              </div>
            )}

            {successMsg && (
              <div className="mb-3 space-y-1.5 rounded-xl bg-emerald-500/10 px-3 py-2.5 text-xs text-emerald-800 dark:text-emerald-300">
                <div className="flex items-center gap-2 font-medium">
                  <CheckCircle2 aria-hidden="true" className="h-4 w-4 shrink-0" />
                  <span>{successMsg}</span>
                </div>
                <button
                  type="button"
                  onClick={onNavigateMyPrints}
                  className="inline-flex min-h-[44px] items-center text-xs font-semibold text-[#007BA3] underline dark:text-[#38C6F4] md:min-h-0"
                >
                  {t.workspace.viewInMyPrints}
                </button>
              </div>
            )}

            {job && (
              <div className="space-y-3">
                {sliceStale && !isAlreadySubmitted && job.estimated_grams != null && (
                  <p className="text-xs text-amber-700 dark:text-amber-400">
                    {t.workspace.reSliceNotice}
                  </p>
                )}

                {job.status === 'SLICED' && job.estimated_grams != null && (
                  <div className="space-y-2.5">
                    <div className="grid grid-cols-3 gap-2 border-b border-black/[0.07] pb-2.5 dark:border-white/[0.08]">
                      <div className="min-w-0">
                        <div className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                          {t.workspace.estimateGrams}
                        </div>
                        <div className="font-mono text-sm font-semibold tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                          {job.estimated_grams.toFixed(1)} {t.common.grams}
                        </div>
                      </div>
                      <div className="min-w-0">
                        <div className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                          {t.workspace.estimateTime}
                        </div>
                        <div className="font-mono text-sm font-semibold tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                          {formatMinutes(job.estimated_minutes, lang)}
                        </div>
                      </div>
                      <div className="min-w-0">
                        <div className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                          {t.workspace.estimateLayers}
                        </div>
                        <div className="font-mono text-sm font-semibold tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                          {job.layer_count ?? '—'}
                        </div>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <span className="text-[#5B616E] dark:text-[#9399A6]">
                        {t.workspace.supportsTitle}
                      </span>
                      <span
                        className={`rounded-md px-2 py-0.5 text-[11px] font-medium ${
                          job.supports_enabled !== false
                            ? 'bg-[#00A7D9]/12 text-[#007BA3] dark:text-[#38C6F4]'
                            : 'bg-black/[0.06] text-[#5B616E] dark:bg-white/[0.08] dark:text-[#9399A6]'
                        }`}
                      >
                        {job.supports_enabled !== false
                          ? t.workspace.supportsActiveBadge
                          : t.workspace.supportsOffBadge}
                      </span>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-xs tabular-nums">
                      <span className="text-[#5B616E] dark:text-[#9399A6]">
                        {t.workspace.budgetImpact}
                      </span>
                      <span className="font-mono font-medium text-[#111318] dark:text-[#F4F5F7]">
                        {remainingAfter.toFixed(1)} {t.common.grams} {t.workspace.remainingAfter}
                      </span>
                    </div>

                    {job.budget_check?.can_auto_submit ? (
                      <div className="text-xs font-medium text-emerald-700 dark:text-emerald-400">
                        {t.workspace.withinLimits}
                      </div>
                    ) : (
                      <div className="space-y-0.5 text-xs font-medium text-amber-700 dark:text-amber-400">
                        {(job.budget_check?.exceeds_grams_by ?? 0) > 0 && (
                          <div className="tabular-nums">
                            {t.workspace.overGrams} +{job.budget_check!.exceeds_grams_by.toFixed(1)}{' '}
                            {t.common.grams}
                          </div>
                        )}
                        {(job.budget_check?.exceeds_minutes_by ?? 0) > 0 && (
                          <div className="tabular-nums">
                            {t.workspace.overMinutes} +{Math.round(job.budget_check!.exceeds_minutes_by)}{' '}
                            {t.common.minutes}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

                {/* Primary CTA + Organic Tree Supports Toggle */}
                {!isAlreadySubmitted && (
                  <div className="flex flex-col gap-2.5">
                    <button
                      type="button"
                      role="switch"
                      aria-checked={supportsEnabled}
                      aria-label={t.workspace.supportsTitle}
                      disabled={isSlicingActive}
                      onClick={() => {
                        setSupportsEnabled((prev) => !prev);
                        setSliceStale(true);
                        setSuccessMsg(null);
                      }}
                      className="flex min-h-[48px] w-full cursor-pointer items-center justify-between gap-3 rounded-xl border border-black/[0.07] bg-white px-3 py-2.5 text-left transition-colors hover:border-black/[0.12] focus:outline-none focus:ring-2 focus:ring-[#00A7D9]/40 disabled:cursor-not-allowed disabled:opacity-60 dark:border-white/[0.08] dark:bg-[#15171C] dark:hover:border-white/[0.14]"
                    >
                      <div className="min-w-0">
                        <div className="text-xs font-medium text-[#111318] dark:text-[#F4F5F7]">
                          {t.workspace.supportsTitle}
                        </div>
                        <div className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                          {t.workspace.supportsSubtitle}
                        </div>
                      </div>
                      <span
                        aria-hidden="true"
                        className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors ${
                          supportsEnabled
                            ? 'bg-[#00A7D9]'
                            : 'bg-black/[0.14] dark:bg-white/[0.16]'
                        }`}
                      >
                        <span
                          className={`inline-block h-5 w-5 transform rounded-full bg-white shadow-sm transition-transform ${
                            supportsEnabled ? 'translate-x-[22px]' : 'translate-x-[2px]'
                          }`}
                        />
                      </span>
                    </button>

                    {workspaceMode === 'prepare' ? (
                      !isSlicedAndFresh || job.status !== 'SLICED' ? (
                        <button
                          type="button"
                          onClick={handleSlice}
                          disabled={
                            isSlicingActive ||
                            boundsSummary.plateBounds.outOfBounds ||
                            !selectedSlotId ||
                            plateParts.length === 0
                          }
                          className="btn-primary min-h-[44px] w-full py-2.5"
                        >
                          {isSlicingActive && <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />}
                          {sliceButtonLabel}
                        </button>
                      ) : (
                        <>
                          <button
                            type="button"
                            onClick={() => setWorkspaceMode('preview')}
                            className="btn-primary min-h-[44px] w-full py-2.5"
                          >
                            {t.workspace.tabs.viewPreview}
                          </button>
                          <button
                            type="button"
                            onClick={handleSlice}
                            disabled={
                              isSlicingActive ||
                              boundsSummary.plateBounds.outOfBounds ||
                              !selectedSlotId ||
                              plateParts.length === 0
                            }
                            className="btn-secondary min-h-[44px] w-full py-2"
                          >
                            {isSlicingActive && <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />}
                            {isSlicingActive ? sliceButtonLabel : t.workspace.tabs.reSliceBtn}
                          </button>
                        </>
                      )
                    ) : (
                      <>
                        {isPrinterBusy && (
                          <div className="flex items-start gap-2 rounded-xl bg-amber-500/12 px-3 py-2 text-xs font-medium text-amber-800 dark:text-amber-300">
                            <AlertCircle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                            <span>{t.workspace.printerBusyNotice}</span>
                          </div>
                        )}
                        {!isSlicedAndFresh || job.status !== 'SLICED' ? (
                          <button
                            type="button"
                            onClick={handleSlice}
                            disabled={
                              isSlicingActive ||
                              boundsSummary.plateBounds.outOfBounds ||
                              !selectedSlotId ||
                              plateParts.length === 0
                            }
                            className="btn-primary min-h-[44px] w-full py-2.5"
                          >
                            {isSlicingActive && <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />}
                            {sliceButtonLabel}
                          </button>
                        ) : activePrinter && activePrinter.is_fdm_linked === false ? (
                          <div className="space-y-2">
                            <div className="rounded-xl bg-[#00A7D9]/10 px-3 py-2 text-[11px] font-medium text-[#007BA3] dark:text-[#38C6F4]">
                              {t.workspace.standalonePrinterNote}
                            </div>
                            <button
                              type="button"
                              disabled={downloadingGcode || previewState.loading || !previewState.ready}
                              onClick={() => void handleDownloadGcode()}
                              className="btn-primary min-h-[44px] w-full py-2.5"
                            >
                              {downloadingGcode && <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />}
                              {downloadingGcode ? t.workspace.downloadingGcode : t.workspace.downloadGcodeBtn}
                            </button>
                          </div>
                        ) : job.budget_check?.can_auto_submit ? (
                          <button
                            type="button"
                            disabled={
                              submitting ||
                              isPrinterBusy ||
                              previewState.loading ||
                              !previewState.ready
                            }
                            onClick={() => void handleSubmit(false)}
                            className="btn-primary min-h-[44px] w-full py-2.5"
                          >
                            {submitting && <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />}
                            {submitting ? t.workspace.submittingBtn : t.workspace.submitBtn}
                          </button>
                        ) : (
                          <button
                            type="button"
                            disabled={
                              submitting ||
                              isPrinterBusy ||
                              previewState.loading ||
                              !previewState.ready
                            }
                            onClick={() => setApprovalModalOpen(true)}
                            className="inline-flex min-h-[44px] w-full items-center justify-center rounded-xl bg-amber-500 px-4 py-2.5 text-sm font-medium text-slate-950 transition-colors hover:bg-amber-400 disabled:opacity-45"
                          >
                            {t.workspace.requestApprovalBtn}
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => setWorkspaceMode('prepare')}
                          className="btn-secondary min-h-[44px] w-full py-2"
                        >
                          {t.workspace.tabs.backToPrepare}
                        </button>
                      </>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </aside>

      {/* Full-Bleed Three.js Build Plate Stage (first on mobile for immediate 3D visibility) */}
      <div className="relative order-1 h-[46dvh] min-h-[290px] max-h-[420px] w-full shrink-0 sm:h-[50dvh] sm:max-h-[460px] md:order-2 md:h-auto md:max-h-none md:min-h-0 md:flex-1">
        <BuildPlate3D
          jobId={job?.id ?? null}
          parts={buildPlateParts}
          selectedPartId={selectedPartId}
          onSelectPart={setSelectedPartId}
          onPartTransformChange={handlePartTransformChange}
          onPlateBoundsChange={setBoundsSummary}
          onDropFiles={handleDropFiles}
          onArrange={handleArrangePlate}
          arranging={arranging}
          onClonePart={handleClonePlatePart}
          cloning={cloning}
          onDeletePart={handleDeletePlatePart}
          onReorientPart={handleReorientPlatePart}
          reorienting={reorienting}
          extruderColors={extruderColors}
          isVisible={isVisible}
          bedX={activePrinter?.bed_x_mm ?? 250}
          bedY={activePrinter?.bed_y_mm ?? 220}
          bedZ={activePrinter?.bed_z_mm ?? 220}
          filamentColor={activeSlot?.color_hex ?? '#00A7D9'}
          workspaceMode={workspaceMode}
          onWorkspaceModeChange={setWorkspaceMode}
          canPreview={Boolean(job?.gcode_filename && sliceVersion > 0)}
          sliceVersion={sliceVersion}
          sliceStale={sliceStale}
          onReSlice={handleSlice}
          slicing={isSlicingActive}
          onPreviewStateChange={setPreviewState}
        />
      </div>

      {approvalModalOpen && (
        <ApprovalModal
          open={approvalModalOpen}
          onClose={() => setApprovalModalOpen(false)}
          onSubmit={handleRequestApproval}
          submitting={submitting}
          exceedsGramsBy={job?.budget_check?.exceeds_grams_by ?? 0}
          exceedsMinutesBy={job?.budget_check?.exceeds_minutes_by ?? 0}
          teachers={user?.teachers ?? EMPTY_TEACHERS}
        />
      )}

      {bedCheckBlocked && (
        <BedCheckBlockedModal
          detail={bedCheckBlocked}
          busy={submitting}
          onClose={() => setBedCheckBlocked(null)}
          onRetry={() => handleSubmit(false)}
          onOverride={bedCheckBlocked.can_override ? () => handleSubmit(true) : undefined}
        />
      )}
    </div>
  );
}
