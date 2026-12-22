import { useState } from 'react';
import { AlertTriangle, Camera, Loader2, RefreshCw, ShieldAlert, X } from 'lucide-react';
import { useI18n } from '../i18n';
import type { BedCheckBlockedErrorDetail } from '../types/api';

interface BedCheckBlockedModalProps {
  detail: BedCheckBlockedErrorDetail;
  busy?: boolean;
  onClose: () => void;
  onRetry: () => Promise<void>;
  onOverride?: () => Promise<void>;
}

export function BedCheckBlockedModal({
  detail,
  busy = false,
  onClose,
  onRetry,
  onOverride,
}: BedCheckBlockedModalProps) {
  const { t } = useI18n();
  const [showOriginal, setShowOriginal] = useState(false);
  const [confirmedClear, setConfirmedClear] = useState(false);

  const bc = detail.bed_check;
  const isUnavailable = detail.code === 'BED_CHECK_UNAVAILABLE';
  const hasAnnotated = Boolean(bc?.debug_overlay_data_url);
  const hasOriginal = Boolean(bc?.snapshot_data_url);
  const displayImage = showOriginal
    ? bc?.snapshot_data_url || bc?.debug_overlay_data_url || null
    : bc?.debug_overlay_data_url || bc?.snapshot_data_url || null;

  const canOverride = Boolean(detail.can_override && onOverride);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
    >
      <div className="studio-surface flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl shadow-2xl">
        {/* Header */}
        <div className="flex items-start justify-between gap-3 border-b border-black/[0.08] px-5 py-4 dark:border-white/[0.09]">
          <div className="flex items-start gap-3">
            <div
              className={`mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl ${
                isUnavailable
                  ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                  : 'bg-rose-500/15 text-rose-600 dark:text-rose-400'
              }`}
            >
              <AlertTriangle className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-[#111318] dark:text-[#F4F5F7]">
                {isUnavailable ? t.bedCheck.blocked.unavailableTitle : t.bedCheck.blocked.obstructedTitle}
              </h2>
              <p className="mt-0.5 text-xs text-[#5B616E] dark:text-[#9399A6]">
                {bc?.printer_name ? `${bc.printer_name} — ` : ''}
                {isUnavailable ? t.bedCheck.blocked.unavailableDesc : t.bedCheck.blocked.obstructedDesc}
              </p>
            </div>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={onClose}
            className="rounded-lg p-1.5 text-[#5B616E] hover:bg-black/[0.05] dark:text-[#9399A6] dark:hover:bg-white/[0.06]"
            aria-label={t.common.close}
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Body */}
        <div className="space-y-4 overflow-y-auto p-5">
          {displayImage ? (
            <div className="space-y-2">
              <div className="flex items-center justify-between gap-2">
                <span className="flex items-center gap-1.5 text-xs font-medium text-[#5B616E] dark:text-[#9399A6]">
                  <Camera className="h-3.5 w-3.5" />
                  {t.bedCheck.blocked.snapshotLabel}
                </span>
                {hasAnnotated && hasOriginal && (
                  <button
                    type="button"
                    onClick={() => setShowOriginal((prev) => !prev)}
                    className="text-xs font-medium text-[#00A7D9] hover:underline"
                  >
                    {showOriginal ? t.bedCheck.calibration.showAnnotated : t.bedCheck.calibration.showOriginal}
                  </button>
                )}
              </div>
              <div className="overflow-hidden rounded-xl border border-black/[0.08] bg-black/90 dark:border-white/[0.09]">
                <img
                  src={displayImage}
                  alt={t.bedCheck.blocked.snapshotLabel}
                  className="max-h-[360px] w-full object-contain"
                />
              </div>
            </div>
          ) : (
            <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 px-4 py-3 text-xs text-amber-800 dark:text-amber-300">
              {bc?.error || detail.message}
            </div>
          )}

          {/* Metrics */}
          {bc && !isUnavailable && (
            <div className="grid grid-cols-3 gap-2.5 text-xs">
              <div className="rounded-xl border border-black/[0.07] bg-black/[0.02] px-3 py-2 dark:border-white/[0.08] dark:bg-white/[0.03]">
                <div className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                  {t.bedCheck.metrics.confidence}
                </div>
                <div className="mt-0.5 font-semibold tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                  {bc.confidence != null ? `${Math.round(bc.confidence * 100)}%` : '—'}
                </div>
              </div>
              <div className="rounded-xl border border-black/[0.07] bg-black/[0.02] px-3 py-2 dark:border-white/[0.08] dark:bg-white/[0.03]">
                <div className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                  {t.bedCheck.metrics.obstructionScore}
                </div>
                <div className="mt-0.5 font-semibold tabular-nums text-rose-600 dark:text-rose-400">
                  {bc.obstruction_score != null ? `${Math.round(bc.obstruction_score * 100)}%` : '—'}
                </div>
              </div>
              <div className="rounded-xl border border-black/[0.07] bg-black/[0.02] px-3 py-2 dark:border-white/[0.08] dark:bg-white/[0.03]">
                <div className="text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                  {t.bedCheck.metrics.objectsDetected}
                </div>
                <div className="mt-0.5 font-semibold tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                  {bc.obstructions.length}
                </div>
              </div>
            </div>
          )}

          {isUnavailable && bc?.error && displayImage && (
            <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-800 dark:text-amber-300">
              {bc.error}
            </div>
          )}

          {/* Staff override confirmation box */}
          {canOverride && (
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/[0.08] p-3.5 space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-amber-800 dark:text-amber-300">
                <ShieldAlert className="h-4 w-4 shrink-0" />
                <span>{t.bedCheck.blocked.staffOverrideTitle}</span>
              </div>
              <p className="text-xs text-[#5B616E] dark:text-[#9399A6]">
                {t.bedCheck.blocked.staffOverridePrompt}
              </p>
              <label className="flex cursor-pointer items-center gap-2 text-xs font-medium text-[#111318] dark:text-[#F4F5F7]">
                <input
                  type="checkbox"
                  checked={confirmedClear}
                  onChange={(e) => setConfirmedClear(e.target.checked)}
                  className="h-4 w-4 rounded"
                />
                <span>{t.bedCheck.blocked.staffOverrideCheckbox}</span>
              </label>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex flex-wrap items-center justify-end gap-2.5 border-t border-black/[0.08] px-5 py-3.5 dark:border-white/[0.09]">
          <button
            type="button"
            disabled={busy}
            onClick={onClose}
            className="btn-secondary px-3.5 py-2 text-xs"
          >
            {t.common.cancel}
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() => void onRetry()}
            className="btn-primary px-3.5 py-2 text-xs"
          >
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            {t.bedCheck.blocked.recheckBtn}
          </button>
          {canOverride && (
            <button
              type="button"
              disabled={busy || !confirmedClear}
              onClick={() => void onOverride?.()}
              className="inline-flex items-center gap-1.5 rounded-xl bg-amber-600 px-3.5 py-2 text-xs font-semibold text-white transition-colors hover:bg-amber-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ShieldAlert className="h-3.5 w-3.5" />}
              {t.bedCheck.blocked.overrideBtn}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
