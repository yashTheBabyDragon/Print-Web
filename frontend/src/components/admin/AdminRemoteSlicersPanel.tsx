import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Check,
  CheckCircle2,
  Copy,
  KeyRound,
  Loader2,
  Plug,
  Plus,
  Power,
  RefreshCw,
  RotateCw,
  Save,
  Server,
  ShieldAlert,
  Trash2,
  X,
  XCircle,
} from 'lucide-react';
import { api } from '../../api/client';
import { useI18n } from '../../i18n';
import type {
  RemoteSlicingMode,
  SlicerEnrollmentToken,
  SlicerNode,
  SlicerNodeStatus,
  SlicerNodeTestResult,
  SystemSettings,
} from '../../types/api';
import { translateApiError } from '../../utils/errors';

interface AdminRemoteSlicersPanelProps {
  settings: SystemSettings | null;
  onReload: () => Promise<void>;
  onError: (msg: string) => void;
}

interface NodeSecretBanner {
  nodeName: string;
  apiToken: string;
}

interface EnrollmentSecretBanner {
  label: string;
  rawToken: string;
}

const SLICER_NODE_IMAGE = 'ghcr.io/yashthebabydragon/print-web-slicer-node:latest';

function sanitizeContainerName(name: string): string {
  const cleaned = name.trim().replace(/[^a-zA-Z0-9_.-]/g, '-');
  return cleaned || 'slicer-node';
}

function buildDockerRunCommand(nodeName: string, apiToken: string): string {
  return `docker run -d --name ${sanitizeContainerName(nodeName)} -p 8090:8090 -e SLICER_NODE_API_TOKEN=${apiToken} ${SLICER_NODE_IMAGE}`;
}

function buildEnrollmentEnvSnippet(rawToken: string): string {
  const origin =
    typeof window !== 'undefined' && window.location?.origin
      ? window.location.origin
      : 'https://print-web.example.edu';
  return [
    `PRINT_WEB_SERVER_URL=${origin}`,
    `SLICER_NODE_ENROLLMENT_TOKEN=${rawToken}`,
    `SLICER_NODE_ADVERTISE_URL=http://<node-host-or-service>:8090`,
  ].join('\n');
}

function statusBadgeClass(status: SlicerNodeStatus): string {
  switch (status) {
    case 'online':
      return 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400';
    case 'degraded':
      return 'bg-amber-500/15 text-amber-700 dark:text-amber-400';
    case 'offline':
      return 'bg-rose-500/15 text-rose-700 dark:text-rose-400';
    default:
      return 'bg-black/[0.06] text-[#5B616E] dark:bg-white/[0.08] dark:text-[#9399A6]';
  }
}

export function AdminRemoteSlicersPanel({
  settings,
  onReload,
  onError,
}: AdminRemoteSlicersPanelProps) {
  const { t } = useI18n();
  const rs = t.admin.settings.remoteSlicers;

  // Routing mode state
  const [routingMode, setRoutingMode] = useState<RemoteSlicingMode>(
    settings?.remote_slicing_mode ?? 'local'
  );
  const [savingRouting, setSavingRouting] = useState(false);
  const [savedRoutingToast, setSavedRoutingToast] = useState(false);

  // Nodes state
  const [nodes, setNodes] = useState<SlicerNode[]>([]);
  const [loadingNodes, setLoadingNodes] = useState(true);
  const [showAddNode, setShowAddNode] = useState(false);
  const [newName, setNewName] = useState('');
  const [newUrl, setNewUrl] = useState('');
  const [newToken, setNewToken] = useState('');
  const [newConcurrency, setNewConcurrency] = useState('2');
  const [newPriority, setNewPriority] = useState('100');
  const [creatingNode, setCreatingNode] = useState(false);
  const [nodeSecret, setNodeSecret] = useState<NodeSecretBanner | null>(null);
  const [testingNodeId, setTestingNodeId] = useState<number | null>(null);
  const [nodeTests, setNodeTests] = useState<Record<number, SlicerNodeTestResult>>({});
  const [togglingNodeId, setTogglingNodeId] = useState<number | null>(null);
  const [rotatingNodeId, setRotatingNodeId] = useState<number | null>(null);
  const [confirmDeleteNodeId, setConfirmDeleteNodeId] = useState<number | null>(null);
  const [deletingNodeId, setDeletingNodeId] = useState<number | null>(null);

  // Enrollment tokens state
  const [tokens, setTokens] = useState<SlicerEnrollmentToken[]>([]);
  const [loadingTokens, setLoadingTokens] = useState(true);
  const [enrollLabel, setEnrollLabel] = useState('');
  const [enrollMaxUses, setEnrollMaxUses] = useState('');
  const [enrollExpiresHours, setEnrollExpiresHours] = useState('24');
  const [creatingToken, setCreatingToken] = useState(false);
  const [enrollSecret, setEnrollSecret] = useState<EnrollmentSecretBanner | null>(null);
  const [revokingTokenId, setRevokingTokenId] = useState<number | null>(null);

  // Shared clipboard feedback
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    setRoutingMode(settings?.remote_slicing_mode ?? 'local');
  }, [settings?.remote_slicing_mode]);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const copyText = useCallback(async (key: string, value: string) => {
    try {
      if (!navigator.clipboard?.writeText) return;
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => setCopiedKey(null), 2000);
    } catch {
      // Clipboard unavailable in non-secure contexts
    }
  }, []);

  const loadNodes = useCallback(async () => {
    setLoadingNodes(true);
    try {
      const list = await api.adminGetSlicerNodes();
      setNodes(list);
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setLoadingNodes(false);
    }
  }, [onError, t]);

  const loadTokens = useCallback(async () => {
    setLoadingTokens(true);
    try {
      const list = await api.adminGetSlicerEnrollmentTokens();
      setTokens(list);
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setLoadingTokens(false);
    }
  }, [onError, t]);

  useEffect(() => {
    void loadNodes();
    void loadTokens();
  }, [loadNodes, loadTokens]);

  const handleSaveRouting = async (e: React.FormEvent) => {
    e.preventDefault();
    setSavingRouting(true);
    setSavedRoutingToast(false);
    try {
      await api.adminUpdateSettings({ remote_slicing_mode: routingMode });
      await onReload();
      setSavedRoutingToast(true);
      window.setTimeout(() => setSavedRoutingToast(false), 3000);
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setSavingRouting(false);
    }
  };

  const handleCreateNode = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newName.trim() || !newUrl.trim()) return;
    setCreatingNode(true);
    try {
      const res = await api.adminCreateSlicerNode({
        name: newName.trim(),
        base_url: newUrl.trim(),
        api_token: newToken.trim() || undefined,
        max_concurrency: Math.max(1, Math.min(16, Number(newConcurrency) || 2)),
        priority: Math.max(1, Math.min(10000, Number(newPriority) || 100)),
        is_enabled: true,
      });
      setNodes((prev) => [...prev, res.node]);
      setNodeSecret({ nodeName: res.node.name, apiToken: res.api_token });
      setNewName('');
      setNewUrl('');
      setNewToken('');
      setNewConcurrency('2');
      setNewPriority('100');
      setShowAddNode(false);
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setCreatingNode(false);
    }
  };

  const handleToggleEnabled = async (node: SlicerNode) => {
    setTogglingNodeId(node.id);
    try {
      const updated = await api.adminUpdateSlicerNode(node.id, {
        is_enabled: !node.is_enabled,
      });
      setNodes((prev) => prev.map((n) => (n.id === node.id ? updated : n)));
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setTogglingNodeId(null);
    }
  };

  const handleTestNode = async (nodeId: number) => {
    setTestingNodeId(nodeId);
    try {
      const result = await api.adminTestSlicerNode(nodeId);
      setNodeTests((prev) => ({ ...prev, [nodeId]: result }));
    } catch (err) {
      setNodeTests((prev) => ({
        ...prev,
        [nodeId]: {
          ok: false,
          status: 'offline',
          orca_ready: false,
          active_slices: 0,
          max_concurrency: 0,
          detail: translateApiError(err, t),
        },
      }));
    } finally {
      setTestingNodeId(null);
    }
  };

  const handleRotateToken = async (nodeId: number) => {
    setRotatingNodeId(nodeId);
    try {
      const res = await api.adminRotateSlicerNodeToken(nodeId);
      setNodes((prev) => prev.map((n) => (n.id === nodeId ? res.node : n)));
      setNodeSecret({ nodeName: res.node.name, apiToken: res.api_token });
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setRotatingNodeId(null);
    }
  };

  const handleDeleteNode = async (nodeId: number) => {
    setDeletingNodeId(nodeId);
    try {
      await api.adminDeleteSlicerNode(nodeId);
      setNodes((prev) => prev.filter((n) => n.id !== nodeId));
      setConfirmDeleteNodeId(null);
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setDeletingNodeId(null);
    }
  };

  const handleCreateEnrollmentToken = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!enrollLabel.trim()) return;
    setCreatingToken(true);
    try {
      const maxUsesNum = enrollMaxUses.trim() ? Number(enrollMaxUses) : null;
      const expiresNum = enrollExpiresHours.trim() ? Number(enrollExpiresHours) : null;
      const res = await api.adminCreateSlicerEnrollmentToken({
        label: enrollLabel.trim(),
        max_uses: maxUsesNum && maxUsesNum > 0 ? maxUsesNum : null,
        expires_in_hours: expiresNum && expiresNum > 0 ? expiresNum : null,
      });
      setTokens((prev) => [res.token, ...prev]);
      setEnrollSecret({ label: res.token.label, rawToken: res.raw_token });
      setEnrollLabel('');
      setEnrollMaxUses('');
      setEnrollExpiresHours('24');
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setCreatingToken(false);
    }
  };

  const handleRevokeToken = async (tokenId: number) => {
    setRevokingTokenId(tokenId);
    try {
      await api.adminDeleteSlicerEnrollmentToken(tokenId);
      await loadTokens();
    } catch (err) {
      onError(translateApiError(err, t));
    } finally {
      setRevokingTokenId(null);
    }
  };

  const routingOptions: Array<{
    value: RemoteSlicingMode;
    label: string;
    desc: string;
  }> = [
    { value: 'local', label: rs.modes.local, desc: rs.modes.localDesc },
    {
      value: 'remote_preferred',
      label: rs.modes.remote_preferred,
      desc: rs.modes.remote_preferredDesc,
    },
    { value: 'remote_only', label: rs.modes.remote_only, desc: rs.modes.remote_onlyDesc },
  ];

  return (
    <div className="space-y-6">
      {/* a. Routing Mode Card */}
      <form onSubmit={handleSaveRouting} className="studio-surface space-y-4 p-5">
        <div>
          <h2 className="text-base font-semibold text-[#111318] dark:text-[#F4F5F7]">
            {rs.routingTitle}
          </h2>
          <p className="mt-1 text-xs text-[#5B616E] dark:text-[#9399A6]">{rs.routingDesc}</p>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          {routingOptions.map((opt) => {
            const selected = routingMode === opt.value;
            return (
              <label
                key={opt.value}
                className={`flex cursor-pointer items-start gap-2.5 rounded-xl border p-3.5 text-left transition-colors ${
                  selected
                    ? 'border-[#00A7D9] bg-[#00A7D9]/8 dark:bg-[#00A7D9]/12'
                    : 'border-black/[0.08] bg-white hover:bg-[#F6F7F9] dark:border-white/[0.09] dark:bg-[#0D0E11] dark:hover:bg-[#1D2027]'
                }`}
              >
                <input
                  type="radio"
                  name="remote_slicing_mode"
                  value={opt.value}
                  checked={selected}
                  onChange={() => setRoutingMode(opt.value)}
                  className="mt-0.5 h-4 w-4 shrink-0"
                />
                <div className="min-w-0">
                  <div className="text-xs font-semibold text-[#111318] dark:text-[#F4F5F7]">
                    {opt.label}
                  </div>
                  <div className="mt-0.5 text-[11px] leading-relaxed text-[#5B616E] dark:text-[#9399A6]">
                    {opt.desc}
                  </div>
                </div>
              </label>
            );
          })}
        </div>

        <div className="flex items-center justify-end gap-3">
          {savedRoutingToast && (
            <span className="inline-flex items-center gap-1.5 text-sm font-medium text-emerald-700 dark:text-emerald-400">
              <Check className="h-4 w-4" />
              {t.common.saved}
            </span>
          )}
          <button type="submit" disabled={savingRouting} className="btn-primary px-4 py-2 text-xs">
            {savingRouting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Save className="h-3.5 w-3.5" />
            )}
            {savingRouting ? t.common.saving : rs.saveRouting}
          </button>
        </div>
      </form>

      {/* b. Remote Slicer Nodes Card */}
      <div className="studio-surface space-y-4 p-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-[#111318] dark:text-[#F4F5F7]">
              {rs.nodesTitle}
            </h2>
            <p className="mt-1 text-xs text-[#5B616E] dark:text-[#9399A6]">{rs.nodesDesc}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={loadingNodes}
              onClick={() => void loadNodes()}
              className="btn-secondary px-3 py-1.5 text-xs"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loadingNodes ? 'animate-spin' : ''}`} />
              {rs.refreshNodes}
            </button>
            <button
              type="button"
              onClick={() => setShowAddNode((prev) => !prev)}
              className="btn-primary px-3 py-1.5 text-xs"
            >
              {showAddNode ? <X className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
              {showAddNode ? rs.hideAddNodeBtn : rs.addNodeBtn}
            </button>
          </div>
        </div>

        {/* One-time Node Secret Banner */}
        {nodeSecret && (
          <div className="space-y-3 rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2 font-semibold text-amber-900 dark:text-amber-200">
                <ShieldAlert className="h-4 w-4 shrink-0" />
                <span>
                  {rs.nodeSecretTitle} ({rs.nodeSecretNodeLabel}: {nodeSecret.nodeName})
                </span>
              </div>
              <button
                type="button"
                onClick={() => setNodeSecret(null)}
                className="btn-secondary px-2.5 py-1 text-[11px]"
              >
                {rs.dismiss}
              </button>
            </div>

            <div className="space-y-1">
              <div className="text-[11px] font-medium text-amber-900/80 dark:text-amber-200/80">
                {rs.nodeSecretTokenLabel}
              </div>
              <div className="studio-subtle flex items-center justify-between gap-2 px-3 py-2">
                <code className="overflow-x-auto font-mono text-xs text-[#111318] dark:text-[#F4F5F7]">
                  {nodeSecret.apiToken}
                </code>
                <button
                  type="button"
                  onClick={() => void copyText('node-token', nodeSecret.apiToken)}
                  className="btn-secondary shrink-0 px-2.5 py-1 text-[11px]"
                >
                  {copiedKey === 'node-token' ? (
                    <Check className="h-3.5 w-3.5 text-emerald-500" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                  {copiedKey === 'node-token' ? rs.copied : rs.copyToken}
                </button>
              </div>
            </div>

            <div className="space-y-1">
              <div className="text-[11px] font-medium text-amber-900/80 dark:text-amber-200/80">
                {rs.nodeSecretDockerLabel}
              </div>
              <div className="studio-subtle flex items-center justify-between gap-2 px-3 py-2">
                <code className="overflow-x-auto font-mono text-[11px] text-[#111318] dark:text-[#F4F5F7]">
                  {buildDockerRunCommand(nodeSecret.nodeName, nodeSecret.apiToken)}
                </code>
                <button
                  type="button"
                  onClick={() =>
                    void copyText(
                      'node-docker',
                      buildDockerRunCommand(nodeSecret.nodeName, nodeSecret.apiToken)
                    )
                  }
                  className="btn-secondary shrink-0 px-2.5 py-1 text-[11px]"
                >
                  {copiedKey === 'node-docker' ? (
                    <Check className="h-3.5 w-3.5 text-emerald-500" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                  {copiedKey === 'node-docker' ? rs.copied : rs.copySnippet}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Add Node Form */}
        {showAddNode && (
          <form
            onSubmit={handleCreateNode}
            className="studio-subtle grid grid-cols-1 gap-3 p-4 sm:grid-cols-2 lg:grid-cols-3"
          >
            <div>
              <label
                htmlFor="slicer-node-name"
                className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]"
              >
                {rs.nodeNameLabel}
              </label>
              <input
                id="slicer-node-name"
                type="text"
                required
                value={newName}
                placeholder={rs.nodeNamePlaceholder}
                onChange={(e) => setNewName(e.target.value)}
                className="studio-input text-xs"
              />
            </div>

            <div>
              <label
                htmlFor="slicer-node-url"
                className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]"
              >
                {rs.nodeUrlLabel}
              </label>
              <input
                id="slicer-node-url"
                type="text"
                required
                value={newUrl}
                placeholder={rs.nodeUrlPlaceholder}
                onChange={(e) => setNewUrl(e.target.value)}
                className="studio-input font-mono text-xs"
              />
            </div>

            <div>
              <label
                htmlFor="slicer-node-token"
                className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]"
              >
                {rs.nodeTokenLabel}
              </label>
              <input
                id="slicer-node-token"
                type="password"
                value={newToken}
                placeholder={rs.nodeTokenPlaceholder}
                onChange={(e) => setNewToken(e.target.value)}
                className="studio-input font-mono text-xs"
              />
            </div>

            <div>
              <label
                htmlFor="slicer-node-concurrency"
                className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]"
              >
                {rs.nodeConcurrencyLabel}
              </label>
              <input
                id="slicer-node-concurrency"
                type="number"
                min={1}
                max={16}
                value={newConcurrency}
                onChange={(e) => setNewConcurrency(e.target.value)}
                className="studio-input font-mono text-xs tabular-nums"
              />
            </div>

            <div>
              <label
                htmlFor="slicer-node-priority"
                className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]"
              >
                {rs.nodePriorityLabel}
              </label>
              <input
                id="slicer-node-priority"
                type="number"
                min={1}
                max={10000}
                value={newPriority}
                onChange={(e) => setNewPriority(e.target.value)}
                className="studio-input font-mono text-xs tabular-nums"
              />
            </div>

            <div className="flex items-end justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowAddNode(false)}
                className="btn-secondary px-3 py-2 text-xs"
              >
                {t.common.cancel}
              </button>
              <button type="submit" disabled={creatingNode} className="btn-primary px-4 py-2 text-xs">
                {creatingNode ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Plus className="h-3.5 w-3.5" />
                )}
                {creatingNode ? rs.creatingNode : rs.createNodeSubmit}
              </button>
            </div>
          </form>
        )}

        {/* Nodes List */}
        {loadingNodes && nodes.length === 0 ? (
          <div className="flex items-center gap-2 py-4 text-xs text-[#5B616E] dark:text-[#9399A6]">
            <Loader2 className="h-4 w-4 animate-spin text-[#00A7D9]" />
            {t.common.loading}
          </div>
        ) : nodes.length === 0 ? (
          <div className="studio-subtle px-4 py-6 text-center text-xs text-[#5B616E] dark:text-[#9399A6]">
            {rs.emptyNodes}
          </div>
        ) : (
          <div className="space-y-3">
            {nodes.map((node) => {
              const testRes = nodeTests[node.id];
              const isTesting = testingNodeId === node.id;
              const isToggling = togglingNodeId === node.id;
              const isRotating = rotatingNodeId === node.id;
              const isConfirmingDelete = confirmDeleteNodeId === node.id;
              const isDeleting = deletingNodeId === node.id;

              return (
                <div
                  key={node.id}
                  className="rounded-xl border border-black/[0.08] bg-[#FAFBFD] p-4 dark:border-white/[0.09] dark:bg-[#0D0E11]"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Server className="h-4 w-4 shrink-0 text-[#00A7D9]" />
                        <span className="font-semibold text-sm text-[#111318] dark:text-[#F4F5F7]">
                          {node.name}
                        </span>
                        <span
                          className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${statusBadgeClass(
                            node.status
                          )}`}
                        >
                          {rs.statusLabels[node.status]}
                        </span>
                        {!node.is_enabled && (
                          <span className="rounded-full bg-black/[0.08] px-2 py-0.5 text-[11px] font-medium text-[#5B616E] dark:bg-white/[0.1] dark:text-[#9399A6]">
                            {rs.disabledBadge}
                          </span>
                        )}
                      </div>

                      <div className="font-mono text-xs text-[#5B616E] dark:text-[#9399A6]">
                        {node.base_url}
                      </div>

                      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 pt-1 text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                        <span>
                          {rs.concurrencyLabel}:{' '}
                          <strong className="font-mono tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                            {node.active_slices} / {node.max_concurrency}
                          </strong>
                        </span>
                        <span>
                          {rs.priorityLabel}:{' '}
                          <strong className="font-mono tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                            {node.priority}
                          </strong>
                        </span>
                        {node.orca_version && (
                          <span>
                            {rs.orcaVersionLabel}:{' '}
                            <strong className="font-mono text-[#111318] dark:text-[#F4F5F7]">
                              {node.orca_version}
                            </strong>
                          </span>
                        )}
                        {node.node_version && (
                          <span>
                            {rs.nodeVersionLabel}:{' '}
                            <strong className="font-mono text-[#111318] dark:text-[#F4F5F7]">
                              v{node.node_version}
                            </strong>
                          </span>
                        )}
                        <span>
                          {rs.tokenMaskedLabel}:{' '}
                          <code className="font-mono text-[#111318] dark:text-[#F4F5F7]">
                            {node.api_token_masked || '—'}
                          </code>
                        </span>
                      </div>

                      {node.last_error && (
                        <div className="mt-1.5 rounded-lg bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-700 dark:text-rose-300">
                          {rs.lastErrorLabel}: {node.last_error}
                        </div>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5">
                      <button
                        type="button"
                        disabled={isToggling}
                        onClick={() => void handleToggleEnabled(node)}
                        className="btn-secondary px-2.5 py-1.5 text-xs"
                      >
                        {isToggling ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Power className="h-3.5 w-3.5" />
                        )}
                        {node.is_enabled ? rs.disableBtn : rs.enableBtn}
                      </button>

                      <button
                        type="button"
                        disabled={isTesting}
                        onClick={() => void handleTestNode(node.id)}
                        className="btn-secondary px-2.5 py-1.5 text-xs"
                      >
                        {isTesting ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Plug className="h-3.5 w-3.5" />
                        )}
                        {isTesting ? rs.testingNode : rs.testNodeBtn}
                      </button>

                      <button
                        type="button"
                        disabled={isRotating}
                        onClick={() => void handleRotateToken(node.id)}
                        className="btn-secondary px-2.5 py-1.5 text-xs"
                      >
                        {isRotating ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RotateCw className="h-3.5 w-3.5" />
                        )}
                        {isRotating ? rs.rotatingToken : rs.rotateTokenBtn}
                      </button>

                      {!isConfirmingDelete ? (
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteNodeId(node.id)}
                          className="btn-secondary px-2.5 py-1.5 text-xs text-rose-600 hover:text-rose-700 dark:text-rose-400"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                          {rs.deleteNodeBtn}
                        </button>
                      ) : (
                        <div className="flex items-center gap-1.5">
                          <span className="text-[11px] font-medium text-rose-700 dark:text-rose-300">
                            {rs.confirmDeletePrompt}
                          </span>
                          <button
                            type="button"
                            disabled={isDeleting}
                            onClick={() => setConfirmDeleteNodeId(null)}
                            className="btn-secondary px-2 py-1 text-xs"
                          >
                            {t.common.cancel}
                          </button>
                          <button
                            type="button"
                            disabled={isDeleting}
                            onClick={() => void handleDeleteNode(node.id)}
                            className="btn-danger px-2.5 py-1 text-xs"
                          >
                            {isDeleting && <Loader2 className="h-3 w-3 animate-spin" />}
                            {rs.confirmDeleteBtn}
                          </button>
                        </div>
                      )}
                    </div>
                  </div>

                  {testRes && (
                    <div
                      className={`mt-3 flex flex-wrap items-center gap-2 rounded-xl px-3 py-2 text-xs ${
                        testRes.ok
                          ? 'bg-emerald-500/12 text-emerald-800 dark:text-emerald-300'
                          : 'bg-rose-500/12 text-rose-800 dark:text-rose-300'
                      }`}
                    >
                      {testRes.ok ? (
                        <CheckCircle2 className="h-4 w-4 shrink-0" />
                      ) : (
                        <XCircle className="h-4 w-4 shrink-0" />
                      )}
                      <span className="font-medium">
                        {testRes.ok ? rs.testOkPrefix : rs.testFailPrefix}
                      </span>
                      {testRes.latency_ms != null && (
                        <span className="font-mono tabular-nums">
                          · {Math.round(testRes.latency_ms)} {rs.testLatencyUnit}
                        </span>
                      )}
                      {testRes.orca_version && (
                        <span className="font-mono">· Orca {testRes.orca_version}</span>
                      )}
                      <span>
                        · {testRes.orca_ready ? rs.orcaReadyLabel : rs.orcaNotReadyLabel}
                      </span>
                      {testRes.detail && <span className="opacity-90">— {testRes.detail}</span>}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* c. Auto-Enrollment Tokens Card */}
      <div className="studio-surface space-y-4 p-5">
        <div>
          <h2 className="text-base font-semibold text-[#111318] dark:text-[#F4F5F7]">
            {rs.enrollmentTitle}
          </h2>
          <p className="mt-1 text-xs text-[#5B616E] dark:text-[#9399A6]">{rs.enrollmentDesc}</p>
        </div>

        <form
          onSubmit={handleCreateEnrollmentToken}
          className="studio-subtle grid grid-cols-1 gap-3 p-4 sm:grid-cols-4"
        >
          <div className="sm:col-span-2">
            <label
              htmlFor="enroll-token-label"
              className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]"
            >
              {rs.enrollLabelField}
            </label>
            <input
              id="enroll-token-label"
              type="text"
              required
              value={enrollLabel}
              placeholder={rs.enrollLabelPlaceholder}
              onChange={(e) => setEnrollLabel(e.target.value)}
              className="studio-input text-xs"
            />
          </div>

          <div>
            <label
              htmlFor="enroll-token-max-uses"
              className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]"
            >
              {rs.enrollMaxUsesField}
            </label>
            <input
              id="enroll-token-max-uses"
              type="number"
              min={1}
              max={10000}
              value={enrollMaxUses}
              placeholder={rs.enrollMaxUsesPlaceholder}
              onChange={(e) => setEnrollMaxUses(e.target.value)}
              className="studio-input font-mono text-xs tabular-nums"
            />
          </div>

          <div>
            <label
              htmlFor="enroll-token-expires"
              className="mb-1 block text-xs font-medium text-[#5B616E] dark:text-[#9399A6]"
            >
              {rs.enrollExpiresField}
            </label>
            <input
              id="enroll-token-expires"
              type="number"
              min={1}
              max={8760}
              value={enrollExpiresHours}
              onChange={(e) => setEnrollExpiresHours(e.target.value)}
              className="studio-input font-mono text-xs tabular-nums"
            />
          </div>

          <div className="flex justify-end sm:col-span-4">
            <button type="submit" disabled={creatingToken} className="btn-primary px-4 py-2 text-xs">
              {creatingToken ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <KeyRound className="h-3.5 w-3.5" />
              )}
              {creatingToken ? rs.creatingEnroll : rs.createEnrollBtn}
            </button>
          </div>
        </form>

        {/* One-time Enrollment Token Banner */}
        {enrollSecret && (
          <div className="space-y-3 rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs">
            <div className="flex items-start justify-between gap-2">
              <div className="flex items-center gap-2 font-semibold text-amber-900 dark:text-amber-200">
                <ShieldAlert className="h-4 w-4 shrink-0" />
                <span>
                  {rs.enrollSecretTitle} ({enrollSecret.label})
                </span>
              </div>
              <button
                type="button"
                onClick={() => setEnrollSecret(null)}
                className="btn-secondary px-2.5 py-1 text-[11px]"
              >
                {rs.dismiss}
              </button>
            </div>

            <div className="space-y-1">
              <div className="text-[11px] font-medium text-amber-900/80 dark:text-amber-200/80">
                {rs.enrollSecretTokenLabel}
              </div>
              <div className="studio-subtle flex items-center justify-between gap-2 px-3 py-2">
                <code className="overflow-x-auto font-mono text-xs text-[#111318] dark:text-[#F4F5F7]">
                  {enrollSecret.rawToken}
                </code>
                <button
                  type="button"
                  onClick={() => void copyText('enroll-token', enrollSecret.rawToken)}
                  className="btn-secondary shrink-0 px-2.5 py-1 text-[11px]"
                >
                  {copiedKey === 'enroll-token' ? (
                    <Check className="h-3.5 w-3.5 text-emerald-500" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                  {copiedKey === 'enroll-token' ? rs.copied : rs.copyToken}
                </button>
              </div>
            </div>

            <div className="space-y-1">
              <div className="text-[11px] font-medium text-amber-900/80 dark:text-amber-200/80">
                {rs.enrollSecretEnvLabel}
              </div>
              <div className="studio-subtle flex items-start justify-between gap-2 px-3 py-2">
                <pre className="overflow-x-auto font-mono text-[11px] leading-relaxed text-[#111318] dark:text-[#F4F5F7]">
                  {buildEnrollmentEnvSnippet(enrollSecret.rawToken)}
                </pre>
                <button
                  type="button"
                  onClick={() =>
                    void copyText('enroll-env', buildEnrollmentEnvSnippet(enrollSecret.rawToken))
                  }
                  className="btn-secondary shrink-0 px-2.5 py-1 text-[11px]"
                >
                  {copiedKey === 'enroll-env' ? (
                    <Check className="h-3.5 w-3.5 text-emerald-500" />
                  ) : (
                    <Copy className="h-3.5 w-3.5" />
                  )}
                  {copiedKey === 'enroll-env' ? rs.copied : rs.copySnippet}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* Enrollment Tokens List */}
        {loadingTokens && tokens.length === 0 ? (
          <div className="flex items-center gap-2 py-4 text-xs text-[#5B616E] dark:text-[#9399A6]">
            <Loader2 className="h-4 w-4 animate-spin text-[#00A7D9]" />
            {t.common.loading}
          </div>
        ) : tokens.length === 0 ? (
          <div className="studio-subtle px-4 py-6 text-center text-xs text-[#5B616E] dark:text-[#9399A6]">
            {rs.emptyEnrollTokens}
          </div>
        ) : (
          <div className="space-y-2.5">
            {tokens.map((tok) => {
              const isRevoked = Boolean(tok.revoked_at);
              const badgeClass = isRevoked
                ? 'bg-rose-500/15 text-rose-700 dark:text-rose-400'
                : tok.is_active
                  ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400'
                  : 'bg-amber-500/15 text-amber-700 dark:text-amber-400';
              const badgeLabel = isRevoked
                ? rs.statusRevoked
                : tok.is_active
                  ? rs.statusActive
                  : rs.statusExpired;
              const isRevoking = revokingTokenId === tok.id;

              return (
                <div
                  key={tok.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-black/[0.08] bg-[#FAFBFD] px-4 py-3 dark:border-white/[0.09] dark:bg-[#0D0E11]"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <KeyRound className="h-3.5 w-3.5 shrink-0 text-[#00A7D9]" />
                      <span className="text-sm font-medium text-[#111318] dark:text-[#F4F5F7]">
                        {tok.label}
                      </span>
                      <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${badgeClass}`}>
                        {badgeLabel}
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-[#5B616E] dark:text-[#9399A6]">
                      <span>
                        {rs.tokenPrefixLabel}:{' '}
                        <code className="font-mono text-[#111318] dark:text-[#F4F5F7]">
                          {tok.token_prefix}
                        </code>
                      </span>
                      <span>
                        {rs.usesLabel}:{' '}
                        <strong className="font-mono tabular-nums text-[#111318] dark:text-[#F4F5F7]">
                          {tok.uses_count} / {tok.max_uses ?? rs.unlimitedUses}
                        </strong>
                      </span>
                      <span>
                        {rs.expiresAtLabel}:{' '}
                        <span className="font-mono text-[#111318] dark:text-[#F4F5F7]">
                          {tok.expires_at ? new Date(tok.expires_at).toLocaleString() : rs.neverExpires}
                        </span>
                      </span>
                    </div>
                  </div>

                  {!isRevoked && (
                    <button
                      type="button"
                      disabled={isRevoking}
                      onClick={() => void handleRevokeToken(tok.id)}
                      className="btn-secondary px-3 py-1.5 text-xs text-rose-600 hover:text-rose-700 dark:text-rose-400"
                    >
                      {isRevoking ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Trash2 className="h-3.5 w-3.5" />
                      )}
                      {isRevoking ? rs.revokingBtn : rs.revokeBtn}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
