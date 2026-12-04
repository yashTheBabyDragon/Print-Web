import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../../api/client';
import { I18nProvider } from '../../../i18n';
import type {
  SlicerEnrollmentToken,
  SlicerNode,
  SystemSettings,
} from '../../../types/api';
import { AdminRemoteSlicersPanel } from '../AdminRemoteSlicersPanel';
import { AdminSettingsTab } from '../AdminSettingsTab';

const BASE_SETTINGS: SystemSettings = {
  default_max_active_grams: 100,
  enforce_duration_limit: true,
  default_max_print_minutes: 360,
  allow_multiple_jobs_within_budget: true,
  max_upload_mb: 50,
  fdm_monster_mode: 'mock',
  fdm_monster_url: 'http://fdm-monster:4000',
  fdm_monster_api_key: '',
  slicer_mode: 'orcaslicer',
  orca_cli_path: 'orca-slicer',
  remote_slicing_mode: 'local',
  filament_api_enabled: false,
  filament_api_url: 'http://filament-api:8000',
};

const SAMPLE_NODE: SlicerNode = {
  id: 1,
  name: 'slicer-node-1',
  base_url: 'http://10.0.1.25:8090',
  api_token_masked: 'pwsn_••••abcd',
  has_api_token: true,
  is_enabled: true,
  max_concurrency: 4,
  priority: 100,
  status: 'online',
  orca_version: 'OrcaSlicer-2.2.0',
  node_version: '1.0.0',
  active_slices: 1,
  last_seen_at: '2026-12-04T16:00:00Z',
  last_error: null,
  created_at: '2026-12-04T15:00:00Z',
  updated_at: '2026-12-04T16:00:00Z',
};

const SAMPLE_TOKEN: SlicerEnrollmentToken = {
  id: 10,
  label: 'k8s-pool-a',
  token_prefix: 'pwse_abc123',
  max_uses: 5,
  uses_count: 1,
  expires_at: '2026-12-05T16:00:00Z',
  revoked_at: null,
  is_active: true,
  created_at: '2026-12-04T16:00:00Z',
};

describe('AdminRemoteSlicersPanel', () => {
  beforeEach(() => {
    localStorage.setItem('printweb_lang', 'en');
    vi.restoreAllMocks();
  });

  it('renders nodes and enrollment tokens and is accessible from AdminSettingsTab', async () => {
    const user = userEvent.setup();
    vi.spyOn(api, 'adminGetUpdateStatus').mockResolvedValue({
      current_version: '1.0.0',
      latest_version: '1.0.0',
      update_available: false,
      release_url: 'https://github.com/yashTheBabyDragon/Print-Web/releases/tag/v1.0.0',
      checked_at: '2026-12-04T00:00:00Z',
      repo: 'yashTheBabyDragon/Print-Web',
      error: null,
    });
    vi.spyOn(api, 'adminGetSlicerNodes').mockResolvedValue([SAMPLE_NODE]);
    vi.spyOn(api, 'adminGetSlicerEnrollmentTokens').mockResolvedValue([SAMPLE_TOKEN]);

    render(
      <I18nProvider>
        <AdminSettingsTab
          settings={BASE_SETTINGS}
          onReload={vi.fn().mockResolvedValue(undefined)}
          onError={vi.fn()}
        />
      </I18nProvider>
    );

    await user.click(screen.getByRole('tab', { name: /Remote Slicers/i }));

    expect(await screen.findByText('slicer-node-1')).toBeInTheDocument();
    expect(screen.getByText('http://10.0.1.25:8090')).toBeInTheDocument();
    expect(screen.getByText('OrcaSlicer-2.2.0')).toBeInTheDocument();
    expect(screen.getByText('1 / 4')).toBeInTheDocument();
    expect(screen.getByText('k8s-pool-a')).toBeInTheDocument();
    expect(screen.getByText('pwse_abc123')).toBeInTheDocument();
    expect(screen.getByText('1 / 5')).toBeInTheDocument();
  });

  it('changes and saves routing mode', async () => {
    const user = userEvent.setup();
    vi.spyOn(api, 'adminGetSlicerNodes').mockResolvedValue([]);
    vi.spyOn(api, 'adminGetSlicerEnrollmentTokens').mockResolvedValue([]);
    const updateSpy = vi.spyOn(api, 'adminUpdateSettings').mockResolvedValue({
      ...BASE_SETTINGS,
      remote_slicing_mode: 'remote_preferred',
    });
    const onReload = vi.fn().mockResolvedValue(undefined);

    render(
      <I18nProvider>
        <AdminRemoteSlicersPanel
          settings={BASE_SETTINGS}
          onReload={onReload}
          onError={vi.fn()}
        />
      </I18nProvider>
    );

    await screen.findByText(/No remote slicer nodes registered yet/i);

    await user.click(screen.getByRole('radio', { name: /Remote preferred/i }));
    await user.click(screen.getByRole('button', { name: /Save routing mode/i }));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith({ remote_slicing_mode: 'remote_preferred' });
    });
    expect(onReload).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('Saved')).toBeInTheDocument();
  });

  it('adds a node and displays one-time token and docker run command', async () => {
    const user = userEvent.setup();
    vi.spyOn(api, 'adminGetSlicerNodes').mockResolvedValue([]);
    vi.spyOn(api, 'adminGetSlicerEnrollmentTokens').mockResolvedValue([]);
    const createdNode: SlicerNode = {
      ...SAMPLE_NODE,
      id: 2,
      name: 'lab-node-2',
      base_url: 'http://10.0.1.30:8090',
      status: 'unknown',
      orca_version: null,
      active_slices: 0,
    };
    const createSpy = vi.spyOn(api, 'adminCreateSlicerNode').mockResolvedValue({
      node: createdNode,
      api_token: 'pwsn_secret_token_xyz',
    });

    render(
      <I18nProvider>
        <AdminRemoteSlicersPanel
          settings={BASE_SETTINGS}
          onReload={vi.fn().mockResolvedValue(undefined)}
          onError={vi.fn()}
        />
      </I18nProvider>
    );

    await screen.findByText(/No remote slicer nodes registered yet/i);
    await user.click(screen.getByRole('button', { name: /Add Slicer Node/i }));

    await user.type(screen.getByLabelText(/Node name/i), 'lab-node-2');
    await user.type(screen.getByLabelText(/Base URL/i), 'http://10.0.1.30:8090');
    const concInput = screen.getByLabelText(/Max concurrency/i);
    await user.clear(concInput);
    await user.type(concInput, '4');

    await user.click(screen.getByRole('button', { name: /Create node/i }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith({
        name: 'lab-node-2',
        base_url: 'http://10.0.1.30:8090',
        api_token: undefined,
        max_concurrency: 4,
        priority: 100,
        is_enabled: true,
      });
    });

    expect(await screen.findByText('pwsn_secret_token_xyz')).toBeInTheDocument();
    expect(
      screen.getByText(
        /docker run -d --name lab-node-2 -p 8090:8090 -e SLICER_NODE_API_TOKEN=pwsn_secret_token_xyz ghcr\.io\/yashthebabydragon\/print-web-slicer-node:latest/i
      )
    ).toBeInTheDocument();
    expect(screen.getByText('lab-node-2')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Dismiss/i }));
    expect(screen.queryByText('pwsn_secret_token_xyz')).not.toBeInTheDocument();
  });

  it('tests a node, toggles enable/disable, rotates token, and deletes with confirmation', async () => {
    const user = userEvent.setup();
    vi.spyOn(api, 'adminGetSlicerNodes').mockResolvedValue([SAMPLE_NODE]);
    vi.spyOn(api, 'adminGetSlicerEnrollmentTokens').mockResolvedValue([]);

    const testSpy = vi.spyOn(api, 'adminTestSlicerNode').mockResolvedValue({
      ok: true,
      status: 'online',
      orca_ready: true,
      orca_version: 'OrcaSlicer-2.2.0',
      node_version: '1.0.0',
      active_slices: 1,
      max_concurrency: 4,
      latency_ms: 14.6,
      detail: 'Node reachable and OrcaSlicer ready',
    });
    const updateSpy = vi.spyOn(api, 'adminUpdateSlicerNode').mockResolvedValue({
      ...SAMPLE_NODE,
      is_enabled: false,
    });
    const rotateSpy = vi.spyOn(api, 'adminRotateSlicerNodeToken').mockResolvedValue({
      node: { ...SAMPLE_NODE, is_enabled: false, api_token_masked: 'pwsn_••••zzzz' },
      api_token: 'pwsn_rotated_999',
    });
    const deleteSpy = vi.spyOn(api, 'adminDeleteSlicerNode').mockResolvedValue(undefined);

    render(
      <I18nProvider>
        <AdminRemoteSlicersPanel
          settings={BASE_SETTINGS}
          onReload={vi.fn().mockResolvedValue(undefined)}
          onError={vi.fn()}
        />
      </I18nProvider>
    );

    await screen.findByText('slicer-node-1');

    // Test node
    await user.click(screen.getByRole('button', { name: /^Test$/i }));
    await waitFor(() => expect(testSpy).toHaveBeenCalledWith(1));
    expect(await screen.findByText(/Healthy/i)).toBeInTheDocument();
    expect(screen.getByText(/15 ms/i)).toBeInTheDocument();
    expect(screen.getByText(/Node reachable and OrcaSlicer ready/i)).toBeInTheDocument();

    // Disable node
    await user.click(screen.getByRole('button', { name: /^Disable$/i }));
    await waitFor(() => expect(updateSpy).toHaveBeenCalledWith(1, { is_enabled: false }));
    expect(await screen.findByText('Disabled')).toBeInTheDocument();

    // Rotate token
    await user.click(screen.getByRole('button', { name: /Rotate token/i }));
    await waitFor(() => expect(rotateSpy).toHaveBeenCalledWith(1));
    expect(await screen.findByText('pwsn_rotated_999')).toBeInTheDocument();

    // Delete with confirmation
    await user.click(screen.getByRole('button', { name: /^Delete$/i }));
    expect(screen.getByText(/Remove this slicer node\?/i)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Confirm delete/i }));
    await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith(1));
    await waitFor(() => {
      expect(screen.queryByText('slicer-node-1')).not.toBeInTheDocument();
    });
  });

  it('creates and revokes an enrollment token', async () => {
    const user = userEvent.setup();
    const getTokensSpy = vi
      .spyOn(api, 'adminGetSlicerEnrollmentTokens')
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([
        {
          ...SAMPLE_TOKEN,
          id: 22,
          label: 'k8s-cluster-west',
          revoked_at: '2026-12-04T17:00:00Z',
          is_active: false,
        },
      ]);
    vi.spyOn(api, 'adminGetSlicerNodes').mockResolvedValue([]);

    const createTokenSpy = vi.spyOn(api, 'adminCreateSlicerEnrollmentToken').mockResolvedValue({
      token: {
        ...SAMPLE_TOKEN,
        id: 22,
        label: 'k8s-cluster-west',
        token_prefix: 'pwse_west',
        uses_count: 0,
      },
      raw_token: 'pwse_raw_enrollment_secret_123',
    });
    const revokeSpy = vi
      .spyOn(api, 'adminDeleteSlicerEnrollmentToken')
      .mockResolvedValue(undefined);

    render(
      <I18nProvider>
        <AdminRemoteSlicersPanel
          settings={BASE_SETTINGS}
          onReload={vi.fn().mockResolvedValue(undefined)}
          onError={vi.fn()}
        />
      </I18nProvider>
    );

    await screen.findByText(/No enrollment tokens created yet/i);

    await user.type(screen.getByLabelText(/Token label/i), 'k8s-cluster-west');
    await user.type(screen.getByLabelText(/Max uses/i), '5');
    await user.click(screen.getByRole('button', { name: /Create enrollment token/i }));

    await waitFor(() => {
      expect(createTokenSpy).toHaveBeenCalledWith({
        label: 'k8s-cluster-west',
        max_uses: 5,
        expires_in_hours: 24,
      });
    });

    expect(await screen.findByText('pwse_raw_enrollment_secret_123')).toBeInTheDocument();
    const envBlock = screen.getByText(/SLICER_NODE_ENROLLMENT_TOKEN=pwse_raw_enrollment_secret_123/);
    expect(envBlock).toBeInTheDocument();
    expect(envBlock.textContent).toContain('PRINT_WEB_SERVER_URL=');
    expect(envBlock.textContent).toContain('SLICER_NODE_ADVERTISE_URL=');

    // Revoke token
    const tokenRow = screen.getByText('k8s-cluster-west').closest('div.justify-between')!;
    const revokeBtn = within(tokenRow as HTMLElement).getByRole('button', { name: /^Revoke$/i });
    await user.click(revokeBtn);

    await waitFor(() => expect(revokeSpy).toHaveBeenCalledWith(22));
    await waitFor(() => expect(getTokensSpy).toHaveBeenCalledTimes(2));
    expect(await screen.findByText('Revoked')).toBeInTheDocument();
  });
});
