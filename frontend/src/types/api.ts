export type Role = 'student' | 'teacher' | 'tech' | 'admin';
export type ApprovalStatus = 'approved' | 'pending' | 'rejected';

export interface TeacherPublic {
  id: number;
  name: string;
}

export interface CheckDaResponse {
  da: string;
  is_registered: boolean;
  in_roster: boolean;
  suggested_name?: string | null;
}

export interface StudentTeacher {
  id: number;
  name: string;
  classes: string[];
}

export type JobStatus =
  | 'DRAFT'
  | 'SLICING_QUEUED'
  | 'SLICING'
  | 'SLICE_FAILED'
  | 'SLICED'
  | 'PENDING_APPROVAL'
  | 'QUEUED'
  | 'PRINTING'
  | 'COMPLETED'
  | 'CANCELLED'
  | 'FAILED'
  | 'REJECTED';

export type PrinterType = 'klipper' | 'prusalink';
export type PrinterStatus = 'idle' | 'printing' | 'offline' | 'error';
export type ProfileKind = 'machine' | 'process' | 'filament';
export type BedCheckStatus = 'unknown' | 'clear' | 'obstructed' | 'error';
export type CameraAuthType = 'none' | 'basic' | 'bearer' | 'header';
export type BedTypeHint = 'auto' | 'smooth' | 'textured' | 'grid';

export interface AuthModeResponse {
  dev_mode: boolean;
  slicer_mode: string;
  fdm_mode: string;
  institution: string;
  needs_setup?: boolean;
}

export interface UserSummary {
  id: number;
  da: string;
  name: string;
  role: Role;
  hierarchy_rank?: number;
  permissions?: string[];
  is_active: boolean;
  approval_status?: ApprovalStatus;
  teachers?: StudentTeacher[];
  effective_max_active_grams: number;
  active_grams_used: number;
  available_grams: number;
  enforce_duration_limit: boolean;
  effective_max_print_minutes: number;
  notify_browser?: boolean;
  notify_webhook_url?: string | null;
}

export interface NotificationSettings {
  notify_browser: boolean;
  notify_webhook_url: string | null;
}

export interface WebhookTestResult {
  ok: boolean;
  status_code?: number | null;
  error?: string | null;
}

export interface AuthResponse {
  access_token: string;
  token_type: string;
  user: UserSummary;
}

export interface RegisterResponse {
  access_token?: string | null;
  token_type: string;
  user?: UserSummary | null;
  pending_approval: boolean;
  requested_teacher_name?: string | null;
}

export interface PrinterSlot {
  id: number;
  slot_index: number;
  label: string;
  filament_id: number | null;
  filament_name: string | null;
  material: string | null;
  color_hex: string | null;
  is_loaded: boolean;
}

export interface Printer {
  id: number;
  name: string;
  fdm_monster_id: string;
  printer_type: PrinterType;
  status: PrinterStatus;
  queue_count: number;
  bed_x_mm: number;
  bed_y_mm: number;
  bed_z_mm: number;
  mmu_slots_count: number;
  has_mmu: boolean;
  is_manual?: boolean;
  is_fdm_linked?: boolean;
  bed_check_enabled?: boolean;
  bed_check_status?: BedCheckStatus;
  bed_check_confidence?: number | null;
  bed_check_obstruction_score?: number | null;
  bed_check_last_checked_at?: string | null;
  bed_check_last_error?: string | null;
  slots: PrinterSlot[];
}

export interface SampleModel {
  id: string;
  name: string;
  description: string;
}

export interface BoundingBox {
  min_x: number;
  max_x: number;
  min_y: number;
  max_y: number;
  min_z: number;
  max_z: number;
  width_mm?: number;
  depth_mm?: number;
  height_mm?: number;
}

export interface JobPart {
  id: number;
  sort_order: number;
  name: string;
  original_filename: string;
  mesh_url: string;
  slot_id: number;
  slot_index?: number;
  slot_label?: string;
  filament_id?: number | null;
  filament_name?: string | null;
  filament_material?: string | null;
  filament_color_hex?: string | null;
  pos_x_mm: number;
  pos_y_mm: number;
  quat_x: number;
  quat_y: number;
  quat_z: number;
  quat_w: number;
  scale: number;
  bbox?: BoundingBox | null;
}

export interface JobUsedFilament {
  slot_id: number;
  slot_index: number;
  slot_label: string;
  filament_id?: number | null;
  filament_name?: string | null;
  material?: string | null;
  color_hex?: string | null;
}

export interface PartSlicePayload {
  part_id: number;
  slot_id?: number;
  pos_x_mm: number;
  pos_y_mm: number;
  quat_x: number;
  quat_y: number;
  quat_z: number;
  quat_w: number;
  scale: number;
}

export type PartTransformSync = PartSlicePayload;

export interface TransformPayload {
  printer_id: number;
  slot_id: number;
  pos_x_mm: number;
  pos_y_mm: number;
  quat_x: number;
  quat_y: number;
  quat_z: number;
  quat_w: number;
  scale: number;
  supports_enabled?: boolean;
  parts?: PartSlicePayload[];
}

export type SliceTransformPayload = TransformPayload;

export interface DeletePartResponse {
  deleted_job: boolean;
  job: JobDetail | null;
}

export interface BudgetCheck {
  within_grams: boolean;
  within_duration: boolean;
  can_auto_submit: boolean;
  exceeds_grams_by: number;
  exceeds_minutes_by: number;
}

export interface JobDetail {
  id: number;
  user_id?: number;
  user_da?: string | null;
  user_name?: string | null;
  printer_id: number;
  printer_name?: string;
  slot_id: number;
  slot_index?: number;
  slot_label?: string;
  filament_id?: number | null;
  filament_name?: string | null;
  filament_material?: string | null;
  filament_color_hex?: string | null;
  original_filename?: string;
  filename?: string;
  status: JobStatus;
  oriented_mesh_url?: string;
  gcode_url?: string | null;
  pos_x_mm: number;
  pos_y_mm: number;
  quat_x: number;
  quat_y: number;
  quat_z: number;
  quat_w: number;
  scale: number;
  estimated_grams?: number | null;
  estimated_minutes?: number | null;
  layer_count?: number | null;
  supports_enabled?: boolean;
  gcode_filename?: string | null;
  slice_error?: string | null;
  slice_queue_position?: number | null;
  budget_check?: BudgetCheck | null;
  student_note?: string | null;
  admin_note?: string | null;
  teacher_id?: number | null;
  teacher_name?: string | null;
  parts?: JobPart[];
  part_count?: number;
  is_multicolor?: boolean;
  used_filaments?: JobUsedFilament[];
  created_at?: string;
  updated_at?: string;
}

export interface ApprovalsResponse {
  pending: JobDetail[];
  history: JobDetail[];
}

export interface MyJobsResponse {
  user: UserSummary;
  jobs: JobDetail[];
}

export interface AdminPrinter {
  id: number;
  name: string;
  display_name?: string;
  fdm_monster_id: string;
  printer_type: PrinterType;
  status: PrinterStatus;
  queue_count: number;
  is_enabled: boolean;
  is_manual?: boolean;
  is_fdm_linked?: boolean;
  bed_x_mm: number;
  bed_y_mm: number;
  bed_z_mm: number;
  mmu_slots_count: number;
  has_mmu: boolean;
  machine_profile_id: number | null;
  process_profile_id: number | null;
  filament_api_printer_id?: string | null;
  bed_check_enabled?: boolean;
  bed_check_status?: BedCheckStatus;
  bed_check_confidence?: number | null;
  bed_check_obstruction_score?: number | null;
  bed_check_last_checked_at?: string | null;
  bed_check_last_error?: string | null;
  camera_snapshot_url?: string | null;
  camera_auth_type?: CameraAuthType;
  camera_auth_username?: string | null;
  has_camera_auth_secret?: boolean;
  camera_auth_header_name?: string | null;
  bed_check_roi?: number[][] | null;
  bed_check_exclusion_zones?: number[][][];
  bed_check_sensitivity?: number;
  bed_check_bed_type?: BedTypeHint;
  has_bed_check_reference_image?: boolean;
  slots: PrinterSlot[];
}

export interface AdminPrinterCreate {
  display_name: string;
  printer_type: PrinterType;
  bed_x_mm: number;
  bed_y_mm: number;
  bed_z_mm: number;
  mmu_slots_count: number;
  fdm_monster_id?: string | null;
  filament_api_printer_id?: string | null;
  machine_profile_id?: number | null;
  process_profile_id?: number | null;
  slot_filament_ids?: Array<number | null>;
  is_enabled?: boolean;
}

export interface FdmMonsterRemotePrinter {
  fdm_monster_id: string;
  name: string;
  printer_type: PrinterType;
  status: PrinterStatus;
  queue_count: number;
  bed_x_mm: number;
  bed_y_mm: number;
  bed_z_mm: number;
  mmu_slots_count: number;
}

export interface OrcaCatalogVendorSummary {
  id: string;
  name: string;
  version: string;
  model_count: number;
  machine_count: number;
  process_count: number;
  filament_count: number;
  is_library: boolean;
}

export interface OrcaCatalogModel {
  id: string;
  name: string;
  family: string;
  manufacturer: string;
  nozzles: string[];
  default_materials: string[];
  cover_url?: string | null;
  bed_x_mm: number;
  bed_y_mm: number;
  bed_z_mm: number;
  mmu_slots_count: number;
  printer_type: PrinterType;
  machine_presets: string[];
}

export interface OrcaCatalogMachinePreset {
  name: string;
  vendor: string;
  printer_model: string;
  nozzle_diameter: string;
  bed_x_mm: number;
  bed_y_mm: number;
  bed_z_mm: number;
  mmu_slots_count: number;
  printer_type: PrinterType;
  default_print_profile?: string;
}

export interface OrcaCatalogProcessPreset {
  name: string;
  vendor: string;
  layer_height: string;
  compatible_printers: string[];
}

export interface OrcaCatalogFilament {
  preset_name: string;
  name: string;
  vendor: string;
  material: string;
  color_hex: string;
  density_g_cm3: number;
  compatible_printers: string[];
}

export interface OrcaCatalogVendorDetail {
  id: string;
  name: string;
  version: string;
  is_library: boolean;
  models: OrcaCatalogModel[];
  machine_presets: OrcaCatalogMachinePreset[];
  process_presets: OrcaCatalogProcessPreset[];
  filaments: OrcaCatalogFilament[];
}

export interface OrcaCatalogImportPrinterPayload {
  vendor: string;
  machine_preset_name: string;
  process_preset_name?: string | null;
  filament_preset_names?: string[];
  display_name?: string | null;
  fdm_monster_id?: string | null;
  filament_api_printer_id?: string | null;
  target_printer_id?: number | null;
  mmu_slots_override?: number | null;
}

export interface OrcaCatalogImportPrinterResult {
  printer: AdminPrinter;
  machine_profile: OrcaProfile;
  process_profile?: OrcaProfile | null;
  filaments: Filament[];
}

export interface OrcaCatalogImportFilamentsResult {
  filaments: Filament[];
  created_count: number;
  updated_count: number;
}

export interface OrcaProfile {
  id: number;
  name: string;
  kind: ProfileKind;
  filename?: string;
  notes?: string | null;
  created_at?: string;
}

export interface Filament {
  id: number;
  name: string;
  material: string;
  color_hex: string;
  density_g_cm3: number;
  filament_profile_id: number | null;
  process_override_profile_id: number | null;
}

export interface OrcaFilamentImportItem {
  filament: Filament;
  profile: OrcaProfile;
  action: 'created' | 'updated';
  filename: string;
}

export interface OrcaFilamentSkippedItem {
  filename: string;
  reason: string;
}

export interface OrcaFilamentImportResult {
  imported: OrcaFilamentImportItem[];
  skipped: OrcaFilamentSkippedItem[];
  created_count: number;
  updated_count: number;
  skipped_count: number;
}

export interface PrusaProfileImportItem {
  profile: OrcaProfile;
  action: 'created' | 'updated';
  filename: string;
}

export interface PrusaSlicerImportResult {
  filaments: OrcaFilamentImportItem[];
  profiles: PrusaProfileImportItem[];
  skipped: OrcaFilamentSkippedItem[];
  filaments_created: number;
  filaments_updated: number;
  profiles_created: number;
  profiles_updated: number;
  skipped_count: number;
}

export interface PrusaSlicerPreviewItem {
  key: string;
  kind: ProfileKind;
  name: string;
  filename: string;
  already_exists: boolean;
  material?: string | null;
  density_g_cm3?: number | null;
  color_hex?: string | null;
}

export interface PrusaSlicerPreviewResult {
  items: PrusaSlicerPreviewItem[];
  skipped: OrcaFilamentSkippedItem[];
  filament_count: number;
  process_count: number;
  machine_count: number;
  skipped_count: number;
}

export interface TestSliceResult {
  ok: boolean;
  estimated_grams: number;
  estimated_minutes: number;
  command_preview: string;
  error?: string;
}

export interface WhitelistEntry {
  da: string;
  suggested_name?: string | null;
  max_active_grams_override?: number | null;
  max_print_minutes_override?: number | null;
  is_registered?: boolean;
  created_at?: string;
}

export interface StudentClassBadge {
  class_id: number;
  class_name: string;
  teacher_id: number;
  teacher_name: string;
}

export interface StudentAccount {
  id: number;
  da: string;
  name: string;
  role: Role;
  is_active: boolean;
  approval_status?: ApprovalStatus;
  classes?: StudentClassBadge[];
  active_grams_used: number;
  effective_max_active_grams: number;
  effective_max_print_minutes: number;
  max_active_grams_override: number | null;
  max_print_minutes_override: number | null;
  total_jobs?: number;
}

export interface BudgetRefreshRequest {
  scope: 'users' | 'class' | 'all';
  user_ids?: number[];
  class_id?: number | null;
  reset_usage?: boolean;
  max_grams_mode?: 'keep' | 'default' | 'custom';
  custom_max_grams?: number | null;
}

export interface BudgetRefreshResult {
  refreshed_count: number;
  user_ids: number[];
}

export interface AdminTeacher {
  id: number;
  da: string;
  name: string;
  role?: Role;
  hierarchy_rank?: number;
  can_manage?: boolean;
  is_active: boolean;
  permissions?: string[];
  has_custom_permissions?: boolean;
  class_count: number;
  student_count: number;
  pending_print_approvals: number;
  pending_account_requests: number;
  created_at: string;
}

export interface PermissionCatalogItem {
  key: string;
  group: string;
  resource?: string;
  admin_only?: boolean;
}

export interface PermissionPreset {
  id: string;
  role?: string;
  default_rank?: number;
  permissions: string[];
}

export interface PermissionCatalog {
  permissions: PermissionCatalogItem[];
  presets: PermissionPreset[];
  role_defaults: Record<Role, string[]>;
  admin_only_permissions?: string[];
}

export interface ClassEnrollment {
  id: number;
  class_id: number;
  da: string;
  suggested_name?: string | null;
  max_active_grams_override?: number | null;
  max_print_minutes_override?: number | null;
  is_registered: boolean;
  is_active?: boolean | null;
  user_id?: number | null;
  registered_name?: string | null;
  effective_max_active_grams?: number | null;
  active_grams_used?: number | null;
  effective_max_print_minutes?: number | null;
  created_at: string;
}

export interface TeacherClass {
  id: number;
  teacher_id: number;
  teacher_name: string;
  name: string;
  code?: string | null;
  description?: string | null;
  default_max_active_grams?: number | null;
  default_max_print_minutes?: number | null;
  is_default_individual: boolean;
  student_count: number;
  enrolled_count?: number;
  registered_count?: number;
  unclaimed_count?: number;
  enrollments: ClassEnrollment[];
  created_at: string;
}

export interface ClassBulkAddResult {
  added: number;
  skipped: number;
  invalid: number;
  reactivated: number;
  invalid_lines: string[];
}

export interface ClassTransferResult {
  da: string;
  source_class_id: number;
  target_class_id: number;
  moved: boolean;
  already_in_target: boolean;
}

export interface ClassDeleteResult {
  deleted_class_id: number;
  disabled_students_count: number;
}

export interface ClassCsvResult {
  added: number;
  skipped: number;
  reactivated: number;
}

export interface ClassStudentRemoveResult {
  removed: boolean;
  student_disabled: boolean;
}

export interface PendingAccountRequest {
  id: number;
  da: string;
  name: string;
  requested_teacher_id?: number | null;
  requested_teacher_name?: string | null;
  approval_status: ApprovalStatus;
  created_at: string;
}

export type RemoteSlicingMode = 'local' | 'remote_preferred' | 'remote_only';

export interface SystemSettings {
  default_max_active_grams: number;
  enforce_duration_limit: boolean;
  default_max_print_minutes: number;
  allow_multiple_jobs_within_budget: boolean;
  max_upload_mb: number;
  fdm_monster_mode: 'mock' | 'live';
  fdm_monster_url: string;
  fdm_monster_api_key: string;
  slicer_mode: 'mock' | 'orcaslicer';
  orca_cli_path: string;
  max_concurrent_slices?: number;
  remote_slicing_mode?: RemoteSlicingMode;
  filament_api_enabled: boolean;
  filament_api_url: string;
  bed_check_enabled?: boolean;
  bed_check_url?: string;
  bed_check_fail_closed?: boolean;
  bed_check_poll_interval_seconds?: number;
}

export type SlicerNodeStatus = 'online' | 'degraded' | 'offline' | 'unknown';

export interface SlicerNode {
  id: number;
  name: string;
  base_url: string;
  api_token_masked: string;
  has_api_token: boolean;
  is_enabled: boolean;
  max_concurrency: number;
  priority: number;
  status: SlicerNodeStatus;
  orca_version?: string | null;
  node_version?: string | null;
  active_slices: number;
  last_seen_at?: string | null;
  last_error?: string | null;
  created_at: string;
  updated_at: string;
}

export interface SlicerNodeCreatePayload {
  name: string;
  base_url: string;
  api_token?: string;
  max_concurrency?: number;
  priority?: number;
  is_enabled?: boolean;
}

export interface SlicerNodePatchPayload {
  name?: string;
  base_url?: string;
  api_token?: string;
  max_concurrency?: number;
  priority?: number;
  is_enabled?: boolean;
}

export interface SlicerNodeCreatedResponse {
  node: SlicerNode;
  api_token: string;
}

export interface SlicerNodeTestResult {
  ok: boolean;
  status: string;
  orca_ready: boolean;
  orca_version?: string | null;
  node_version?: string | null;
  active_slices: number;
  max_concurrency: number;
  latency_ms?: number | null;
  detail: string;
}

export interface SlicerEnrollmentToken {
  id: number;
  label: string;
  token_prefix: string;
  max_uses?: number | null;
  uses_count: number;
  expires_at?: string | null;
  revoked_at?: string | null;
  is_active: boolean;
  created_at: string;
}

export interface SlicerEnrollmentTokenCreatePayload {
  label: string;
  max_uses?: number | null;
  expires_in_hours?: number | null;
}

export interface SlicerEnrollmentTokenCreatedResponse {
  token: SlicerEnrollmentToken;
  raw_token: string;
}

export interface SetupStatusResponse {
  needs_setup: boolean;
  has_admin: boolean;
  token_valid: boolean;
  setup_completed: boolean;
  dev_mode: boolean;
  institution: string;
  suggested_orca_path: string;
  current_settings: {
    slicer_mode?: 'mock' | 'orcaslicer';
    orca_cli_path?: string;
    max_concurrent_slices?: number;
    fdm_monster_mode?: 'mock' | 'live';
    fdm_monster_url?: string;
    has_fdm_monster_api_key?: boolean;
    default_max_active_grams?: number;
    default_max_print_minutes?: number;
    [key: string]: unknown;
  };
}

export interface SetupTestOrcaResponse {
  ok: boolean;
  path?: string | null;
  version?: string | null;
  detail: string;
}

export interface SetupTestFdmResponse {
  ok: boolean;
  printer_count: number;
  printers: Array<{ id?: string; name?: string; [key: string]: unknown }>;
  detail: string;
}

export interface SetupCompletePayload {
  token?: string | null;
  admin_username?: string | null;
  admin_name?: string | null;
  admin_password?: string | null;
  institution?: string | null;
  slicer_mode?: 'mock' | 'orcaslicer' | null;
  orca_cli_path?: string | null;
  max_concurrent_slices?: number | null;
  fdm_monster_mode?: 'mock' | 'live' | null;
  fdm_monster_url?: string | null;
  fdm_monster_api_key?: string | null;
  default_max_active_grams?: number | null;
  default_max_print_minutes?: number | null;
}

export interface SliceQueueStats {
  active_workers: number;
  queued_count: number;
  max_workers: number;
}

export interface UpdateJobStatus {
  state: 'idle' | 'queued' | 'updating' | 'succeeded' | 'failed';
  target_version?: string | null;
  requested_by?: string | null;
  updated_at?: string | null;
  message?: string | null;
}

export interface SystemUpdateStatus {
  current_version: string;
  latest_version?: string | null;
  update_available: boolean;
  release_url?: string | null;
  release_notes?: string | null;
  published_at?: string | null;
  checked_at: string;
  repo: string;
  error?: string | null;
  updater_configured?: boolean;
  update_job?: UpdateJobStatus | null;
}

export interface FilamentApiPrinter {
  id: string;
  type: string;
  host: string;
}

export interface FilamentApiHealth {
  ok: boolean;
  status: string;
  printers_configured: number;
  uptime_seconds?: number | null;
  printers: FilamentApiPrinter[];
  error?: string | null;
}

export interface FilamentSyncPrinterResult {
  printer_id: number;
  printer_name: string;
  filament_api_printer_id: string;
  detected_filament?: string | null;
  matched_filament_id?: number | null;
  matched_filament_name?: string | null;
  changed: boolean;
  status: 'updated' | 'unchanged' | 'unloaded' | 'unmatched' | 'error';
  error?: string | null;
}

export interface FilamentSyncResponse {
  synced_count: number;
  changed_count: number;
  results: FilamentSyncPrinterResult[];
}

export interface BedCheckHealth {
  ok: boolean;
  status: string;
  opencv_version?: string | null;
  error?: string | null;
}

export interface BedCheckObstruction {
  bbox_normalized: number[];
  bbox_warped: number[];
  area_ratio: number;
  score: number;
}

export interface BedCheckResult {
  printer_id: number;
  printer_name: string;
  status: 'clear' | 'obstructed' | 'error';
  is_clear?: boolean | null;
  confidence?: number | null;
  obstruction_score?: number | null;
  obstructions: BedCheckObstruction[];
  checked_at: string;
  error?: string | null;
  snapshot_data_url?: string | null;
  debug_overlay_data_url?: string | null;
  debug_info?: Record<string, unknown> | null;
}

export interface BedCheckLogEntry {
  id: number;
  printer_id: number;
  printer_name: string;
  job_id?: number | null;
  user_id?: number | null;
  user_name?: string | null;
  overridden_by_id?: number | null;
  overridden_by_name?: string | null;
  trigger: string;
  status: string;
  is_clear?: boolean | null;
  confidence?: number | null;
  obstruction_score?: number | null;
  obstruction_count: number;
  error?: string | null;
  created_at: string;
}

export interface BedCheckBlockedErrorDetail {
  code: 'BED_NOT_CLEAR' | 'BED_CHECK_UNAVAILABLE';
  message: string;
  bed_check?: BedCheckResult;
  can_override?: boolean;
}
