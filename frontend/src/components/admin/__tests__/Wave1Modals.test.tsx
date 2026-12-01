import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../../api/client';
import { AuthProvider } from '../../../context/AuthContext';
import { ThemeProvider } from '../../../context/ThemeContext';
import { I18nProvider, useI18n } from '../../../i18n';
import { SetupWizardPage } from '../../../pages/SetupWizardPage';
import type {
  OrcaCatalogVendorDetail,
  OrcaCatalogVendorSummary,
  OrcaProfile,
} from '../../../types/api';
import { AddPrinterModal } from '../AddPrinterModal';
import { OrcaFilamentCatalogModal } from '../OrcaFilamentCatalogModal';

const VENDORS: OrcaCatalogVendorSummary[] = [
  {
    id: 'OrcaFilamentLibrary',
    name: 'Orca Filament Library',
    version: '1.0',
    model_count: 0,
    machine_count: 0,
    process_count: 0,
    filament_count: 2,
    is_library: true,
  },
  {
    id: 'Prusa',
    name: 'Prusa Research',
    version: '1.0',
    model_count: 1,
    machine_count: 1,
    process_count: 1,
    filament_count: 1,
    is_library: false,
  },
  {
    id: 'BBL',
    name: 'Bambu Lab',
    version: '1.0',
    model_count: 1,
    machine_count: 1,
    process_count: 1,
    filament_count: 1,
    is_library: false,
  },
];

function makeDetail(vendorId: string, vendorName: string): OrcaCatalogVendorDetail {
  return {
    id: vendorId,
    name: vendorName,
    version: '1.0',
    is_library: false,
    models: [
      {
        id: `${vendorId}-model`,
        name: `${vendorName} Model`,
        family: vendorId,
        manufacturer: vendorName,
        nozzles: ['0.4'],
        default_materials: ['PLA'],
        cover_url: null,
        bed_x_mm: 250,
        bed_y_mm: 210,
        bed_z_mm: 220,
        mmu_slots_count: 1,
        printer_type: 'prusalink',
        machine_presets: [`${vendorName} 0.4 nozzle`],
      },
    ],
    machine_presets: [
      {
        name: `${vendorName} 0.4 nozzle`,
        vendor: vendorId,
        printer_model: `${vendorId}-model`,
        nozzle_diameter: '0.4',
        bed_x_mm: 250,
        bed_y_mm: 210,
        bed_z_mm: 220,
        mmu_slots_count: 1,
        printer_type: 'prusalink',
        default_print_profile: `0.20mm @${vendorId}`,
      },
    ],
    process_presets: [
      {
        name: `0.20mm @${vendorId}`,
        vendor: vendorId,
        layer_height: '0.20',
        compatible_printers: [`${vendorName} 0.4 nozzle`],
      },
    ],
    filaments: [
      {
        preset_name: `${vendorId} PLA @0.4`,
        name: `${vendorId} PLA`,
        vendor: vendorId,
        material: 'PLA',
        color_hex: '#00A7D9',
        density_g_cm3: 1.24,
        compatible_printers: [`${vendorName} 0.4 nozzle`],
      },
      {
        preset_name: `${vendorId} Universal PETG`,
        name: `${vendorId} Universal PETG`,
        vendor: vendorId,
        material: 'PETG',
        color_hex: '#F97316',
        density_g_cm3: 1.27,
        compatible_printers: [],
      },
    ],
  };
}

function LangToggleButton() {
  const { lang, toggleLang } = useI18n();
  return (
    <button type="button" onClick={toggleLang} data-testid="toggle-lang">
      {lang}
    </button>
  );
}

describe('Wave 1 Modal & SetupWizard regressions', () => {
  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem('printweb_lang', 'en');
    vi.restoreAllMocks();
  });

  it('AddPrinterModal fetches /vendors only once on open and preserves inputs across profile refreshes', async () => {
    const user = userEvent.setup();
    const getVendorsSpy = vi.spyOn(api, 'adminGetOrcaCatalogVendors').mockResolvedValue(VENDORS);
    const getDetailSpy = vi
      .spyOn(api, 'adminGetOrcaCatalogVendorDetail')
      .mockImplementation(async (vendor) =>
        makeDetail(vendor, vendor === 'BBL' ? 'Bambu Lab' : 'Prusa Research')
      );

    const initialProfiles: OrcaProfile[] = [
      { id: 1, name: 'Machine A', kind: 'machine', filename: 'a.json' },
    ];

    const { rerender } = render(
      <I18nProvider>
        <AddPrinterModal
          open
          targetPrinter={null}
          profiles={initialProfiles}
          filaments={[]}
          remoteFdmPrinters={[]}
          onClose={vi.fn()}
          onCompleted={vi.fn().mockResolvedValue(undefined)}
          onError={vi.fn()}
        />
      </I18nProvider>
    );

    await waitFor(() => {
      expect(getVendorsSpy).toHaveBeenCalledTimes(1);
      expect(getDetailSpy).toHaveBeenCalledWith('Prusa');
    });

    // Click second vendor; /vendors must NOT be re-fetched
    await user.click(await screen.findByRole('button', { name: /Bambu Lab/i }));
    await waitFor(() => {
      expect(getDetailSpy).toHaveBeenCalledWith('BBL');
    });
    expect(getVendorsSpy).toHaveBeenCalledTimes(1);

    // Switch to manual mode, type a custom printer name, then refresh profiles prop
    await user.click(screen.getByRole('button', { name: /Manual \/ JSON Files/i }));
    const nameInput = screen.getByPlaceholderText(/Prusa MK4S Lab #1/i) as HTMLInputElement;
    await user.clear(nameInput);
    await user.type(nameInput, 'Custom Lab Printer');
    expect(nameInput.value).toBe('Custom Lab Printer');

    rerender(
      <I18nProvider>
        <AddPrinterModal
          open
          targetPrinter={null}
          profiles={[
            ...initialProfiles,
            { id: 2, name: 'Machine B', kind: 'machine', filename: 'b.json' },
          ]}
          filaments={[]}
          remoteFdmPrinters={[]}
          onClose={vi.fn()}
          onCompleted={vi.fn().mockResolvedValue(undefined)}
          onError={vi.fn()}
        />
      </I18nProvider>
    );

    expect(screen.getByRole('button', { name: /Manual \/ JSON Files/i })).toBeInTheDocument();
    expect((screen.getByPlaceholderText(/Prusa MK4S Lab #1/i) as HTMLInputElement).value).toBe(
      'Custom Lab Printer'
    );
  });

  it('OrcaFilamentCatalogModal fetches /vendors once and keeps selections + avoids refetch on language toggle', async () => {
    const user = userEvent.setup();
    const getVendorsSpy = vi.spyOn(api, 'adminGetOrcaCatalogVendors').mockResolvedValue(VENDORS);
    const getDetailSpy = vi
      .spyOn(api, 'adminGetOrcaCatalogVendorDetail')
      .mockImplementation(async (vendor) =>
        makeDetail(vendor, vendor === 'BBL' ? 'Bambu Lab' : 'Prusa Research')
      );

    render(
      <I18nProvider>
        <LangToggleButton />
        <OrcaFilamentCatalogModal
          open
          onClose={vi.fn()}
          onCompleted={vi.fn().mockResolvedValue(undefined)}
          onError={vi.fn()}
        />
      </I18nProvider>
    );

    await waitFor(() => {
      expect(getVendorsSpy).toHaveBeenCalledTimes(1);
      expect(getDetailSpy).toHaveBeenCalledTimes(1);
      expect(getDetailSpy).toHaveBeenCalledWith('OrcaFilamentLibrary');
    });

    // Switch vendor; /vendors must stay at 1 call, detail advances to 2 calls
    const vendorSelect = screen.getByRole('combobox');
    await user.selectOptions(vendorSelect, 'BBL');
    await waitFor(() => {
      expect(getDetailSpy).toHaveBeenCalledTimes(2);
      expect(getDetailSpy).toHaveBeenCalledWith('BBL');
    });
    expect(getVendorsSpy).toHaveBeenCalledTimes(1);

    // Select a filament preset
    const filamentCheckbox = await screen.findByRole('checkbox', { name: /BBL PLA/i });
    await user.click(filamentCheckbox);
    expect(filamentCheckbox).toBeChecked();

    // Toggle FR / EN: must NOT re-fetch vendors/detail and must keep checkbox checked
    await user.click(screen.getByTestId('toggle-lang'));
    expect(screen.getByTestId('toggle-lang')).toHaveTextContent('fr');
    expect(getVendorsSpy).toHaveBeenCalledTimes(1);
    expect(getDetailSpy).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('checkbox', { name: /BBL PLA/i })).toBeChecked();
  });

  it('SetupWizardPage does not re-probe OrcaSlicer or wipe inputs when toggling FR/EN', async () => {
    const user = userEvent.setup();
    const statusSpy = vi.spyOn(api, 'getSetupStatus').mockResolvedValue({
      needs_setup: true,
      has_admin: false,
      token_valid: true,
      setup_completed: false,
      dev_mode: true,
      institution: '3D Print Lab',
      suggested_orca_path: '/usr/bin/orca-slicer',
      current_settings: {},
    });
    const orcaSpy = vi.spyOn(api, 'testSetupOrcaSlicer').mockResolvedValue({
      ok: true,
      path: '/usr/bin/orca-slicer',
      version: '2.2.0',
      detail: 'OK',
    });

    render(
      <ThemeProvider>
        <I18nProvider>
          <SetupWizardPage onCompleted={vi.fn()} onExitSetup={vi.fn()} />
        </I18nProvider>
      </ThemeProvider>
    );

    await waitFor(() => {
      expect(statusSpy).toHaveBeenCalledTimes(1);
      expect(orcaSpy).toHaveBeenCalledTimes(1);
    });

    const orcaInput = (await screen.findByDisplayValue('/usr/bin/orca-slicer')) as HTMLInputElement;
    await user.clear(orcaInput);
    await user.type(orcaInput, '/custom/orca');
    expect(orcaInput.value).toBe('/custom/orca');

    // Toggle language from EN -> FR
    await user.click(screen.getByRole('button', { name: /^FR$/i }));
    expect(screen.getByRole('button', { name: /^EN$/i })).toBeInTheDocument();

    expect(statusSpy).toHaveBeenCalledTimes(1);
    expect(orcaSpy).toHaveBeenCalledTimes(1);
    expect((screen.getByDisplayValue('/custom/orca') as HTMLInputElement).value).toBe(
      '/custom/orca'
    );
  });

  it('AuthProvider calls getAuthMode and getMe in parallel when a token is stored', async () => {
    localStorage.setItem('printweb_token', 'existing-token');
    let resolveMode!: (val: {
      dev_mode: boolean;
      slicer_mode: 'mock' | 'orcaslicer';
      fdm_mode: 'mock' | 'live';
      institution: string;
    }) => void;
    const modePromise = new Promise<{
      dev_mode: boolean;
      slicer_mode: 'mock' | 'orcaslicer';
      fdm_mode: 'mock' | 'live';
      institution: string;
    }>((res) => {
      resolveMode = res;
    });

    const modeSpy = vi.spyOn(api, 'getAuthMode').mockReturnValue(modePromise);
    const meSpy = vi.spyOn(api, 'getMe').mockResolvedValue({
      id: 1,
      da: '1234567',
      name: 'Test User',
      role: 'student',
      is_active: true,
      effective_max_active_grams: 100,
      active_grams_used: 0,
      available_grams: 100,
      enforce_duration_limit: true,
      effective_max_print_minutes: 360,
    });

    render(
      <AuthProvider>
        <div>child</div>
      </AuthProvider>
    );

    // getMe must be invoked immediately without waiting for getAuthMode to settle
    await waitFor(() => {
      expect(modeSpy).toHaveBeenCalledTimes(1);
      expect(meSpy).toHaveBeenCalledTimes(1);
    });

    resolveMode({
      dev_mode: true,
      slicer_mode: 'mock',
      fdm_mode: 'mock',
      institution: '3D Print Lab',
    });

    await waitFor(() => {
      expect(screen.getByText('child')).toBeInTheDocument();
    });
  });
});
