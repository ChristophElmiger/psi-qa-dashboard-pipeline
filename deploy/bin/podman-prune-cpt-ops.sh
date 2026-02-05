#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="${HOME}/.config/cpt-ops/cpt-ops-config.env"
if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: Env file not found: $ENV_FILE" >&2
  exit 2
fi

# shellcheck disable=SC1090
source "$ENV_FILE"

: "${CONTAINER_INGEST:?Missing CONTAINER_INGEST in env}"
: "${CONTAINER_DASHBOARD:?Missing CONTAINER_DASHBOARD in env}"

PRUNE_KEEP_LATEST="${PRUNE_KEEP_LATEST:-0}"

REPOS=(
  "$CONTAINER_INGEST"
  "$CONTAINER_DASHBOARD"
)

KEEP_TAGS=()

_add_keep_tag() {
  local t="${1:-}"
  [[ -n "$t" ]] || return 0
  [[ "$t" != "<none>" ]] || return 0
  for existing in "${KEEP_TAGS[@]:-}"; do
    [[ "$existing" == "$t" ]] && return 0
  done
  KEEP_TAGS+=("$t")
}

_add_keep_tag "${REGISTRY_TAG:-}"
_add_keep_tag "${ROLLBACK_TAG:-}"

if [[ "$PRUNE_KEEP_LATEST" == "1" ]]; then
  _add_keep_tag "latest"
fi

USED_IMAGE_IDS="$(podman ps -a --format '{{.ImageID}}' | sort -u || true)"

for repo in "${REPOS[@]}"; do
  [[ -n "$repo" ]] || continue

  while read -r imgid tag; do
    [[ -n "${imgid:-}" ]] || continue
    [[ -n "${tag:-}" ]] || continue

    # Keep important tags
    for kt in "${KEEP_TAGS[@]}"; do
      if [[ "$tag" == "$kt" ]]; then
        continue 2
      fi
    done

    # Skip images used by any container
    if [[ -n "$USED_IMAGE_IDS" ]] && grep -qx "$imgid" <<<"$USED_IMAGE_IDS"; then
      continue
    fi

    echo "Pruning CPT-OPS image: ${repo}:${tag} (${imgid})"
    podman rmi -f "${repo}:${tag}" || true
  done < <(podman images --format '{{.Id}} {{.Tag}}' "$repo" | sort -u || true)
done
