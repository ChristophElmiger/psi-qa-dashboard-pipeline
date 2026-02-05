#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${HOME}/.config/cpt-ops/cpt-ops-config.env"
if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: Env file not found: $ENV_FILE" >&2
  exit 2
fi

# shellcheck disable=SC1090
source "$ENV_FILE"

# Backward compat: accept USER/TOKEN but prefer REGISTRY_USER/REGISTRY_TOKEN
REGISTRY_HOST="${REGISTRY_HOST:-cr.gitlab.fhnw.ch}"
REGISTRY_USER="${REGISTRY_USER:-${USER:-}}"
REGISTRY_TOKEN="${REGISTRY_TOKEN:-${TOKEN:-}}"

if [[ -z "${REGISTRY_USER}" ]]; then
  echo "ERROR: REGISTRY_USER not set (or legacy USER missing) in $ENV_FILE" >&2
  exit 2
fi
if [[ -z "${REGISTRY_TOKEN}" ]]; then
  echo "ERROR: REGISTRY_TOKEN not set (or legacy TOKEN missing) in $ENV_FILE" >&2
  exit 2
fi

# Login (rootless)
printf '%s' "${REGISTRY_TOKEN}" | podman login "${REGISTRY_HOST}" -u "${REGISTRY_USER}" --password-stdin
