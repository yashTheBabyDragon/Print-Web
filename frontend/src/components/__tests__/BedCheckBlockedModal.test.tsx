import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { BedCheckBlockedModal } from '../BedCheckBlockedModal';
import type { BedCheckBlockedErrorDetail } from '../../types/api';

const BASE_DETAIL: BedCheckBlockedErrorDetail = {
  code: 'BED_NOT_CLEAR',
  message: 'Print bed appears to be obstructed.',
  can_override: false,
  bed_check: {
    printer_id: 1,
    printer_name: 'Prusa MK4S',
    status: 'obstructed',
    is_clear: false,
    confidence: 0.94,
    obstruction_score: 0.87,
    obstructions: [{ bbox_normalized: [0.2, 0.2, 0.5, 0.5], bbox_warped: [100, 100, 50, 50], area_ratio: 0.05, score: 0.87 }],
    checked_at: '2026-12-22T15:00:00Z',
    snapshot_data_url: 'data:image/jpeg;base64,AAAA',
    debug_overlay_data_url: 'data:image/jpeg;base64,BBBB',
  },
};

describe('BedCheckBlockedModal', () => {
  it('shows annotated snapshot and retry button for students without override controls', async () => {
    localStorage.setItem('printweb_lang', 'en');
    const user = userEvent.setup();
    const onRetry = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();

    render(
      <I18nProvider>
        <BedCheckBlockedModal
          detail={BASE_DETAIL}
          onClose={onClose}
          onRetry={onRetry}
        />
      </I18nProvider>
    );

    expect(screen.getByText('Print Bed Obstructed')).toBeInTheDocument();
    const img = screen.getByAltText('Bed camera snapshot') as HTMLImageElement;
    expect(img.src).toContain('data:image/jpeg;base64,BBBB');
    expect(screen.queryByText(/Teacher \/ Lab Tech Override/i)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Re-check & Submit/i }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('requires visual confirmation checkbox before allowing staff override', async () => {
    localStorage.setItem('printweb_lang', 'en');
    const user = userEvent.setup();
    const onRetry = vi.fn().mockResolvedValue(undefined);
    const onOverride = vi.fn().mockResolvedValue(undefined);
    const onClose = vi.fn();

    render(
      <I18nProvider>
        <BedCheckBlockedModal
          detail={{ ...BASE_DETAIL, can_override: true }}
          onClose={onClose}
          onRetry={onRetry}
          onOverride={onOverride}
        />
      </I18nProvider>
    );

    const overrideBtn = screen.getByRole('button', { name: /Confirm Clear & Start Print/i });
    expect(overrideBtn).toBeDisabled();

    await user.click(screen.getByRole('checkbox'));
    expect(overrideBtn).toBeEnabled();

    await user.click(overrideBtn);
    expect(onOverride).toHaveBeenCalledTimes(1);
  });
});
