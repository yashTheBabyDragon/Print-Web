import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Camera,
  CheckCircle2,
  FlaskConical,
  History,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Trash2,
  X,
  XCircle,
} from 'lucide-react';
import { api } from '../../api/client';
import { useI18n } from '../../i18n';
import type {
  AdminPrinter,
  BedCheckLogEntry,
  BedCheckResult,
  BedTypeHint,
  CameraAuthType,
} from '../../types/api';
import { translateApiError } from '../../utils/errors';
import { BedCheckStatusBadge } from '../StatusBadge';

const DEFAULT_ROI: number[][] = [
  [0.15, 0.2],
  [0.85, 0.2],
  [0.85, 0.85],
  [0.15, 0.85],
];

interface BedCheckCalibrationModalProps {
  printer: AdminPrinter;
  canEdit?: boolean;
  onClose: () => void;
  onSaved: () => Promise<void>;
}

export function BedCheckCalibrationModal({
  printer,
  canEdit = true,
  onClose,
  onSaved,
}: BedCheckCalibrationModalProps) {
  const { t } = useI18n();

  // Form state
  const [enabled, setEnabled] = useState<boolean>(Boolean(printer.bed_check_enabled));
  const [cameraUrl, setCameraUrl] = useState<string>(printer.camera_snapshot_url ?? '');
  const [authType, setAuthType] = useState<CameraAuthType>(printer.camera_auth_type ?? 'none');
  const [authUsername, setAuthUsername] = useState<string>(printer.camera_auth_username ?? '');
  const [authSecret, setAuthSecret] = useState<string>('');
  const [clearSecret, setClearSecret] = useState<boolean>(false);
  const [authHeaderName, setAuthHeaderName] = useState<string>(printer.camera_auth_header_name ?? 'X-Api-Key');
  const [sensitivity, setSensitivity] = useState<number>(printer.bed_check_sensitivity ?? 0.5);
  const [bedType, setBedType] = useState<BedTypeHint>(printer.bed_check_bed_type ?? 'auto');
  const [roi, setRoi] = useState<number[][]>(
    printer.bed_check_roi && printer.bed_check_roi.length === 4 ? printer.bed_check_roi : DEFAULT_ROI
  );
  const [exclusionZones, setExclusionZones] = useState<number[][][]>(
    printer.bed_check_exclusion_zones ?? []
  );
  const [hasReference, setHasReference] = useState<boolean>(Boolean(printer.has_bed_check_reference_image));

  // Canvas interaction state
  const [mode, setMode] = useState<'roi' | 'exclusion'>('roi');
  const [activeDragIdx, setActiveDragIdx] = useState<number | null>(null);
  const [drawingPoly, setDrawingPoly] = useState<number[][]>([]);
  const svgRef = useRef<SVGSVGElement | null>(null);

  // Snapshot & test state
  const [snapshotUrl, setSnapshotUrl] = useState<string | null>(null);
  const [loadingSnapshot, setLoadingSnapshot] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<BedCheckResult | null>(null);
  const [showDebugOverlay, setShowDebugOverlay] = useState(true);
  const [capturingRef, setCapturingRef] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Logs tab
  const [showLogs, setShowLogs] = useState(false);
  const [logs, setLogs] = useState<BedCheckLogEntry[]>([]);
  const [loadingLogs, setLoadingLogs] = useState(false);

  const revokeSnapshot = useCallback((url: string | null) => {
    if (url && url.startsWith('blob:')) {
      URL.revokeObjectURL(url);
    }
  }, []);

  useEffect(() => {
    return () => {
      revokeSnapshot(snapshotUrl);
    };
  }, [snapshotUrl, revokeSnapshot]);

  const loadSnapshot = useCallback(async () => {
    setLoadingSnapshot(true);
    setError(null);
    try {
      const nextUrl = await api.adminFetchPrinterCameraSnapshot(printer.id);
      setSnapshotUrl((prev) => {
        revokeSnapshot(prev);
        return nextUrl;
      });
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setLoadingSnapshot(false);
    }
  }, [printer.id, revokeSnapshot, t]);

  useEffect(() => {
    if (printer.camera_snapshot_url) {
      void loadSnapshot();
    }
  }, [printer.camera_snapshot_url, loadSnapshot]);

  const loadLogs = useCallback(async () => {
    setLoadingLogs(true);
    try {
      const data = await api.adminGetBedCheckLogs(printer.id, 30);
      setLogs(data);
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setLoadingLogs(false);
    }
  }, [printer.id, t]);

  const persistSettings = async (silent = false) => {
    setSaving(true);
    setError(null);
    if (!silent) setNotice(null);
    try {
      await api.adminUpdatePrinter(printer.id, {
        bed_check_enabled: enabled,
        camera_snapshot_url: cameraUrl.trim() || null,
        camera_auth_type: authType,
        camera_auth_username: authUsername.trim() || null,
        camera_auth_secret: authSecret.trim() ? authSecret.trim() : undefined,
        clear_camera_auth_secret: clearSecret,
        camera_auth_header_name: authHeaderName.trim() || null,
        bed_check_roi: roi,
        bed_check_exclusion_zones: exclusionZones,
        bed_check_sensitivity: sensitivity,
        bed_check_bed_type: bedType,
      });
      setAuthSecret('');
      setClearSecret(false);
      await onSaved();
      if (!silent) {
        setNotice(t.bedCheck.calibration.savedNotice);
      }
      return true;
    } catch (err) {
      setError(translateApiError(err, t));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const handleSaveAndLoadSnapshot = async () => {
    const ok = await persistSettings(true);
    if (ok && cameraUrl.trim()) {
      await loadSnapshot();
    }
  };

  const handleTestCheck = async () => {
    setTesting(true);
    setError(null);
    try {
      // Save camera URL/auth first if changed so backend can fetch snapshot
      if (canEdit && cameraUrl.trim() !== (printer.camera_snapshot_url ?? '')) {
        const ok = await persistSettings(true);
        if (!ok) return;
      }
      const res = await api.adminRunPrinterBedCheck(printer.id, {
        roi,
        exclusion_zones: exclusionZones,
        sensitivity,
        bed_type: bedType,
        debug: true,
        use_reference_image: true,
      });
      setTestResult(res);
      setShowDebugOverlay(true);
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setTesting(false);
    }
  };

  const handleCaptureReference = async () => {
    setCapturingRef(true);
    setError(null);
    setNotice(null);
    try {
      if (canEdit && cameraUrl.trim() !== (printer.camera_snapshot_url ?? '')) {
        const ok = await persistSettings(true);
        if (!ok) return;
      }
      const updated = await api.adminCaptureBedReference(printer.id);
      setHasReference(Boolean(updated.has_bed_check_reference_image));
      setNotice(t.bedCheck.calibration.referenceCaptured);
      await onSaved();
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setCapturingRef(false);
    }
  };

  const handleDeleteReference = async () => {
    setCapturingRef(true);
    setError(null);
    try {
      const updated = await api.adminDeleteBedReference(printer.id);
      setHasReference(Boolean(updated.has_bed_check_reference_image));
      setNotice(t.bedCheck.calibration.referenceDeleted);
      await onSaved();
    } catch (err) {
      setError(translateApiError(err, t));
    } finally {
      setCapturingRef(false);
    }
  };

  // SVG normalized coordinate helper
  const getNormalizedCoords = (e: React.PointerEvent<SVGSVGElement>): [number, number] | null => {
    const svg = svgRef.current;
    if (!svg) return null;
    const rect = svg.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return null;
    const x = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    const y = Math.min(1, Math.max(0, (e.clientY - rect.top) / rect.height));
    return [Number(x.toFixed(4)), Number(y.toFixed(4))];
  };

  const handleSvgPointerMove = (e: React.PointerEvent<SVGSVGElement>) => {
    if (activeDragIdx === null || !canEdit) return;
    const pt = getNormalizedCoords(e);
    if (!pt) return;
    setRoi((prev) => prev.map((p, idx) => (idx === activeDragIdx ? pt : p)));
  };

  const handleSvgPointerUp = () => {
    setActiveDragIdx(null);
  };

  const handleSvgClick = (e: React.PointerEvent<SVGSVGElement>) => {
    if (mode !== 'exclusion' || !canEdit) return;
    const pt = getNormalizedCoords(e);
    if (!pt) return;
    setDrawingPoly((prev) => [...prev, pt]);
  };

  const finishExclusionPolygon = () => {
    if (drawingPoly.length >= 3) {
      setExclusionZones((prev) => [...prev, drawingPoly]);
      setDrawingPoly([]);
    }
  };

  const roiPointsStr = roi.map(([x, y]) => `${x * 100},${y * 100}`).join(' ');
  const cornerLabels = ['TL', 'TR', 'BR', 'BL'];

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
    >
      <div className="studio-surface flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between gap-3 border-b border-black/[0.08] px-5 py-4 dark:border-white/[0.09]">
          <div className="flex items-center gap-2.5">
            <Camera className="h-5 w-5 text-[#00A7D9]" />
            <div>
              <h2 className="text-base font-semibold text-[#111318] dark:text-[#F4F5F7]">
                {t.bedCheck.calibration.title} — {printer.display_name || printer.name}
              </h2>
              <div className="mt-0.5 flex items-center gap-2">
                <BedCheckStatusBadge status={printer.bed_check_status} />
                {printer.bed_check_last_checked_at && (
                  <span className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                    {new Date(printer.bed_check_last_checked_at).toLocaleString()}
                  </span>
                )}
              </div>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                const next = !showLogs;
                setShowLogs(next);
                if (next) void loadLogs();
              }}
              className="btn-secondary px-2.5 py-1.5 text-xs"
            >
              <History className="h-3.5 w-3.5" />
              {showLogs ? t.bedCheck.calibration.backToCalibration : t.bedCheck.calibration.historyBtn}
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-[#5B616E] hover:bg-black/[0.05] dark:text-[#9399A6] dark:hover:bg-white/[0.06]"
              aria-label={t.common.close}
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="overflow-y-auto p-5 space-y-4">
          {error && (
            <div className="rounded-xl bg-rose-500/12 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300">
              {error}
            </div>
          )}
          {notice && (
            <div className="rounded-xl bg-emerald-500/12 px-3.5 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
              {notice}
            </div>
          )}

          {showLogs ? (
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold text-[#111318] dark:text-[#F4F5F7]">
                  {t.bedCheck.calibration.historyTitle}
                </h3>
                <button
                  type="button"
                  disabled={loadingLogs}
                  onClick={() => void loadLogs()}
                  className="btn-secondary px-2.5 py-1 text-xs"
                >
                  {loadingLogs ? <Loader2 className="h-3 w-3 animate-spin" /> : <RefreshCw className="h-3 w-3" />}
                  {t.common.refresh}
                </button>
              </div>
              {logs.length === 0 ? (
                <p className="py-8 text-center text-xs text-[#5B616E] dark:text-[#9399A6]">
                  {t.bedCheck.calibration.historyEmpty}
                </p>
              ) : (
                <div className="overflow-x-auto rounded-xl border border-black/[0.08] dark:border-white/[0.09]">
                  <table className="w-full text-left text-xs">
                    <thead className="bg-black/[0.03] text-[11px] text-[#5B616E] dark:bg-white/[0.04] dark:text-[#9399A6]">
                      <tr>
                        <th className="px-3 py-2">{t.bedCheck.logs.time}</th>
                        <th className="px-3 py-2">{t.bedCheck.logs.trigger}</th>
                        <th className="px-3 py-2">{t.bedCheck.logs.status}</th>
                        <th className="px-3 py-2">{t.bedCheck.logs.score}</th>
                        <th className="px-3 py-2">{t.bedCheck.logs.actor}</th>
                        <th className="px-3 py-2">{t.bedCheck.logs.detail}</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-black/[0.06] dark:divide-white/[0.07]">
                      {logs.map((log) => (
                        <tr key={log.id}>
                          <td className="whitespace-nowrap px-3 py-2 tabular-nums text-[#5B616E] dark:text-[#9399A6]">
                            {new Date(log.created_at).toLocaleString()}
                          </td>
                          <td className="px-3 py-2 font-mono text-[11px]">{log.trigger}</td>
                          <td className="px-3 py-2 font-medium">{log.status}</td>
                          <td className="px-3 py-2 tabular-nums">
                            {log.obstruction_score != null ? `${Math.round(log.obstruction_score * 100)}%` : '—'}
                          </td>
                          <td className="px-3 py-2">
                            {log.overridden_by_name
                              ? `${log.overridden_by_name} (override)`
                              : log.user_name || '—'}
                          </td>
                          <td className="max-w-xs truncate px-3 py-2 text-[#5B616E] dark:text-[#9399A6]">
                            {log.error || (log.job_id ? `Job #${log.job_id}` : '—')}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
              {/* Left: Interactive ROI / Exclusion Canvas */}
              <div className="space-y-3 lg:col-span-7">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="inline-flex rounded-lg border border-black/[0.08] bg-black/[0.02] p-0.5 dark:border-white/[0.09] dark:bg-white/[0.03]">
                    <button
                      type="button"
                      onClick={() => {
                        setMode('roi');
                        setDrawingPoly([]);
                      }}
                      className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                        mode === 'roi'
                          ? 'bg-white text-[#111318] shadow-sm dark:bg-[#1D2027] dark:text-[#F4F5F7]'
                          : 'text-[#5B616E] dark:text-[#9399A6]'
                      }`}
                    >
                      {t.bedCheck.calibration.modeRoi}
                    </button>
                    <button
                      type="button"
                      onClick={() => setMode('exclusion')}
                      className={`rounded-md px-2.5 py-1 text-xs font-medium ${
                        mode === 'exclusion'
                          ? 'bg-white text-[#111318] shadow-sm dark:bg-[#1D2027] dark:text-[#F4F5F7]'
                          : 'text-[#5B616E] dark:text-[#9399A6]'
                      }`}
                    >
                      {t.bedCheck.calibration.modeExclusion} ({exclusionZones.length})
                    </button>
                  </div>

                  <div className="flex items-center gap-1.5">
                    {mode === 'roi' ? (
                      <button
                        type="button"
                        disabled={!canEdit}
                        onClick={() => setRoi(DEFAULT_ROI)}
                        className="btn-secondary px-2 py-1 text-[11px]"
                      >
                        <RotateCcw className="h-3 w-3" />
                        {t.bedCheck.calibration.resetRoi}
                      </button>
                    ) : (
                      <>
                        {drawingPoly.length >= 3 && (
                          <button
                            type="button"
                            onClick={finishExclusionPolygon}
                            className="btn-primary px-2 py-1 text-[11px]"
                          >
                            <Plus className="h-3 w-3" />
                            {t.bedCheck.calibration.finishZone}
                          </button>
                        )}
                        {drawingPoly.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setDrawingPoly((p) => p.slice(0, -1))}
                            className="btn-secondary px-2 py-1 text-[11px]"
                          >
                            {t.bedCheck.calibration.undoPoint}
                          </button>
                        )}
                        {exclusionZones.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setExclusionZones([])}
                            className="btn-secondary px-2 py-1 text-[11px] text-rose-600 dark:text-rose-400"
                          >
                            <Trash2 className="h-3 w-3" />
                            {t.bedCheck.calibration.clearZones}
                          </button>
                        )}
                      </>
                    )}
                    <button
                      type="button"
                      disabled={loadingSnapshot || !cameraUrl.trim()}
                      onClick={() => void handleSaveAndLoadSnapshot()}
                      className="btn-secondary px-2 py-1 text-[11px]"
                    >
                      {loadingSnapshot ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <RefreshCw className="h-3 w-3" />
                      )}
                      {t.bedCheck.calibration.refreshSnapshot}
                    </button>
                  </div>
                </div>

                {/* Live Snapshot + SVG Overlay */}
                <div className="relative overflow-hidden rounded-xl border border-black/[0.1] bg-[#0D0E11] dark:border-white/[0.12]">
                  {snapshotUrl ? (
                    <div className="relative w-full select-none">
                      <img
                        src={snapshotUrl}
                        alt="Printer camera snapshot"
                        draggable={false}
                        className="block w-full h-auto"
                      />
                      <svg
                        ref={svgRef}
                        viewBox="0 0 100 100"
                        preserveAspectRatio="none"
                        onPointerMove={handleSvgPointerMove}
                        onPointerUp={handleSvgPointerUp}
                        onPointerLeave={handleSvgPointerUp}
                        onPointerDown={handleSvgClick}
                        className={`absolute inset-0 h-full w-full ${
                          mode === 'exclusion' ? 'cursor-crosshair' : 'cursor-default'
                        }`}
                      >
                        {/* ROI polygon */}
                        <polygon
                          points={roiPointsStr}
                          fill="rgba(0, 167, 217, 0.16)"
                          stroke="#00A7D9"
                          strokeWidth="0.6"
                          vectorEffect="non-scaling-stroke"
                        />

                        {/* Saved exclusion zones */}
                        {exclusionZones.map((zone, zIdx) => (
                          <polygon
                            key={zIdx}
                            points={zone.map(([x, y]) => `${x * 100},${y * 100}`).join(' ')}
                            fill="rgba(244, 63, 94, 0.25)"
                            stroke="#F43F5E"
                            strokeWidth="0.6"
                            strokeDasharray="2 1"
                            vectorEffect="non-scaling-stroke"
                          />
                        ))}

                        {/* In-progress exclusion polygon */}
                        {drawingPoly.length > 0 && (
                          <>
                            <polyline
                              points={drawingPoly.map(([x, y]) => `${x * 100},${y * 100}`).join(' ')}
                              fill="rgba(245, 158, 11, 0.2)"
                              stroke="#F59E0B"
                              strokeWidth="0.6"
                              vectorEffect="non-scaling-stroke"
                            />
                            {drawingPoly.map(([x, y], pIdx) => (
                              <circle
                                key={pIdx}
                                cx={x * 100}
                                cy={y * 100}
                                r="1.4"
                                fill="#F59E0B"
                                stroke="#FFFFFF"
                                strokeWidth="0.3"
                              />
                            ))}
                          </>
                        )}

                        {/* Draggable ROI corner handles */}
                        {roi.map(([x, y], idx) => (
                          <g key={idx}>
                            <circle
                              cx={x * 100}
                              cy={y * 100}
                              r="2.4"
                              fill="#00A7D9"
                              stroke="#FFFFFF"
                              strokeWidth="0.5"
                              className={mode === 'roi' && canEdit ? 'cursor-grab active:cursor-grabbing' : ''}
                              onPointerDown={(e) => {
                                if (mode !== 'roi' || !canEdit) return;
                                e.stopPropagation();
                                (e.currentTarget as Element).setPointerCapture?.(e.pointerId);
                                setActiveDragIdx(idx);
                              }}
                            />
                            <text
                              x={x * 100}
                              y={y * 100 - 3.2}
                              textAnchor="middle"
                              fontSize="3"
                              fontWeight="bold"
                              fill="#FFFFFF"
                              stroke="#000000"
                              strokeWidth="0.4"
                              paintOrder="stroke"
                              className="pointer-events-none select-none"
                            >
                              {cornerLabels[idx]}
                            </text>
                          </g>
                        ))}
                      </svg>
                    </div>
                  ) : (
                    <div className="flex aspect-video flex-col items-center justify-center gap-2 p-6 text-center text-xs text-[#9399A6]">
                      <Camera className="h-8 w-8 opacity-40" />
                      <p>{t.bedCheck.calibration.noSnapshotHint}</p>
                    </div>
                  )}
                </div>

                <p className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                  {mode === 'roi' ? t.bedCheck.calibration.roiHelp : t.bedCheck.calibration.exclusionHelp}
                </p>

                {/* Test Bed Check result & debug overlay */}
                {testResult && (
                  <div className="space-y-2.5 rounded-xl border border-black/[0.08] p-3.5 dark:border-white/[0.09]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 text-xs font-semibold">
                        {testResult.status === 'clear' ? (
                          <CheckCircle2 className="h-4 w-4 text-emerald-500" />
                        ) : (
                          <XCircle className="h-4 w-4 text-rose-500" />
                        )}
                        <span>{t.bedCheck.status[testResult.status]}</span>
                        {testResult.confidence != null && (
                          <span className="font-normal text-[#5B616E] dark:text-[#9399A6]">
                            ({t.bedCheck.metrics.confidence}: {Math.round(testResult.confidence * 100)}% ·{' '}
                            {t.bedCheck.metrics.obstructionScore}:{' '}
                            {testResult.obstruction_score != null
                              ? `${Math.round(testResult.obstruction_score * 100)}%`
                              : '—'}
                            )
                          </span>
                        )}
                      </div>
                      {testResult.debug_overlay_data_url && (
                        <button
                          type="button"
                          onClick={() => setShowDebugOverlay((v) => !v)}
                          className="text-xs font-medium text-[#00A7D9] hover:underline"
                        >
                          {showDebugOverlay
                            ? t.bedCheck.calibration.hideOverlay
                            : t.bedCheck.calibration.showAnnotated}
                        </button>
                      )}
                    </div>
                    {testResult.error && (
                      <p className="text-xs text-rose-600 dark:text-rose-400">{testResult.error}</p>
                    )}
                    {showDebugOverlay && testResult.debug_overlay_data_url && (
                      <img
                        src={testResult.debug_overlay_data_url}
                        alt="BedCheckCV debug overlay"
                        className="max-h-72 w-full rounded-lg border border-black/[0.08] bg-black object-contain dark:border-white/[0.09]"
                      />
                    )}
                    {testResult.debug_info && (
                      <div className="flex flex-wrap gap-2 text-[11px] font-mono text-[#5B616E] dark:text-[#9399A6]">
                        {Object.entries(testResult.debug_info).map(([k, v]) => (
                          <span
                            key={k}
                            className="rounded bg-black/[0.04] px-1.5 py-0.5 dark:bg-white/[0.06]"
                          >
                            {k}: {typeof v === 'number' ? Number(v).toFixed(2) : String(v)}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>

              {/* Right: Camera & Detection Controls */}
              <div className="space-y-4 lg:col-span-5">
                <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-black/[0.08] bg-black/[0.02] px-3.5 py-2.5 text-sm font-medium text-[#111318] dark:border-white/[0.09] dark:bg-white/[0.03] dark:text-[#F4F5F7]">
                  <input
                    type="checkbox"
                    disabled={!canEdit}
                    checked={enabled}
                    onChange={(e) => setEnabled(e.target.checked)}
                    className="h-4 w-4 rounded"
                  />
                  <span>{t.bedCheck.calibration.enablePrinterBedCheck}</span>
                </label>

                <div className="space-y-2.5">
                  <div>
                    <label className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]">
                      {t.bedCheck.calibration.cameraUrl}
                    </label>
                    <input
                      type="text"
                      disabled={!canEdit}
                      value={cameraUrl}
                      onChange={(e) => setCameraUrl(e.target.value)}
                      placeholder="http://192.168.1.50/webcam/?action=snapshot"
                      className="studio-input font-mono text-xs"
                    />
                  </div>

                  <div className="grid grid-cols-2 gap-2.5">
                    <div>
                      <label className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]">
                        {t.bedCheck.calibration.cameraAuthType}
                      </label>
                      <select
                        disabled={!canEdit}
                        value={authType}
                        onChange={(e) => setAuthType(e.target.value as CameraAuthType)}
                        className="studio-input text-xs"
                      >
                        <option value="none">{t.bedCheck.calibration.authNone}</option>
                        <option value="basic">{t.bedCheck.calibration.authBasic}</option>
                        <option value="bearer">{t.bedCheck.calibration.authBearer}</option>
                        <option value="header">{t.bedCheck.calibration.authHeader}</option>
                      </select>
                    </div>

                    {authType === 'basic' && (
                      <div>
                        <label className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]">
                          {t.bedCheck.calibration.authUsername}
                        </label>
                        <input
                          type="text"
                          disabled={!canEdit}
                          value={authUsername}
                          onChange={(e) => setAuthUsername(e.target.value)}
                          className="studio-input text-xs"
                        />
                      </div>
                    )}

                    {authType === 'header' && (
                      <div>
                        <label className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]">
                          {t.bedCheck.calibration.authHeaderName}
                        </label>
                        <input
                          type="text"
                          disabled={!canEdit}
                          value={authHeaderName}
                          onChange={(e) => setAuthHeaderName(e.target.value)}
                          placeholder="X-Api-Key"
                          className="studio-input font-mono text-xs"
                        />
                      </div>
                    )}
                  </div>

                  {authType !== 'none' && (
                    <div>
                      <label className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]">
                        {t.bedCheck.calibration.authSecret}
                      </label>
                      <input
                        type="password"
                        disabled={!canEdit}
                        value={authSecret}
                        onChange={(e) => {
                          setAuthSecret(e.target.value);
                          setClearSecret(false);
                        }}
                        placeholder={
                          printer.has_camera_auth_secret
                            ? t.bedCheck.calibration.secretSavedPlaceholder
                            : t.bedCheck.calibration.secretPlaceholder
                        }
                        className="studio-input text-xs"
                      />
                      {printer.has_camera_auth_secret && canEdit && (
                        <label className="mt-1 flex items-center gap-1.5 text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                          <input
                            type="checkbox"
                            checked={clearSecret}
                            onChange={(e) => setClearSecret(e.target.checked)}
                          />
                          <span>{t.bedCheck.calibration.clearSecret}</span>
                        </label>
                      )}
                    </div>
                  )}
                </div>

                {/* Detection tuning */}
                <div className="space-y-3 rounded-xl border border-black/[0.08] p-3.5 dark:border-white/[0.09]">
                  <div>
                    <div className="mb-1 flex items-center justify-between text-xs">
                      <span className="font-medium text-[#5B616E] dark:text-[#9399A6]">
                        {t.bedCheck.calibration.sensitivity}
                      </span>
                      <span className="font-mono font-semibold tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                        {sensitivity.toFixed(2)}
                      </span>
                    </div>
                    <input
                      type="range"
                      min={0}
                      max={1}
                      step={0.05}
                      disabled={!canEdit}
                      value={sensitivity}
                      onChange={(e) => setSensitivity(Number(e.target.value))}
                      className="w-full accent-[#00A7D9]"
                    />
                    <div className="flex justify-between text-[10px] text-[#5B616E] dark:text-[#9399A6]">
                      <span>{t.bedCheck.calibration.sensitivityLow}</span>
                      <span>{t.bedCheck.calibration.sensitivityHigh}</span>
                    </div>
                  </div>

                  <div>
                    <label className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]">
                      {t.bedCheck.calibration.bedType}
                    </label>
                    <select
                      disabled={!canEdit}
                      value={bedType}
                      onChange={(e) => setBedType(e.target.value as BedTypeHint)}
                      className="studio-input text-xs"
                    >
                      <option value="auto">{t.bedCheck.calibration.bedTypeAuto}</option>
                      <option value="smooth">{t.bedCheck.calibration.bedTypeSmooth}</option>
                      <option value="textured">{t.bedCheck.calibration.bedTypeTextured}</option>
                      <option value="grid">{t.bedCheck.calibration.bedTypeGrid}</option>
                    </select>
                  </div>
                </div>

                {/* Empty-bed reference image */}
                <div className="space-y-2 rounded-xl border border-black/[0.08] p-3.5 dark:border-white/[0.09]">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium text-[#111318] dark:text-[#F4F5F7]">
                      {t.bedCheck.calibration.referenceTitle}
                    </span>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                        hasReference
                          ? 'bg-emerald-500/12 text-emerald-700 dark:text-emerald-300'
                          : 'bg-black/[0.05] text-[#5B616E] dark:bg-white/[0.08] dark:text-[#9399A6]'
                      }`}
                    >
                      {hasReference ? t.bedCheck.calibration.referenceSaved : t.bedCheck.calibration.referenceNone}
                    </span>
                  </div>
                  <p className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                    {t.bedCheck.calibration.referenceDesc}
                  </p>
                  {canEdit && (
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        disabled={capturingRef || !cameraUrl.trim()}
                        onClick={() => void handleCaptureReference()}
                        className="btn-secondary px-2.5 py-1.5 text-xs"
                      >
                        {capturingRef ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Camera className="h-3.5 w-3.5" />
                        )}
                        {t.bedCheck.calibration.captureReferenceBtn}
                      </button>
                      {hasReference && (
                        <button
                          type="button"
                          disabled={capturingRef}
                          onClick={() => void handleDeleteReference()}
                          className="btn-secondary px-2.5 py-1.5 text-xs text-rose-600 dark:text-rose-400"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          {t.bedCheck.calibration.deleteReferenceBtn}
                        </button>
                      )}
                    </div>
                  )}
                </div>

                {/* Test Bed Check CTA */}
                <button
                  type="button"
                  disabled={testing || !cameraUrl.trim()}
                  onClick={() => void handleTestCheck()}
                  className="btn-secondary w-full justify-center py-2 text-xs"
                >
                  {testing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FlaskConical className="h-3.5 w-3.5" />}
                  {testing ? t.bedCheck.calibration.testing : t.bedCheck.calibration.testBedCheckBtn}
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-2.5 border-t border-black/[0.08] px-5 py-3.5 dark:border-white/[0.09]">
          <button type="button" onClick={onClose} className="btn-secondary px-3.5 py-2 text-xs">
            {t.common.close}
          </button>
          {canEdit && !showLogs && (
            <button
              type="button"
              disabled={saving}
              onClick={() => void persistSettings(false)}
              className="btn-primary px-4 py-2 text-xs"
            >
              {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />}
              {t.common.save}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
