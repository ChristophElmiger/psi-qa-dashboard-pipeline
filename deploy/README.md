# CPT-OPS Deployment (rootless Podman + systemd --user)

This deploy bundle runs two containers rootlessly via `systemd --user`:

- **Ingest / pipeline**: `cpt-ops-log` (oneshot, scheduled via timer)
- **Dashboard**: `cpt-ops-log-dashboard` (long-running service)

Notes:
- Units use `--userns keep-id:uid=10001,gid=10001` so host file ownership works cleanly without hardcoding local UID/GID.
- Units use `--pull=never` for deterministic runs. Image updates are handled by the optional pull service/timer.

---

## Install paths

If you use `deploy/install/install.sh`, files are installed to:

- `~/.config/cpt-ops/cpt-ops-config.env`
- `~/.config/cpt-ops/bin/*.sh`
- `~/.config/systemd/user/*.service|*.timer`

Unit references like:
- `EnvironmentFile=%h/.config/cpt-ops/cpt-ops-config.env`
are correct and do not require edits.

---

## Prerequisites

- `podman` (rootless) and user systemd (`systemctl --user ...` works)
- Registry access to `cr.gitlab.fhnw.ch`

Recommended (so timers run without interactive login):
```bash
sudo loginctl enable-linger "$(id -un)"
```

If rootless user namespaces are not configured, Podman may fail with UID/GID mapping errors.
Check:
```bash
sudo grep -n "^$(id -un):" /etc/subuid /etc/subgid
```

---

## Configuration

Create the env file:
```bash
mkdir -p ~/.config/cpt-ops
cp deploy/env/cpt-ops-config.env.example ~/.config/cpt-ops/cpt-ops-config.env
chmod 600 ~/.config/cpt-ops/cpt-ops-config.env
nano ~/.config/cpt-ops/cpt-ops-config.env
```

Example:
```bash
# --- Registry images ---
CONTAINER_INGEST=cr.gitlab.fhnw.ch/.../cpt-ops-log
CONTAINER_DASHBOARD=cr.gitlab.fhnw.ch/.../cpt-ops-log-dashboard
REGISTRY_TAG=v0.2.6
ROLLBACK_TAG=v0.2.6

# --- Registry auth (deploy token recommended) ---
REGISTRY_HOST=cr.gitlab.fhnw.ch
REGISTRY_USER=gitlab+deploy-token-...
REGISTRY_TOKEN=REDACTED

# --- Host mounts ---
DATA_DIR=/mnt/psi_test/data
LANDING_DIR=/mnt/psi_test/staging

# --- Dashboard host port ---
DASHBOARD_PORT=8050

# --- Prune behavior (optional) ---
PRUNE_KEEP_LATEST=0
```

---

## Installation

Run:
```bash
bash deploy/install/install.sh
```

Then:
1) Test registry login:
   ```bash
   ~/.config/cpt-ops/bin/podman-login-cr-gitlab.sh
   ```
2) Start dashboard:
   ```bash
   systemctl --user start cpt-ops-dashboard.service
   ```
3) Run ingest once:
   ```bash
   systemctl --user start cpt-ops-ingest.service
   ```

Optional (recommended): enable periodic pulls:
```bash
systemctl --user enable --now cpt-ops-pull-images.timer
```

---

## Enable services/timers

```bash
systemctl --user daemon-reload

# Daily ingest
systemctl --user enable --now cpt-ops-ingest.timer

# Dashboard
systemctl --user enable --now cpt-ops-dashboard.service

# Optional: weekly pulls + scoped prune
systemctl --user enable --now cpt-ops-pull-images.timer
```

Inspect status/logs:
```bash
systemctl --user status cpt-ops-dashboard.service cpt-ops-ingest.service --no-pager -l
systemctl --user list-timers --all | egrep 'cpt-ops|NEXT|LEFT|LAST'

journalctl --user -u cpt-ops-ingest.service -n 200 --no-pager
journalctl --user -u cpt-ops-dashboard.service -n 200 --no-pager
journalctl --user -u cpt-ops-pull-images.service -n 200 --no-pager
```

---

## Update deployed version

1) Edit `REGISTRY_TAG` in:
```bash
nano ~/.config/cpt-ops/cpt-ops-config.env
```

2) Pull (optional) and restart:
```bash
systemctl --user start cpt-ops-pull-images.service
systemctl --user restart cpt-ops-dashboard.service
systemctl --user start cpt-ops-ingest.service
```

---

## Scoped cleanup (CPT-OPS images only)

Manual prune:
```bash
~/.config/cpt-ops/bin/podman-prune-cpt-ops.sh
```

Keeps:
- `${REGISTRY_TAG}`
- `${ROLLBACK_TAG}` (if set)
- images used by any container

---

## Uninstall

Disable units, remove CPT-OPS containers, remove installed unit files:
```bash
bash deploy/install/uninstall.sh
```

Remove local config/scripts (optional):
```bash
rm -rf ~/.config/cpt-ops
```
