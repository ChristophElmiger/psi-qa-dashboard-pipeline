#!/usr/bin/env bash
set -euo pipefail

USER_CONFIG_DIR="${HOME}/.config"
CPTOPS_DIR="${USER_CONFIG_DIR}/cpt-ops"
SYSTEMD_USER_DIR="${USER_CONFIG_DIR}/systemd/user"

UNITS=(
  "cpt-ops-dashboard.service"
  "cpt-ops-ingest.service"
  "cpt-ops-ingest.timer"
  "cpt-ops-pull-images.service"
  "cpt-ops-pull-images.timer"
)

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
need_cmd() { command -v "$1" >/dev/null 2>&1 || die "Missing required command: $1"; }

main() {
  need_cmd systemctl
  need_cmd podman

  say "[1/5] Stop timers/services (ignore failures)"
  systemctl --user stop cpt-ops-ingest.timer cpt-ops-pull-images.timer 2>/dev/null || true
  systemctl --user stop cpt-ops-dashboard.service 2>/dev/null || true

  say "[2/5] Disable units (ignore failures)"
  systemctl --user disable cpt-ops-ingest.timer cpt-ops-pull-images.timer 2>/dev/null || true
  systemctl --user disable cpt-ops-dashboard.service 2>/dev/null || true

  say "[3/5] Remove CPT-OPS containers (ignore failures)"
  podman rm -f cpt-ops-dashboard 2>/dev/null || true
  podman rm -f cpt-ops-ingest 2>/dev/null || true

  say "[4/5] Remove unit files"
  for u in "${UNITS[@]}"; do
    rm -f "${SYSTEMD_USER_DIR}/${u}" || true
  done

  say "[5/5] Reload systemd user daemon"
  systemctl --user daemon-reload || true
  systemctl --user reset-failed || true

  say ""
  say "Done."
  say "Note: env/scripts under ${CPTOPS_DIR} were NOT deleted."
  say "If you want a full wipe:"
  say "  rm -rf ${CPTOPS_DIR}"
  say ""
  say "Optional: prune old CPT-OPS images:"
  say "  ${CPTOPS_DIR}/bin/podman-prune-cpt-ops.sh"
}

main "$@"
