#!/usr/bin/env bash
# Print-Web Remote Slicer Node — Fail-Proof Interactive & Automated Installer
# Deploys 1..N isolated OrcaSlicer node Docker containers via Docker Compose.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/yashTheBabyDragon/Print-Web/main/slicer-node/install.sh | sudo bash
#
# Flags:
#   -h, --help        Show this help message and exit
#   -y, --yes         Accept recommended sizing non-interactively
#   --dir <path>      Installation directory (default: /opt/print-web-slicer)
#   --dry-run         Detect specs, prompt/compute config, and write files without root/Docker

set -euo pipefail

# ---------------------------------------------------------------------------
# Default configuration & environment overrides
# ---------------------------------------------------------------------------
SLICER_INSTALL_DIR="${SLICER_INSTALL_DIR:-/opt/print-web-slicer}"
SLICER_IMAGE="${SLICER_IMAGE:-ghcr.io/yashthebabydragon/print-web-slicer-node}"
SLICER_IMAGE_TAG="${SLICER_IMAGE_TAG:-latest}"
SLICER_NONINTERACTIVE="${SLICER_NONINTERACTIVE:-false}"
SLICER_DRY_RUN="${SLICER_DRY_RUN:-false}"
SLICER_FORCE_PROMPT_STDIN="${SLICER_FORCE_PROMPT_STDIN:-false}"

SLICER_FORCE_TOTAL_RAM_MB="${SLICER_FORCE_TOTAL_RAM_MB:-}"
SLICER_FORCE_CPU_CORES="${SLICER_FORCE_CPU_CORES:-}"
SLICER_TOTAL_RAM_MB="${SLICER_TOTAL_RAM_MB:-}"
SLICER_CONTAINER_COUNT="${SLICER_CONTAINER_COUNT:-}"
SLICER_RAM_PER_CONTAINER_MB="${SLICER_RAM_PER_CONTAINER_MB:-}"
SLICER_BASE_PORT="${SLICER_BASE_PORT:-}"
SLICER_CONCURRENCY="${SLICER_CONCURRENCY:-}"
SLICER_NODE_PREFIX="${SLICER_NODE_PREFIX:-}"
SLICER_AUTH_MODE="${SLICER_AUTH_MODE:-}"
PRINT_WEB_SERVER_URL="${PRINT_WEB_SERVER_URL:-}"
SLICER_NODE_ENROLLMENT_TOKEN="${SLICER_NODE_ENROLLMENT_TOKEN:-}"
SLICER_ADVERTISE_HOST="${SLICER_ADVERTISE_HOST:-}"
SLICER_STATIC_TOKEN="${SLICER_STATIC_TOKEN:-}"
GITHUB_TOKEN="${GITHUB_TOKEN:-}"
GITHUB_ACTOR="${GITHUB_ACTOR:-}"

# ---------------------------------------------------------------------------
# Logging & fail-proof traps
# ---------------------------------------------------------------------------
log()  { printf '\033[1;34m[slicer-node-install]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[slicer-node-install]\033[0m %s\n' "$*" >&2; }
err()  { printf '\033[1;31m[slicer-node-install]\033[0m %s\n' "$*" >&2; exit 1; }

cleanup_on_interrupt() {
  echo "" >&2
  warn "Installation interrupted by signal. Existing configuration files were left untouched."
  exit 130
}

on_unexpected_error() {
  local line="$1"
  local cmd="$2"
  printf '\033[1;31m[slicer-node-install]\033[0m Failed at line %s while running: %s\n' "$line" "$cmd" >&2
  printf '\033[1;31m[slicer-node-install]\033[0m Existing .env / docker-compose.yml backups (if any) are preserved in %s.\n' "${SLICER_INSTALL_DIR}" >&2
}

trap cleanup_on_interrupt INT TERM
trap 'on_unexpected_error "$LINENO" "$BASH_COMMAND"' ERR

# ---------------------------------------------------------------------------
# CLI argument parsing
# ---------------------------------------------------------------------------
usage() {
  cat <<'EOF'
Print-Web Remote Slicer Node Installer

Usage:
  install.sh [options]

Options:
  -h, --help      Show this help message and exit
  -y, --yes       Non-interactive mode using recommended sizing
  --dir <path>    Install directory (default: /opt/print-web-slicer)
  --dry-run       Generate .env and docker-compose.yml without root or Docker

Environment Overrides:
  SLICER_INSTALL_DIR          Install directory
  SLICER_IMAGE                Docker image (default: ghcr.io/yashthebabydragon/print-web-slicer-node)
  SLICER_IMAGE_TAG            Image tag (default: latest)
  SLICER_TOTAL_RAM_MB         Total RAM budget in MiB
  SLICER_CONTAINER_COUNT      Number of slicer containers (1-32)
  SLICER_RAM_PER_CONTAINER_MB RAM per container in MiB
  SLICER_CONCURRENCY          Max concurrent slices per container (1-16)
  SLICER_BASE_PORT            Starting host port (default: 8090)
  SLICER_NODE_PREFIX          Container/node name prefix
  SLICER_AUTH_MODE            'enroll' or 'static'
  PRINT_WEB_SERVER_URL        Print-Web server URL (for enroll mode)
  SLICER_NODE_ENROLLMENT_TOKEN Enrollment token (for enroll mode)
  SLICER_ADVERTISE_HOST       Host/IP reachable by Print-Web server (for enroll mode)
  SLICER_STATIC_TOKEN         Shared static token (optional; auto-generated if empty)
  GITHUB_TOKEN / GITHUB_ACTOR Optional GHCR credentials for private packages
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    -y|--yes)
      SLICER_NONINTERACTIVE="true"
      shift
      ;;
    --dir)
      [[ $# -ge 2 && -n "${2:-}" ]] || err "--dir requires a non-empty path argument."
      SLICER_INSTALL_DIR="$2"
      shift 2
      ;;
    --dir=*)
      SLICER_INSTALL_DIR="${1#*=}"
      [[ -n "${SLICER_INSTALL_DIR}" ]] || err "--dir= requires a non-empty path."
      shift
      ;;
    --dry-run)
      SLICER_DRY_RUN="true"
      shift
      ;;
    *)
      err "Unknown option: $1 (use --help for usage)"
      ;;
  esac
done

# ---------------------------------------------------------------------------
# Input stream & prompting helpers (safe under `curl ... | sudo bash`)
# ---------------------------------------------------------------------------
INPUT_FD=""
INTERACTIVE="false"

setup_input_stream() {
  if [[ "${SLICER_NONINTERACTIVE}" == "true" ]]; then
    INTERACTIVE="false"
    return 0
  fi

  if [[ "${SLICER_FORCE_PROMPT_STDIN}" == "true" ]]; then
    exec 3<&0
    INPUT_FD=3
    INTERACTIVE="true"
    return 0
  fi

  if [[ -t 0 ]]; then
    exec 3<&0
    INPUT_FD=3
    INTERACTIVE="true"
  elif ( : </dev/tty ) 2>/dev/null; then
    exec 3</dev/tty
    INPUT_FD=3
    INTERACTIVE="true"
  else
    INTERACTIVE="false"
  fi
}

setup_input_stream

trim_ws() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

read_prompt_line() {
  local prompt_text="$1"
  local __var_name="$2"
  local raw=""
  printf '%s' "${prompt_text}"
  if ! IFS= read -r -u "${INPUT_FD}" raw; then
    echo ""
    err "Unexpected end of input while waiting for user response."
  fi
  raw="$(trim_ws "${raw//$'\r'/}")"
  printf -v "${__var_name}" '%s' "${raw}"
}

ask_yes_no() {
  local prompt="$1"
  local default="${2:-y}" # y or n
  local suffix="[Y/n]"
  if [[ "${default}" == "n" ]]; then
    suffix="[y/N]"
  fi

  if [[ "${INTERACTIVE}" != "true" ]]; then
    [[ "${default}" == "y" ]]
    return $?
  fi

  local ans=""
  while true; do
    read_prompt_line "${prompt} ${suffix}: " ans
    if [[ -z "${ans}" ]]; then
      [[ "${default}" == "y" ]]
      return $?
    fi
    case "${ans,,}" in
      y|yes|o|oui) return 0 ;;
      n|no|non)    return 1 ;;
      *) warn "Please enter 'y' (yes) or 'n' (no)." ;;
    esac
  done
}

ask_int() {
  local prompt="$1"
  local default="$2"
  local min_val="$3"
  local max_val="$4"
  local out_var="$5"

  if [[ "${INTERACTIVE}" != "true" ]]; then
    printf -v "${out_var}" '%s' "${default}"
    return 0
  fi

  local ans=""
  while true; do
    read_prompt_line "${prompt} [${default}]: " ans
    if [[ -z "${ans}" ]]; then
      ans="${default}"
    fi
    if [[ ! "${ans}" =~ ^[0-9]+$ ]]; then
      warn "Invalid integer '${ans}'. Please enter a whole number between ${min_val} and ${max_val}."
      continue
    fi
    if (( ans < min_val || ans > max_val )); then
      warn "Value ${ans} is out of range (${min_val}..${max_val})."
      continue
    fi
    printf -v "${out_var}" '%s' "${ans}"
    return 0
  done
}

# Parse flexible RAM strings (e.g. 2G, 2.5GB, 1536M, 2048, 4 -> MiB)
parse_ram_to_mb() {
  local raw
  raw="$(trim_ws "$1")"
  raw="${raw,,}"
  raw="${raw// /}"

  if [[ -z "${raw}" ]]; then
    return 1
  fi

  local num="" unit=""
  if [[ "${raw}" =~ ^([0-9]+([.][0-9]+)?)(gib|gb|g)$ ]]; then
    num="${BASH_REMATCH[1]}"
    unit="g"
  elif [[ "${raw}" =~ ^([0-9]+([.][0-9]+)?)(mib|mb|m)$ ]]; then
    num="${BASH_REMATCH[1]}"
    unit="m"
  elif [[ "${raw}" =~ ^([0-9]+)$ ]]; then
    num="${BASH_REMATCH[1]}"
    if (( num > 0 && num < 128 )); then
      unit="g"
    else
      unit="m"
    fi
  else
    return 1
  fi

  local mb
  if [[ "${unit}" == "g" ]]; then
    mb="$(awk -v n="${num}" 'BEGIN { printf "%d", int((n * 1024) + 0.5) }')"
  else
    mb="$(awk -v n="${num}" 'BEGIN { printf "%d", int(n + 0.5) }')"
  fi

  if [[ -z "${mb}" || ! "${mb}" =~ ^[0-9]+$ || "${mb}" -le 0 ]]; then
    return 1
  fi
  printf '%s' "${mb}"
}

format_ram_human() {
  local mb="$1"
  awk -v m="${mb}" 'BEGIN { printf "%d MiB (%.2f GiB)", m, m / 1024.0 }'
}

ask_ram_mb() {
  local prompt="$1"
  local default_mb="$2"
  local min_mb="$3"
  local max_mb="$4"
  local out_var="$5"
  local default_hint
  default_hint="$(format_ram_human "${default_mb}")"

  if [[ "${INTERACTIVE}" != "true" ]]; then
    printf -v "${out_var}" '%s' "${default_mb}"
    return 0
  fi

  local ans="" parsed=""
  while true; do
    read_prompt_line "${prompt} (e.g. 2G, 1536M) [${default_mb}M]: " ans
    if [[ -z "${ans}" ]]; then
      parsed="${default_mb}"
    elif ! parsed="$(parse_ram_to_mb "${ans}")"; then
      warn "Could not parse '${ans}'. Examples: 2G, 1.5G, 2048M, 4096."
      continue
    fi

    if (( parsed < min_mb )); then
      warn "Entered $(format_ram_human "${parsed}"), which is below the minimum $(format_ram_human "${min_mb}")."
      continue
    fi
    if (( parsed > max_mb )); then
      warn "Entered $(format_ram_human "${parsed}"), which exceeds the maximum allowed $(format_ram_human "${max_mb}")."
      continue
    fi
    printf '  -> Parsed as %s\n' "$(format_ram_human "${parsed}")"
    printf -v "${out_var}" '%s' "${parsed}"
    return 0
  done
}

ask_string() {
  local prompt="$1"
  local default="$2"
  local allow_empty="${3:-false}"
  local out_var="$4"

  if [[ "${INTERACTIVE}" != "true" ]]; then
    printf -v "${out_var}" '%s' "${default}"
    return 0
  fi

  local ans=""
  local display_prompt="${prompt}"
  if [[ -n "${default}" ]]; then
    display_prompt="${prompt} [${default}]"
  fi

  while true; do
    read_prompt_line "${display_prompt}: " ans
    if [[ -z "${ans}" ]]; then
      ans="${default}"
    fi
    if [[ -z "${ans}" && "${allow_empty}" != "true" ]]; then
      warn "A non-empty value is required."
      continue
    fi
    printf -v "${out_var}" '%s' "${ans}"
    return 0
  done
}

# ---------------------------------------------------------------------------
# Hardware & environment detection
# ---------------------------------------------------------------------------
clamp_int() {
  local val="$1" min_v="$2" max_v="$3"
  if (( val < min_v )); then
    val="${min_v}"
  elif (( val > max_v )); then
    val="${max_v}"
  fi
  printf '%s' "${val}"
}

detect_total_ram_mb() {
  if [[ -n "${SLICER_FORCE_TOTAL_RAM_MB}" ]]; then
    if [[ "${SLICER_FORCE_TOTAL_RAM_MB}" =~ ^[0-9]+$ ]] && (( SLICER_FORCE_TOTAL_RAM_MB > 0 )); then
      printf '%s' "${SLICER_FORCE_TOTAL_RAM_MB}"
      return 0
    fi
    err "SLICER_FORCE_TOTAL_RAM_MB must be a positive integer (MiB)."
  fi

  local mem_kb=0 mem_mb=0
  if [[ -r /proc/meminfo ]]; then
    mem_kb="$(awk '/^MemTotal:/ { print $2; exit }' /proc/meminfo 2>/dev/null || echo 0)"
    if [[ "${mem_kb}" =~ ^[0-9]+$ ]] && (( mem_kb > 0 )); then
      mem_mb=$(( mem_kb / 1024 ))
    fi
  fi

  # Respect cgroup v2 or v1 memory limits (common in LXC / containers)
  local cgroup_limit_bytes=""
  if [[ -r /sys/fs/cgroup/memory.max ]]; then
    cgroup_limit_bytes="$(tr -d '[:space:]' < /sys/fs/cgroup/memory.max 2>/dev/null || true)"
  elif [[ -r /sys/fs/cgroup/memory/memory.limit_in_bytes ]]; then
    cgroup_limit_bytes="$(tr -d '[:space:]' < /sys/fs/cgroup/memory/memory.limit_in_bytes 2>/dev/null || true)"
  fi

  if [[ "${cgroup_limit_bytes}" =~ ^[0-9]+$ ]] && (( cgroup_limit_bytes > 0 )); then
    # Ignore huge sentinel values (>= 1 TiB)
    local cgroup_mb=$(( cgroup_limit_bytes / 1048576 ))
    if (( cgroup_mb > 0 && cgroup_mb < 1048576 )); then
      if (( mem_mb == 0 || cgroup_mb < mem_mb )); then
        mem_mb="${cgroup_mb}"
      fi
    fi
  fi

  if (( mem_mb <= 0 )); then
    if [[ "${SLICER_DRY_RUN}" == "true" ]]; then
      mem_mb=4096
      warn "Could not read /proc/meminfo in dry-run environment; assuming ${mem_mb} MiB."
    else
      err "Unable to detect system RAM from /proc/meminfo or cgroup limits."
    fi
  fi

  printf '%s' "${mem_mb}"
}

detect_cpu_cores() {
  if [[ -n "${SLICER_FORCE_CPU_CORES}" ]]; then
    if [[ "${SLICER_FORCE_CPU_CORES}" =~ ^[0-9]+$ ]] && (( SLICER_FORCE_CPU_CORES > 0 )); then
      printf '%s' "${SLICER_FORCE_CPU_CORES}"
      return 0
    fi
    err "SLICER_FORCE_CPU_CORES must be a positive integer."
  fi

  local cores=""
  if command -v nproc >/dev/null 2>&1; then
    cores="$(nproc 2>/dev/null || true)"
  fi
  if [[ ! "${cores}" =~ ^[0-9]+$ || "${cores}" -le 0 ]] && [[ -r /proc/cpuinfo ]]; then
    cores="$(grep -c '^processor' /proc/cpuinfo 2>/dev/null || echo 0)"
  fi
  if [[ ! "${cores}" =~ ^[0-9]+$ || "${cores}" -le 0 ]]; then
    cores=2
  fi
  printf '%s' "${cores}"
}

detect_host_ip() {
  local ip=""
  if command -v ip >/dev/null 2>&1; then
    ip="$(ip route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}' || true)"
  fi
  if [[ -z "${ip}" ]] && command -v hostname >/dev/null 2>&1; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  fi
  if [[ -z "${ip}" ]]; then
    ip="127.0.0.1"
  fi
  printf '%s' "${ip}"
}

detect_short_hostname() {
  local h=""
  h="$(hostname -s 2>/dev/null || hostname 2>/dev/null || echo "slicer-host")"
  h="$(printf '%s' "${h}" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9-' '-' | sed 's/^-*//;s/-*$//')"
  printf '%s' "${h:-slicer-host}"
}

check_port_in_use() {
  local port="$1"
  if command -v ss >/dev/null 2>&1; then
    ss -tlnH 2>/dev/null | awk '{print $4}' | grep -qE "(^|:)${port}$"
    return $?
  elif command -v netstat >/dev/null 2>&1; then
    netstat -tln 2>/dev/null | awk '{print $4}' | grep -qE "(^|:)${port}$"
    return $?
  fi
  return 1
}

check_ports_range_free() {
  local base="$1"
  local count="$2"
  local busy_ports=()
  local i p
  for (( i = 0; i < count; i++ )); do
    p=$(( base + i ))
    if check_port_in_use "${p}"; then
      busy_ports+=("${p}")
    fi
  done
  if (( ${#busy_ports[@]} > 0 )); then
    warn "Port(s) already in use on this host: ${busy_ports[*]}"
    return 1
  fi
  return 0
}

generate_token() {
  local prefix="$1"
  local rand=""
  if command -v openssl >/dev/null 2>&1; then
    rand="$(openssl rand -hex 24)"
  else
    rand="$(od -An -tx1 -N24 /dev/urandom | tr -d ' \n')"
  fi
  printf '%s%s' "${prefix}" "${rand}"
}

# ---------------------------------------------------------------------------
# Pre-flight checks
# ---------------------------------------------------------------------------
ARCH_RAW="$(uname -m 2>/dev/null || echo unknown)"
case "${ARCH_RAW}" in
  x86_64|amd64|aarch64|arm64) ;;
  *)
    if [[ "${SLICER_DRY_RUN}" != "true" ]]; then
      err "Unsupported CPU architecture '${ARCH_RAW}'. Pre-built OrcaSlicer node images support x86_64/amd64 and aarch64/arm64."
    else
      warn "Unrecognized architecture '${ARCH_RAW}' (continuing because --dry-run is active)."
    fi
    ;;
esac

if [[ "${SLICER_DRY_RUN}" != "true" ]]; then
  if [[ "${EUID}" -ne 0 ]]; then
    err "This installer must be run as root (use sudo), or pass --dry-run to generate config only."
  fi
fi

HOST_TOTAL_RAM_MB="$(detect_total_ram_mb)"
HOST_CPU_CORES="$(detect_cpu_cores)"
HOST_IP="$(detect_host_ip)"
HOST_SHORTNAME="$(detect_short_hostname)"

if (( HOST_TOTAL_RAM_MB < 768 )); then
  warn "Host only has ${HOST_TOTAL_RAM_MB} MiB RAM. OrcaSlicer typically needs >= 1024 MiB to slice reliably."
fi

# Check free disk space at parent of install dir
DISK_CHECK_PATH="${SLICER_INSTALL_DIR}"
while [[ ! -d "${DISK_CHECK_PATH}" && "${DISK_CHECK_PATH}" != "/" ]]; do
  DISK_CHECK_PATH="$(dirname "${DISK_CHECK_PATH}")"
done
if command -v df >/dev/null 2>&1; then
  FREE_DISK_MB="$(df -Pm "${DISK_CHECK_PATH}" 2>/dev/null | awk 'NR==2 {print $4}' || echo 0)"
  if [[ "${FREE_DISK_MB}" =~ ^[0-9]+$ ]] && (( FREE_DISK_MB > 0 && FREE_DISK_MB < 3072 )); then
    warn "Low disk space on ${DISK_CHECK_PATH}: ${FREE_DISK_MB} MiB free (the slicer-node image needs ~2.5-3 GiB)."
  fi
fi

# ---------------------------------------------------------------------------
# Compute automatic recommended installation plan
# ---------------------------------------------------------------------------
if (( HOST_TOTAL_RAM_MB < 1536 )); then
  OS_RESERVE_MB=256
else
  OS_RESERVE_MB=$(( HOST_TOTAL_RAM_MB * 15 / 100 ))
  OS_RESERVE_MB="$(clamp_int "${OS_RESERVE_MB}" 512 4096)"
fi

USABLE_RAM_MB=$(( HOST_TOTAL_RAM_MB - OS_RESERVE_MB ))
if (( USABLE_RAM_MB < 512 )); then
  USABLE_RAM_MB=512
fi

if (( USABLE_RAM_MB < 3584 )); then
  REC_COUNT=1
  REC_PER_CONTAINER_MB=$(( (USABLE_RAM_MB / 256) * 256 ))
  if (( USABLE_RAM_MB >= 1024 && REC_PER_CONTAINER_MB < 1024 )); then
    REC_PER_CONTAINER_MB=1024
  elif (( REC_PER_CONTAINER_MB < 512 )); then
    REC_PER_CONTAINER_MB=512
  fi
else
  BY_RAM=$(( USABLE_RAM_MB / 2048 ))
  BY_CPU=$(( HOST_CPU_CORES / 2 ))
  if (( BY_CPU < 1 )); then
    BY_CPU=1
  fi
  REC_COUNT=$(( BY_RAM < BY_CPU ? BY_RAM : BY_CPU ))
  REC_COUNT="$(clamp_int "${REC_COUNT}" 1 8)"
  RAW_PER=$(( USABLE_RAM_MB / REC_COUNT ))
  REC_PER_CONTAINER_MB=$(( (RAW_PER / 256) * 256 ))
  if (( REC_PER_CONTAINER_MB < 1024 )); then
    REC_PER_CONTAINER_MB=1024
  fi
fi

REC_TOTAL_RAM_MB=$(( REC_COUNT * REC_PER_CONTAINER_MB ))
REC_CONC_CPU=$(( HOST_CPU_CORES / REC_COUNT ))
REC_CONC_RAM=$(( REC_PER_CONTAINER_MB / 1024 ))
(( REC_CONC_RAM < 1 )) && REC_CONC_RAM=1
REC_CONC_CAP=4
if (( HOST_TOTAL_RAM_MB <= 4096 )); then
  REC_CONC_CAP=2
fi
REC_CONCURRENCY="$(clamp_int $(( REC_CONC_CPU < REC_CONC_RAM ? REC_CONC_CPU : REC_CONC_RAM )) 1 "${REC_CONC_CAP}")"
REC_BASE_PORT=8090
REC_PREFIX="${HOST_SHORTNAME}-slicer"

# ---------------------------------------------------------------------------
# Display detected hardware & recommended installation suggestion
# ---------------------------------------------------------------------------
cat <<EOF

===========================================================================
  Print-Web Remote Slicer Node Installer
===========================================================================
  Detected Host Specs:
    Architecture:       ${ARCH_RAW}
    CPU Cores:          ${HOST_CPU_CORES}
    Total Host RAM:     $(format_ram_human "${HOST_TOTAL_RAM_MB}")
    Primary Host IP:    ${HOST_IP}
    Install Directory:  ${SLICER_INSTALL_DIR}

  Recommended Configuration:
    Containers:         ${REC_COUNT}
    RAM per Container:  $(format_ram_human "${REC_PER_CONTAINER_MB}")
    Total Slicer RAM:   $(format_ram_human "${REC_TOTAL_RAM_MB}") (leaves $(( HOST_TOTAL_RAM_MB - REC_TOTAL_RAM_MB )) MiB for OS)
    Concurrency/Node:   ${REC_CONCURRENCY} slice(s) in parallel
    Host Ports:         ${REC_BASE_PORT}..$(( REC_BASE_PORT + REC_COUNT - 1 ))
    Node Name Prefix:   ${REC_PREFIX}
===========================================================================
EOF

# ---------------------------------------------------------------------------
# Configuration wizard: Recommended vs Manual
# ---------------------------------------------------------------------------
CHOSEN_TOTAL_RAM_MB=""
CHOSEN_COUNT=""
CHOSEN_PER_CONTAINER_MB=""
CHOSEN_CONCURRENCY=""
CHOSEN_BASE_PORT=""
CHOSEN_PREFIX=""
CHOSEN_AUTH_MODE=""
CHOSEN_SERVER_URL=""
CHOSEN_ENROLL_TOKEN=""
CHOSEN_ADVERTISE_HOST=""
CHOSEN_STATIC_TOKEN=""

configure_sizing_recommended() {
  CHOSEN_COUNT="${REC_COUNT}"
  CHOSEN_PER_CONTAINER_MB="${REC_PER_CONTAINER_MB}"
  CHOSEN_TOTAL_RAM_MB="${REC_TOTAL_RAM_MB}"
  CHOSEN_CONCURRENCY="${REC_CONCURRENCY}"
  CHOSEN_BASE_PORT="${REC_BASE_PORT}"
  CHOSEN_PREFIX="${REC_PREFIX}"

  # Still honor explicit env overrides if provided in non-interactive mode
  if [[ -n "${SLICER_CONTAINER_COUNT}" ]]; then
    CHOSEN_COUNT="${SLICER_CONTAINER_COUNT}"
  fi
  if [[ -n "${SLICER_TOTAL_RAM_MB}" ]]; then
    CHOSEN_TOTAL_RAM_MB="${SLICER_TOTAL_RAM_MB}"
  fi
  if [[ -n "${SLICER_RAM_PER_CONTAINER_MB}" ]]; then
    CHOSEN_PER_CONTAINER_MB="${SLICER_RAM_PER_CONTAINER_MB}"
    CHOSEN_TOTAL_RAM_MB=$(( CHOSEN_COUNT * CHOSEN_PER_CONTAINER_MB ))
  elif [[ -n "${SLICER_TOTAL_RAM_MB}" || -n "${SLICER_CONTAINER_COUNT}" ]]; then
    CHOSEN_PER_CONTAINER_MB=$(( CHOSEN_TOTAL_RAM_MB / CHOSEN_COUNT ))
    CHOSEN_TOTAL_RAM_MB=$(( CHOSEN_COUNT * CHOSEN_PER_CONTAINER_MB ))
  fi
  if [[ -n "${SLICER_CONCURRENCY}" ]]; then
    CHOSEN_CONCURRENCY="${SLICER_CONCURRENCY}"
  fi
  if [[ -n "${SLICER_BASE_PORT}" ]]; then
    CHOSEN_BASE_PORT="${SLICER_BASE_PORT}"
  fi
  if [[ -n "${SLICER_NODE_PREFIX}" ]]; then
    CHOSEN_PREFIX="${SLICER_NODE_PREFIX}"
  fi
}

configure_sizing_manual() {
  echo ""
  log "Entering manual configuration..."

  local max_budget_mb=$(( HOST_TOTAL_RAM_MB - 256 ))
  if (( max_budget_mb < 512 )); then
    max_budget_mb="${HOST_TOTAL_RAM_MB}"
  fi

  # 1. Total RAM budget
  while true; do
    ask_ram_mb "1) How much total RAM should remote slicing use?" "${REC_TOTAL_RAM_MB}" 512 "${max_budget_mb}" CHOSEN_TOTAL_RAM_MB
    local remaining_os_mb=$(( HOST_TOTAL_RAM_MB - CHOSEN_TOTAL_RAM_MB ))
    if (( CHOSEN_TOTAL_RAM_MB < 1024 )); then
      warn "Allocating less than 1024 MiB may cause OrcaSlicer out-of-memory failures on complex models."
      if ! ask_yes_no "Continue with ${CHOSEN_TOTAL_RAM_MB} MiB?" "n"; then
        continue
      fi
    fi
    if (( remaining_os_mb < 512 )); then
      warn "Only ${remaining_os_mb} MiB will remain for the host OS and Docker."
      if ! ask_yes_no "Are you sure you want to leave only ${remaining_os_mb} MiB for the OS?" "n"; then
        continue
      fi
    fi
    break
  done

  # 2. Container count
  local max_feasible_containers=$(( CHOSEN_TOTAL_RAM_MB / 512 ))
  if (( max_feasible_containers > 32 )); then
    max_feasible_containers=32
  fi
  if (( max_feasible_containers < 1 )); then
    max_feasible_containers=1
  fi
  local default_cnt="${REC_COUNT}"
  if (( default_cnt > max_feasible_containers )); then
    default_cnt="${max_feasible_containers}"
  fi

  while true; do
    ask_int "2) How many slicer node containers should be created? (1-${max_feasible_containers})" "${default_cnt}" 1 32 CHOSEN_COUNT
    if (( CHOSEN_TOTAL_RAM_MB / CHOSEN_COUNT < 512 )); then
      warn "${CHOSEN_COUNT} containers in ${CHOSEN_TOTAL_RAM_MB} MiB leaves only $(( CHOSEN_TOTAL_RAM_MB / CHOSEN_COUNT )) MiB per container (minimum is 512 MiB; max containers for this RAM is ${max_feasible_containers})."
      continue
    fi
    break
  done

  # 3. RAM per container (prompted explicitly when count > 1)
  if (( CHOSEN_COUNT > 1 )); then
    local default_per_mb=$(( CHOSEN_TOTAL_RAM_MB / CHOSEN_COUNT ))
    local max_per_mb=$(( max_budget_mb / CHOSEN_COUNT ))
    while true; do
      ask_ram_mb "3) How much RAM per container? (${CHOSEN_COUNT} containers)" "${default_per_mb}" 512 "${max_budget_mb}" CHOSEN_PER_CONTAINER_MB
      local combined_mb=$(( CHOSEN_COUNT * CHOSEN_PER_CONTAINER_MB ))
      if (( combined_mb > max_budget_mb )); then
        warn "${CHOSEN_COUNT} x ${CHOSEN_PER_CONTAINER_MB} MiB = ${combined_mb} MiB exceeds safe host limit (${max_budget_mb} MiB; max ${max_per_mb} MiB/container)."
        continue
      fi
      if (( combined_mb > CHOSEN_TOTAL_RAM_MB )); then
        warn "${CHOSEN_COUNT} x ${CHOSEN_PER_CONTAINER_MB} MiB = ${combined_mb} MiB exceeds your earlier budget of ${CHOSEN_TOTAL_RAM_MB} MiB."
        if ask_yes_no "Raise total RAM budget to ${combined_mb} MiB (leaving $(( HOST_TOTAL_RAM_MB - combined_mb )) MiB for OS)?" "y"; then
          CHOSEN_TOTAL_RAM_MB="${combined_mb}"
          break
        fi
        continue
      fi
      if (( CHOSEN_PER_CONTAINER_MB < 1024 )); then
        warn "${CHOSEN_PER_CONTAINER_MB} MiB per container is below 1024 MiB; complex STL/3MF slicing may OOM."
        if ! ask_yes_no "Continue with ${CHOSEN_PER_CONTAINER_MB} MiB per container?" "n"; then
          continue
        fi
      fi
      CHOSEN_TOTAL_RAM_MB="${combined_mb}"
      break
    done
  else
    CHOSEN_PER_CONTAINER_MB="${CHOSEN_TOTAL_RAM_MB}"
    log "Single container selected — assigning full ${CHOSEN_PER_CONTAINER_MB} MiB to it."
  fi

  # 4. Concurrency per container
  local default_conc
  default_conc="$(clamp_int $(( HOST_CPU_CORES / CHOSEN_COUNT )) 1 4)"
  ask_int "4) Max concurrent slices per container (1-16)" "${default_conc}" 1 16 CHOSEN_CONCURRENCY

  # 5. Base host port + conflict check
  local max_base_port=$(( 65536 - CHOSEN_COUNT ))
  while true; do
    ask_int "5) Starting host port (will map ${CHOSEN_COUNT} port(s) starting here)" "${REC_BASE_PORT}" 1024 "${max_base_port}" CHOSEN_BASE_PORT
    if [[ "${SLICER_DRY_RUN}" != "true" ]] && ! check_ports_range_free "${CHOSEN_BASE_PORT}" "${CHOSEN_COUNT}"; then
      if ask_yes_no "Choose a different starting port?" "y"; then
        continue
      fi
    fi
    break
  done

  # 6. Node name prefix
  while true; do
    ask_string "6) Node name prefix (containers named <prefix>-1 .. <prefix>-${CHOSEN_COUNT})" "${REC_PREFIX}" "false" CHOSEN_PREFIX
    if [[ ! "${CHOSEN_PREFIX}" =~ ^[a-z0-9][a-z0-9_-]{0,30}$ ]]; then
      warn "Prefix must start with lowercase letter/digit and use only a-z, 0-9, '-', '_' (max 31 chars)."
      continue
    fi
    break
  done
}

configure_auth_and_onboarding() {
  echo ""
  log "Configure server connection & authentication:"

  if [[ -n "${SLICER_AUTH_MODE}" ]]; then
    case "${SLICER_AUTH_MODE,,}" in
      enroll|1) CHOSEN_AUTH_MODE="enroll" ;;
      static|2) CHOSEN_AUTH_MODE="static" ;;
      *) err "Invalid SLICER_AUTH_MODE '${SLICER_AUTH_MODE}' (expected 'enroll' or 'static')." ;;
    esac
  elif [[ "${INTERACTIVE}" != "true" ]]; then
    if [[ -n "${PRINT_WEB_SERVER_URL}" && -n "${SLICER_NODE_ENROLLMENT_TOKEN}" ]]; then
      CHOSEN_AUTH_MODE="enroll"
    else
      CHOSEN_AUTH_MODE="static"
    fi
  else
    cat <<'EOF'
  Choose how these slicer node(s) authenticate with Print-Web:
    [1] Auto-enroll with Print-Web server (recommended if you have an Enrollment Token)
    [2] Static Bearer token (auto-generated or custom; add URL + token in Print-Web Admin)
EOF
    local mode_choice=""
    while true; do
      read_prompt_line "Select authentication mode [1/2] (default 1): " mode_choice
      mode_choice="${mode_choice:-1}"
      case "${mode_choice}" in
        1|enroll) CHOSEN_AUTH_MODE="enroll"; break ;;
        2|static) CHOSEN_AUTH_MODE="static"; break ;;
        *) warn "Please enter 1 or 2." ;;
      esac
    done
  fi

  if [[ "${CHOSEN_AUTH_MODE}" == "enroll" ]]; then
    if [[ -n "${PRINT_WEB_SERVER_URL}" ]]; then
      CHOSEN_SERVER_URL="${PRINT_WEB_SERVER_URL%/}"
    elif [[ "${INTERACTIVE}" != "true" ]]; then
      err "PRINT_WEB_SERVER_URL is required in non-interactive enroll mode."
    else
      while true; do
        ask_string "Print-Web server URL (e.g. https://printweb.example.edu or http://10.0.1.10:8000)" "" "false" CHOSEN_SERVER_URL
        CHOSEN_SERVER_URL="${CHOSEN_SERVER_URL%/}"
        if [[ ! "${CHOSEN_SERVER_URL}" =~ ^https?://[^[:space:]]+$ ]]; then
          warn "URL must start with http:// or https:// and contain no spaces."
          continue
        fi
        if [[ "${SLICER_DRY_RUN}" != "true" ]] && command -v curl >/dev/null 2>&1; then
          if curl -fsS --max-time 5 "${CHOSEN_SERVER_URL}/api/health" >/dev/null 2>&1; then
            log "Verified Print-Web server health at ${CHOSEN_SERVER_URL}/api/health"
          else
            warn "Could not reach ${CHOSEN_SERVER_URL}/api/health right now (maybe server is not started yet or firewall blocks)."
            if ! ask_yes_no "Keep this URL anyway?" "y"; then
              continue
            fi
          fi
        fi
        break
      done
    fi

    if [[ -n "${SLICER_NODE_ENROLLMENT_TOKEN}" ]]; then
      CHOSEN_ENROLL_TOKEN="${SLICER_NODE_ENROLLMENT_TOKEN}"
    elif [[ "${INTERACTIVE}" != "true" ]]; then
      err "SLICER_NODE_ENROLLMENT_TOKEN is required in non-interactive enroll mode."
    else
      ask_string "Enrollment token (from Admin -> Settings -> Remote Slicers)" "" "false" CHOSEN_ENROLL_TOKEN
    fi

    if [[ -n "${SLICER_ADVERTISE_HOST}" ]]; then
      CHOSEN_ADVERTISE_HOST="${SLICER_ADVERTISE_HOST}"
    elif [[ "${INTERACTIVE}" != "true" ]]; then
      CHOSEN_ADVERTISE_HOST="${HOST_SHORTNAME}.local"
    else
      ask_string "Host/IP of THIS machine reachable by Print-Web server (IP: ${HOST_IP})" "${HOST_SHORTNAME}.local" "false" CHOSEN_ADVERTISE_HOST
    fi
    CHOSEN_ADVERTISE_HOST="${CHOSEN_ADVERTISE_HOST#http://}"
    CHOSEN_ADVERTISE_HOST="${CHOSEN_ADVERTISE_HOST#https://}"
    CHOSEN_ADVERTISE_HOST="${CHOSEN_ADVERTISE_HOST%%/*}"
    CHOSEN_STATIC_TOKEN=""
  else
    CHOSEN_SERVER_URL=""
    CHOSEN_ENROLL_TOKEN=""
    CHOSEN_ADVERTISE_HOST="${HOST_IP}"
    if [[ -n "${SLICER_STATIC_TOKEN}" ]]; then
      CHOSEN_STATIC_TOKEN="${SLICER_STATIC_TOKEN}"
    elif [[ "${INTERACTIVE}" != "true" ]]; then
      CHOSEN_STATIC_TOKEN=""
    else
      if ask_yes_no "Auto-generate unique strong Bearer tokens per container?" "y"; then
        CHOSEN_STATIC_TOKEN=""
      else
        ask_string "Enter custom static Bearer token (shared across containers)" "" "false" CHOSEN_STATIC_TOKEN
      fi
    fi
  fi
}

run_configuration_wizard() {
  while true; do
    if [[ "${INTERACTIVE}" != "true" ]]; then
      log "Running non-interactively with recommended sizing (or env overrides)."
      configure_sizing_recommended
    else
      echo ""
      local choice=""
      while true; do
        read_prompt_line "Use recommended configuration? [Y]es (recommended) / [m]anual setup: " choice
        case "${choice,,}" in
          ""|y|yes|r|rec|recommended)
            configure_sizing_recommended
            break
            ;;
          m|manual|n|no)
            configure_sizing_manual
            break
            ;;
          *)
            warn "Please press Enter / 'y' for recommended, or 'm' for manual configuration."
            ;;
        esac
      done
    fi

    configure_auth_and_onboarding

    # Proportional shm/tmpfs sizing to prevent container OOM traps
    local shm_mb tmpfs_mb max_safe_tmpfs
    shm_mb="$(clamp_int $(( CHOSEN_PER_CONTAINER_MB / 4 )) 128 512)"
    tmpfs_mb="$(clamp_int $(( CHOSEN_PER_CONTAINER_MB / 2 )) 256 1024)"
    max_safe_tmpfs=$(( CHOSEN_PER_CONTAINER_MB - 256 ))
    if (( max_safe_tmpfs < 256 )); then
      max_safe_tmpfs=256
    fi
    if (( tmpfs_mb > max_safe_tmpfs )); then
      tmpfs_mb="${max_safe_tmpfs}"
    fi
    CHOSEN_SHM_MB="${shm_mb}"
    CHOSEN_TMPFS_MB="${tmpfs_mb}"

    cat <<EOF

---------------------------------------------------------------------------
  Installation Summary
---------------------------------------------------------------------------
  Install Directory:     ${SLICER_INSTALL_DIR}
  Image:                 ${SLICER_IMAGE}:${SLICER_IMAGE_TAG}
  Container Count:       ${CHOSEN_COUNT}
  RAM per Container:     ${CHOSEN_PER_CONTAINER_MB}m (shm_size: ${CHOSEN_SHM_MB}m, /tmp tmpfs: ${CHOSEN_TMPFS_MB}m)
  Total Slicer RAM:      ${CHOSEN_TOTAL_RAM_MB} MiB / ${HOST_TOTAL_RAM_MB} MiB host total
  Concurrency/Container: ${CHOSEN_CONCURRENCY}
  Host Ports:            ${CHOSEN_BASE_PORT}..$(( CHOSEN_BASE_PORT + CHOSEN_COUNT - 1 ))
  Node Name Prefix:      ${CHOSEN_PREFIX}
  Auth Mode:             ${CHOSEN_AUTH_MODE}
EOF
    if [[ "${CHOSEN_AUTH_MODE}" == "enroll" ]]; then
      cat <<EOF
  Print-Web Server:      ${CHOSEN_SERVER_URL}
  Advertise Host:        ${CHOSEN_ADVERTISE_HOST}
EOF
    fi
    echo "---------------------------------------------------------------------------"

    if [[ "${INTERACTIVE}" != "true" ]]; then
      break
    fi

    if ask_yes_no "Proceed with this configuration?" "y"; then
      break
    fi
    warn "Restarting configuration wizard..."
  done
}

run_configuration_wizard

# ---------------------------------------------------------------------------
# Pre-flight Docker & host packages (skipped in --dry-run)
# ---------------------------------------------------------------------------
install_prerequisites_and_docker() {
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    local missing=()
    command -v curl >/dev/null 2>&1 || missing+=(curl)
    command -v openssl >/dev/null 2>&1 || missing+=(openssl)
    command -v avahi-daemon >/dev/null 2>&1 || missing+=(avahi-daemon)
    [[ -f /etc/ssl/certs/ca-certificates.crt ]] || missing+=(ca-certificates)
    if (( ${#missing[@]} > 0 )); then
      log "Installing host prerequisites (${missing[*]})..."
      apt-get update -y
      apt-get install -y --no-install-recommends "${missing[@]}"
    fi
  elif command -v dnf >/dev/null 2>&1; then
    local missing=()
    command -v curl >/dev/null 2>&1 || missing+=(curl)
    command -v openssl >/dev/null 2>&1 || missing+=(openssl)
    command -v avahi-daemon >/dev/null 2>&1 || missing+=(avahi)
    if (( ${#missing[@]} > 0 )); then
      dnf install -y "${missing[@]}" ca-certificates
    fi
  fi

  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    log "Docker ($(docker --version)) and Docker Compose ($(docker compose version --short)) already installed."
  else
    log "Installing Docker Engine and Docker Compose plugin..."
    if command -v apt-get >/dev/null 2>&1; then
      # shellcheck disable=SC1091
      source /etc/os-release
      local distro_id="${ID:-debian}"
      local codename="${VERSION_CODENAME:-}"
      case "${distro_id}" in
        debian|ubuntu) ;;
        raspbian) distro_id="debian" ;;
        *)
          warn "Unrecognized distro '${distro_id}'; falling back to 'debian' Docker repo."
          distro_id="debian"
          ;;
      esac
      [[ -n "${codename}" ]] || err "Unable to determine OS codename from /etc/os-release."
      apt-get update -y
      apt-get install -y --no-install-recommends ca-certificates curl gnupg
      install -m 0755 -d /etc/apt/keyrings
      curl -fsSL "https://download.docker.com/linux/${distro_id}/gpg" -o /etc/apt/keyrings/docker.asc
      chmod a+r /etc/apt/keyrings/docker.asc
      local deb_arch
      deb_arch="$(dpkg --print-architecture)"
      cat > /etc/apt/sources.list.d/docker.list <<EOF
deb [arch=${deb_arch} signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/${distro_id} ${codename} stable
EOF
      apt-get update -y
      apt-get install -y --no-install-recommends docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    elif command -v dnf >/dev/null 2>&1; then
      dnf -y install dnf-plugins-core
      dnf config-manager --add-repo https://download.docker.com/linux/fedora/docker-ce.repo 2>/dev/null || \
        dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
      dnf -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    else
      err "Neither apt-get nor dnf found. Please install Docker Engine and Docker Compose v2 manually and re-run."
    fi
  fi

  if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
    systemctl enable --now avahi-daemon || true
    systemctl enable --now docker || true
  fi

  local docker_ok=0
  for _ in 1 2 3 4 5; do
    if docker info >/dev/null 2>&1; then
      docker_ok=1
      break
    fi
    sleep 2
  done
  if (( docker_ok != 1 )); then
    err "Docker daemon is not responding. Check 'systemctl status docker' or start Docker and retry."
  fi
}

if [[ "${SLICER_DRY_RUN}" != "true" ]]; then
  install_prerequisites_and_docker
fi

# ---------------------------------------------------------------------------
# Generate atomic .env and docker-compose.yml in SLICER_INSTALL_DIR
# ---------------------------------------------------------------------------
mkdir -p "${SLICER_INSTALL_DIR}"
ENV_FILE="${SLICER_INSTALL_DIR}/.env"
COMPOSE_FILE="${SLICER_INSTALL_DIR}/docker-compose.yml"
BACKUP_TS="$(date +%Y%m%d%H%M%S 2>/dev/null || echo backup)"

if [[ -f "${ENV_FILE}" ]]; then
  cp "${ENV_FILE}" "${ENV_FILE}.bak.${BACKUP_TS}"
fi
if [[ -f "${COMPOSE_FILE}" ]]; then
  cp "${COMPOSE_FILE}" "${COMPOSE_FILE}.bak.${BACKUP_TS}"
fi

# Prepare per-node tokens for static mode
declare -a NODE_TOKENS=()
if [[ "${CHOSEN_AUTH_MODE}" == "static" ]]; then
  for (( i = 1; i <= CHOSEN_COUNT; i++ )); do
    if [[ -n "${CHOSEN_STATIC_TOKEN}" ]]; then
      NODE_TOKENS[i]="${CHOSEN_STATIC_TOKEN}"
    else
      NODE_TOKENS[i]="$(generate_token "pwsn_")"
    fi
  done
fi

ENV_TMP="${ENV_FILE}.tmp.$$"
COMPOSE_TMP="${COMPOSE_FILE}.tmp.$$"

{
  cat <<EOF
# Print-Web Remote Slicer Node Stack
# Generated by slicer-node/install.sh

PRINT_WEB_SLICER_NODE_IMAGE=${SLICER_IMAGE}
PRINT_WEB_IMAGE_TAG=${SLICER_IMAGE_TAG}
SLICER_NODE_MODE=orcaslicer
SLICER_NODE_MAX_CONCURRENCY=${CHOSEN_CONCURRENCY}
SLICER_NODE_DEFAULT_TIMEOUT=180
SLICER_NODE_MAX_UPLOAD_MB=200
SLICER_NODE_SHM_SIZE=${CHOSEN_SHM_MB}m
SLICER_NODE_TMPFS_SIZE=${CHOSEN_TMPFS_MB}m
SLICER_NODE_MEM_LIMIT=${CHOSEN_PER_CONTAINER_MB}m
SLICER_AUTH_MODE=${CHOSEN_AUTH_MODE}
EOF
  if [[ "${CHOSEN_AUTH_MODE}" == "enroll" ]]; then
    cat <<EOF
PRINT_WEB_SERVER_URL=${CHOSEN_SERVER_URL}
SLICER_NODE_ENROLLMENT_TOKEN=${CHOSEN_ENROLL_TOKEN}
SLICER_NODE_HEARTBEAT_SECONDS=30
EOF
  else
    for (( i = 1; i <= CHOSEN_COUNT; i++ )); do
      printf 'SLICER_NODE_%d_API_TOKEN=%s\n' "${i}" "${NODE_TOKENS[i]}"
    done
  fi
} > "${ENV_TMP}"
chmod 600 "${ENV_TMP}"
mv -f "${ENV_TMP}" "${ENV_FILE}"

{
  printf 'services:\n'
  for (( i = 1; i <= CHOSEN_COUNT; i++ )); do
    svc="slicer-node-${i}"
    node_name="${CHOSEN_PREFIX}-${i}"
    port=$(( CHOSEN_BASE_PORT + i - 1 ))
    vol="slicer_node_${i}_state"
    cat <<EOF
  ${svc}:
    image: \${PRINT_WEB_SLICER_NODE_IMAGE:-${SLICER_IMAGE}}:\${PRINT_WEB_IMAGE_TAG:-${SLICER_IMAGE_TAG}}
    restart: unless-stopped
    init: true
    mem_limit: \${SLICER_NODE_MEM_LIMIT:-${CHOSEN_PER_CONTAINER_MB}m}
    shm_size: \${SLICER_NODE_SHM_SIZE:-${CHOSEN_SHM_MB}m}
    tmpfs:
      - /tmp:size=\${SLICER_NODE_TMPFS_SIZE:-${CHOSEN_TMPFS_MB}m},mode=1777
    stop_grace_period: 60s
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL
    environment:
      SLICER_NODE_NAME: "${node_name}"
      SLICER_NODE_MODE: "\${SLICER_NODE_MODE:-orcaslicer}"
      SLICER_NODE_MAX_CONCURRENCY: "\${SLICER_NODE_MAX_CONCURRENCY:-${CHOSEN_CONCURRENCY}}"
      SLICER_NODE_DEFAULT_TIMEOUT: "\${SLICER_NODE_DEFAULT_TIMEOUT:-180}"
      SLICER_NODE_MAX_UPLOAD_MB: "\${SLICER_NODE_MAX_UPLOAD_MB:-200}"
      ORCA_CLI_PATH: "/usr/local/bin/orca-slicer-headless"
EOF
    if [[ "${CHOSEN_AUTH_MODE}" == "enroll" ]]; then
      cat <<EOF
      PRINT_WEB_SERVER_URL: "\${PRINT_WEB_SERVER_URL}"
      SLICER_NODE_ENROLLMENT_TOKEN: "\${SLICER_NODE_ENROLLMENT_TOKEN}"
      SLICER_NODE_ADVERTISE_URL: "http://${CHOSEN_ADVERTISE_HOST}:${port}"
      SLICER_NODE_PRIORITY: "100"
      SLICER_NODE_HEARTBEAT_SECONDS: "\${SLICER_NODE_HEARTBEAT_SECONDS:-30}"
      SLICER_NODE_TOKEN_FILE: "/var/lib/slicer-node/api_token"
EOF
    else
      cat <<EOF
      SLICER_NODE_API_TOKEN: "\${SLICER_NODE_${i}_API_TOKEN}"
EOF
    fi
    cat <<EOF
    volumes:
      - ${vol}:/var/lib/slicer-node
      - /run/avahi-daemon:/run/avahi-daemon
    ports:
      - "${port}:8090"
    logging:
      driver: json-file
      options:
        max-size: "20m"
        max-file: "5"
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:8090/health"]
      interval: 15s
      timeout: 5s
      start_period: 15s
      retries: 5
EOF
  done
  printf '\nvolumes:\n'
  for (( i = 1; i <= CHOSEN_COUNT; i++ )); do
    printf '  slicer_node_%d_state:\n' "${i}"
  done
} > "${COMPOSE_TMP}"
mv -f "${COMPOSE_TMP}" "${COMPOSE_FILE}"

log "Generated ${ENV_FILE} and ${COMPOSE_FILE} (${CHOSEN_COUNT} container(s), ${CHOSEN_PER_CONTAINER_MB}m each)."

if [[ "${SLICER_DRY_RUN}" == "true" ]]; then
  log "--dry-run complete. Inspect ${COMPOSE_FILE} and ${ENV_FILE}."
  exit 0
fi

# ---------------------------------------------------------------------------
# Pull image, start stack, and verify every container health endpoint
# ---------------------------------------------------------------------------
if [[ -n "${GITHUB_TOKEN}" ]]; then
  log "Logging in to ghcr.io..."
  printf '%s' "${GITHUB_TOKEN}" | docker login ghcr.io -u "${GITHUB_ACTOR:-x-access-token}" --password-stdin >/dev/null
fi

log "Pulling ${SLICER_IMAGE}:${SLICER_IMAGE_TAG}..."
if ! (cd "${SLICER_INSTALL_DIR}" && docker compose pull); then
  if [[ "${SLICER_IMAGE_TAG}" == v* ]]; then
    FALLBACK_TAG="${SLICER_IMAGE_TAG#v}"
    warn "Pull failed for tag '${SLICER_IMAGE_TAG}'; retrying with '${FALLBACK_TAG}'..."
    sed -i -E "s|^PRINT_WEB_IMAGE_TAG=.*|PRINT_WEB_IMAGE_TAG=${FALLBACK_TAG}|" "${ENV_FILE}"
    (cd "${SLICER_INSTALL_DIR}" && docker compose pull)
  else
    err "Failed to pull Docker image ${SLICER_IMAGE}:${SLICER_IMAGE_TAG}. Verify the image tag exists on GHCR (ghcr.io/yashthebabydragon/print-web-slicer-node) or set GITHUB_TOKEN if the package is private."
  fi
fi

log "Starting ${CHOSEN_COUNT} remote slicer node container(s)..."
(cd "${SLICER_INSTALL_DIR}" && docker compose up -d --no-build --remove-orphans)

log "Waiting for all ${CHOSEN_COUNT} slicer node(s) to become healthy..."
for (( i = 1; i <= CHOSEN_COUNT; i++ )); do
  port=$(( CHOSEN_BASE_PORT + i - 1 ))
  svc="slicer-node-${i}"
  url="http://127.0.0.1:${port}/health"
  ok=0
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 3 "${url}" >/dev/null 2>&1; then
      ok=1
      break
    fi
    sleep 2
  done
  if (( ok != 1 )); then
    warn "Health check failed for ${svc} (${url}). Recent logs:"
    (cd "${SLICER_INSTALL_DIR}" && docker compose logs --tail=40 "${svc}") >&2 || true
    err "Container ${svc} did not become healthy within 60s."
  fi
  log "  ${svc} healthy at ${url}"
done

# ---------------------------------------------------------------------------
# Post-install summary
# ---------------------------------------------------------------------------
cat <<EOF

===========================================================================
  Print-Web Remote Slicer Node(s) installed successfully!
===========================================================================
  Install dir:   ${SLICER_INSTALL_DIR}
  Containers:    ${CHOSEN_COUNT} (${CHOSEN_PER_CONTAINER_MB}m RAM, ${CHOSEN_CONCURRENCY} concurrent slices each)
  Auth mode:     ${CHOSEN_AUTH_MODE}
EOF

if [[ "${CHOSEN_AUTH_MODE}" == "enroll" ]]; then
  cat <<EOF
  Server URL:    ${CHOSEN_SERVER_URL}

  Registered Nodes (check Admin -> Settings -> Remote Slicers):
EOF
  for (( i = 1; i <= CHOSEN_COUNT; i++ )); do
    port=$(( CHOSEN_BASE_PORT + i - 1 ))
    printf '    - %s-%d -> http://%s:%d\n' "${CHOSEN_PREFIX}" "${i}" "${CHOSEN_ADVERTISE_HOST}" "${port}"
  done
else
  cat <<EOF

  Add these node(s) in Print-Web Admin -> Settings -> Remote Slicers:
EOF
  for (( i = 1; i <= CHOSEN_COUNT; i++ )); do
    port=$(( CHOSEN_BASE_PORT + i - 1 ))
    printf '    - Name: %s-%d | URL: http://%s:%d | Token: %s\n' \
      "${CHOSEN_PREFIX}" "${i}" "${HOST_IP}" "${port}" "${NODE_TOKENS[i]}"
  done
fi

cat <<EOF

  Useful commands:
    cd ${SLICER_INSTALL_DIR} && docker compose ps
    cd ${SLICER_INSTALL_DIR} && docker compose logs -f
    cd ${SLICER_INSTALL_DIR} && docker compose pull && docker compose up -d
===========================================================================
EOF
