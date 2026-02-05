# CPT Ops Dashboard — Gantry2 Pipeline + Dashboard

This project turns daily Gantry2 CSV exports into curated datasets and serves them in a web dashboard.

You can either:
- **Deploy** it on a Linux host (recommended) using the included **Podman + systemd** quick start, or
- **Run locally** for development.

---

## Deploy quick start (recommended)

This repository includes a ready-to-use deployment based on **rootless Podman** and **systemd user services**.

### What gets installed
- **Dashboard service**: `cpt-ops-dashboard.service`
- **Daily ingest** (default: 08:00, adjust as needed): `cpt-ops-ingest.timer` → `cpt-ops-ingest.service`
- **Optional weekly image pull/prune**: `cpt-ops-pull-images.timer` → `cpt-ops-pull-images.service`

### Prerequisites
- Linux host with `systemctl --user`
- `podman`
- Two host folders:
  - `DATA_DIR` — persistent data outputs
  - `LANDING_DIR` — where new CSV drops appear

### 1) Install

```bash
./deploy/install/install.sh
```

This installs:
- config + helper scripts under `~/.config/cpt-ops/`
- systemd user units under `~/.config/systemd/user/`

It also enables and starts:
- `cpt-ops-dashboard.service`
- `cpt-ops-ingest.timer`

### 2) Configure
Edit:

```bash
nano ~/.config/cpt-ops/cpt-ops-config.env
```

Start from the provided example (`cpt-ops-config.env.example`). Typical values you must set:
- `DATA_DIR=...`
- `LANDING_DIR=...`
- `REGISTRY_USER=...`
- `REGISTRY_TOKEN=...`
- `REGISTRY_TAG=...`

### 3) Login to registry
```bash
~/.config/cpt-ops/bin/podman-login-cr-gitlab.sh
```

### 4) Pull images once
The services do not auto-pull on start. Do so manually with:

```bash
podman pull "${CONTAINER_INGEST}:${REGISTRY_TAG}"
podman pull "${CONTAINER_DASHBOARD}:${REGISTRY_TAG}"
```

Optional: enable the weekly auto pull/prune timer:

```bash
systemctl --user enable --now cpt-ops-pull-images.timer
```

### 5) Run ingest now (optional)
```bash
systemctl --user start cpt-ops-ingest.service
```

### 6) Keep services running without an active login (recommended)
```bash
sudo loginctl enable-linger "$(id -un)"
```

### Useful commands
Status and logs (default targets):

```bash
systemctl --user status cpt-ops-dashboard.service
journalctl --user -u cpt-ops-dashboard.service -f

systemctl --user status cpt-ops-ingest.timer
journalctl --user -u cpt-ops-ingest.service -f
```

Restart dashboard after changing tags or config:

```bash
systemctl --user restart cpt-ops-dashboard.service
```

Uninstall:

```bash
./deploy/install/uninstall.sh
```

---

## Local run (for development)

### 1) Install dependencies
Use your usual Python workflow (venv/conda). Then install the package:

```bash
pip install -e .[pipeline, dashboard]
```

### 2) Put CSVs into landing
Default landing folder is `./landing/` (can be overridden via environment variables).

### 3) Run pipeline
```bash
python -m cpt_ops_log_pipeline.cli.run all --do-archive --verbose
```

### 4) Run dashboard
```bash
python -m cpt_ops_log_dashboard.app --host 127.0.0.1 --port 8050 --debug
```

---

## Where data is stored (defaults)

- `landing/` — incoming CSV files
- `data/archive/` — raw snapshots (optional)
- `data/bronze/` — typed Parquet
- `data/silver/` — curated Parquet
- `data/gold/marts/` — dashboard marts
- `data/state/` — pipeline state/locks

---

## Configuration (minimal)

Paths and app settings can be overridden with environment variables (prefix `GANTRY_`).

Most users only need:
- `GANTRY_LANDING` (defaults to `landing`)
- `GANTRY_DATA_ROOT` (defaults to `data`)

The deployment uses `~/.config/cpt-ops/cpt-ops-config.env` for all required values.

---

## Support / troubleshooting

If the dashboard is empty:
1. Confirm ingest has run successfully:
   ```bash
   journalctl --user -u cpt-ops-ingest.service -e
   ```
2. Confirm marts exist under `data/gold/marts/` (or your configured `DATA_DIR`).

If services don’t start:
- Verify images were pulled (services run with “no pull on start”).
- Check dashboard logs:
  ```bash
  journalctl --user -u cpt-ops-dashboard.service -e
  ```

---

## Security note
Treat raw exports and derived datasets as sensitive operational data.
Do not commit real data into git; store `data/` in access-controlled locations.
