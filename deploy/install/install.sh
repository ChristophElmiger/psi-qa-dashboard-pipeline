#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"

USER_CONFIG_DIR="${HOME}/.config"
CPTOPS_DIR="${USER_CONFIG_DIR}/cpt-ops"
SYSTEMD_USER_DIR="${USER_CONFIG_DIR}/systemd/user"

ENV_EXAMPLE_SRC="${DEPLOY_DIR}/env/cpt-ops-config.env.example"
ENV_DST="${CPTOPS_DIR}/cpt-ops-config.env"

BIN_SRC_DIR="${DEPLOY_DIR}/bin"
BIN_DST_DIR="${CPTOPS_DIR}/bin"

UNITS_SRC_DIR="${DEPLOY_DIR}/systemd/user"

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
  need_cmd install

  say "[1/6] Creating config directories"
  install -d -m 700 "${CPTOPS_DIR}"
  install -d -m 700 "${BIN_DST_DIR}"
  install -d -m 700 "${SYSTEMD_USER_DIR}"

  say "[2/6] Installing helper scripts"
  for f in "${BIN_SRC_DIR}"/*.sh; do
    [[ -e "$f" ]] || continue
    install -m 700 "$f" "${BIN_DST_DIR}/$(basename "$f")"
  done

  say "[3/6] Installing systemd user units"
  for u in "${UNITS[@]}"; do
    [[ -f "${UNITS_SRC_DIR}/${u}" ]] || die "Unit missing in repo: ${UNITS_SRC_DIR}/${u}"
    install -m 644 "${UNITS_SRC_DIR}/${u}" "${SYSTEMD_USER_DIR}/${u}"
  done

  say "[4/6] Installing env file (if not present)"
  if [[ ! -f "${ENV_DST}" ]]; then
    [[ -f "${ENV_EXAMPLE_SRC}" ]] || die "Env example missing: ${ENV_EXAMPLE_SRC}"
    install -m 600 "${ENV_EXAMPLE_SRC}" "${ENV_DST}"
    say "  -> Created: ${ENV_DST}"
    say "  -> IMPORTANT: edit this file and set REGISTRY_USER/REGISTRY_TOKEN/REGISTRY_TAG/etc before starting services."
  else
    chmod 600 "${ENV_DST}" || true
    say "  -> Exists: ${ENV_DST} (kept)"
  fi

  say "[5/6] Reloading systemd user daemon"
  systemctl --user daemon-reload

  say "[6/6] Enabling ingest timer + dashboard (pull timer is OPTIONAL)"
  systemctl --user enable --now cpt-ops-ingest.timer
  systemctl --user enable --now cpt-ops-dashboard.service

  say ""
  say "Done."
  say "Next steps:"
  say "  1) Edit: ${ENV_DST}"
  say "  2) Test auth: ${BIN_DST_DIR}/podman-login-cr-gitlab.sh"
  say "  3) (Optional) Enable image pulls: systemctl --user enable --now cpt-ops-pull-images.timer"
  say "  4) Run ingest once now:        systemctl --user start cpt-ops-ingest.service"
  say ""
  say "If you want services to run without an interactive login session:"
  say "  sudo loginctl enable-linger $(id -un)"
}

main "$@"
